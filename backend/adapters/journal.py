"""Private, fenced checkpoints. No source, workflow, connection URL or token in this DB."""

import json
import os
import sqlite3
import stat
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .output import TextOutput
from .transport import CloudError, check

ACTIVE = ('queued', 'running', 'cancelling')


def now():
    return time.time_ns() // 1_000_000


def directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    check(stat.S_ISDIR(info.st_mode) and not (
        getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT),
        '需要独立私有目录', 'STORAGE')
    return path


def _lock(root):
    for name in ('owner.lock', 'jobs.sqlite3', 'jobs.sqlite3-journal', 'jobs.sqlite3-wal', 'jobs.sqlite3-shm'):
        path = root / name
        if os.path.lexists(path):
            info = path.lstat()
            check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not (
                getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT),
                '云端状态文件路径无效', 'STORAGE')
    handle = (root / 'owner.lock').open('a+b')
    try:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise CloudError('BUSY', '云端适配器仍在交接，请稍后重试') from None
    return handle


class Journal:
    def __init__(self, state_dir):
        base = Path(state_dir)
        check(base.is_absolute() and base.is_dir() and not base.is_symlink()
              and '..' not in base.parts, '缺少目标设备私有状态目录', 'STORAGE')
        self.root = directory(base / 'cloud')
        self.lock = _lock(self.root)
        self.mutex = threading.RLock()
        self.db = None
        try:
            self.db = sqlite3.connect(self.root / 'jobs.sqlite3', check_same_thread=False, timeout=1)
            self.db.execute('PRAGMA trusted_schema=OFF')
            self.db.execute('PRAGMA synchronous=FULL')
            with self.transaction():
                version = self.db.execute('PRAGMA user_version').fetchone()[0]
                check(version in (0, 1), '云端记录来自新版插件，已停止派发', 'STORAGE')
                if not version:
                    self.db.execute('PRAGMA user_version=1')
                self.db.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)')
                self.db.execute('''CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, status TEXT, data TEXT NOT NULL)''')
                self.db.execute('''CREATE TABLE IF NOT EXISTS requests (
                    id TEXT PRIMARY KEY, fingerprint TEXT, job TEXT)''')
                self.namespace = self.get('namespace') or uuid4().hex
                self.set('namespace', self.namespace)
                self.interrupted = self.jobs(active=True)
                for job in self.interrupted:
                    self.patch(job['jobId'], status='unknown' if job.get('submitted') else 'cancelled',
                               message='进程已交接，请核实原任务；不会自动重放')
        except BaseException:
            self.close()
            raise

    def close(self):
        with self.mutex:
            if self.db is not None:
                self.db.close()
                self.db = None
            self.lock.close()

    @contextmanager
    def transaction(self):
        with self.mutex:
            check(self.db is not None, '实例已退役', 'CLOSED')
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                yield self

    def get(self, key, default=None):
        with self.mutex:
            row = self.db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def set(self, key, value):
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (key, json.dumps(value)))

    def job(self, job_id):
        with self.mutex:
            row = self.db.execute('SELECT data FROM jobs WHERE id=?', (job_id,)).fetchone()
            check(row, '任务不存在', 'NOT_FOUND')
            return json.loads(row[0])

    def jobs(self, active=False):
        with self.mutex:
            query = ('SELECT data FROM jobs WHERE status IN (?,?,?)' if active else
                     'SELECT data FROM jobs ORDER BY rowid DESC LIMIT 100')
            return [json.loads(row[0]) for row in self.db.execute(query, ACTIVE if active else ())]

    def unresolved(self):
        with self.mutex:
            rows = self.db.execute("SELECT data FROM jobs WHERE status='unknown' ORDER BY rowid DESC")
            return [json.loads(row[0]) for row in rows]

    def record(self, data):
        self.db.execute('INSERT INTO jobs VALUES (?,?,?)',
                        (data['jobId'], data['status'], json.dumps(data)))

    def patch(self, job_id, **fields):
        data = self.job(job_id)
        data.update(fields, updatedAt=now())
        self.db.execute('UPDATE jobs SET data=?, status=? WHERE id=?',
                        (json.dumps(data), data['status'], job_id))
        return data

    def previous(self, key, fingerprint):
        row = self.db.execute('SELECT fingerprint,job FROM requests WHERE id=?', (key,)).fetchone()
        if row:
            check(row[0] == fingerprint, '请求标识已使用', 'CONFLICT')
            return self.job(row[1])

    def remember(self, key, fingerprint, job_id):
        self.db.execute('INSERT INTO requests VALUES (?,?,?)', (key, fingerprint, job_id))


class Task:
    """One attempt. Mark the side-effect boundary before issuing the actual request."""

    def __init__(self, journal, job, stopped):
        self.db = journal
        self.job = job
        self.stopped = stopped
        self.output = TextOutput()

    def check_open(self):
        check(not self.stopped.is_set(), '代次交接中，请核实原操作', 'CLOSED')

    def wait(self, seconds):
        self.stopped.wait(seconds)
        self.check_open()

    def cancelled(self):
        return self.db.job(self.job['jobId']).get('cancel', False)

    def expired(self):
        return now() >= self.job['deadline']

    def patch(self, **fields):
        with self.db.transaction():
            self.job = self.db.patch(self.job['jobId'], **fields)

    def dispatch(self, **fields):
        with self.db.transaction():
            self.check_open()
            check(not self.cancelled() and not self.expired(), '已取消或超时，未派发', 'CANCELLED')
            self.job = self.db.patch(self.job['jobId'], submitted=True, **fields)
