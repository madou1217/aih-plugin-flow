"""One fenced SQLite writer per published instance; immutable document history."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import stat
import threading
import time
import uuid

from graph import FlowError, check, encode, size

ACTIVE = ('queued', 'running', 'cancelling')
MAX_ACTIVE = 16
SCHEMA = (
    'CREATE TABLE owner (instance TEXT PRIMARY KEY, epoch INTEGER NOT NULL)',
    '''CREATE TABLE documents (kind TEXT, id TEXT, revision INTEGER, data TEXT NOT NULL,
                               PRIMARY KEY(kind, id, revision))''',
    '''CREATE TABLE runs (id TEXT PRIMARY KEY, request TEXT UNIQUE, confirmation TEXT UNIQUE,
                          epoch INTEGER, status TEXT, data TEXT, plan TEXT)''',
    'CREATE INDEX by_status ON runs(status)',
    '''CREATE TABLE attempts (run TEXT, step TEXT, attempt INTEGER, status TEXT,
                              token TEXT UNIQUE, guardian INTEGER, pid INTEGER, result TEXT,
                              PRIMARY KEY(run, step, attempt))''',
    '''CREATE TABLE events (run TEXT, seq INTEGER, step TEXT, message TEXT, at INTEGER,
                            PRIMARY KEY(run, seq))''',
)


def now():
    return time.time_ns() // 1_000_000


def safe_path(path, directory=False):
    info = path.lstat()
    check(not (getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT),
          '实例目录不允许链接或重解析点', 'storage')
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    check(valid, '实例路径不是独立的常规文件或目录', 'storage')
    return info


def state_root(value, package):
    check(isinstance(value, str) and value and '\0' not in value, '未授权实例状态目录', 'state')
    path = Path(value)
    check(path.is_absolute() and '..' not in path.parts, '实例状态目录须为绝对路径', 'state')
    safe_path(path, True)
    root = path.resolve(strict=True)
    check(root != root.parent and root != Path.home().resolve() and root != package
          and package not in root.parents and root not in package.parents and os.access(root, os.W_OK | os.X_OK),
          '需要独立于制品的可写私有目录', 'state')
    if os.name == 'posix':
        info = root.stat()
        check(info.st_uid == os.geteuid() and not info.st_mode & 0o022,
              '实例目录所有者或写权限无效', 'state')
    for name in ('flow.lock', 'flow.sqlite3', 'flow.sqlite3-journal', 'flow.sqlite3-wal', 'flow.sqlite3-shm'):
        if os.path.lexists(root / name):
            safe_path(root / name)
    for name in ('runs', 'archive'):
        if os.path.lexists(root / name):
            safe_path(root / name, True)
    return root


def acquire(root):
    handle = (root / 'flow.lock').open('a+b')
    deadline = time.monotonic() + 1.5
    while True:
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            if time.monotonic() >= deadline:
                handle.close()
                raise FlowError('busy', '旧执行者尚未退出，拒绝接管') from None
            time.sleep(0.05)


class Store:
    def __init__(self, root, instance):
        self.root = root
        self.mutex = threading.RLock()
        self.lock = acquire(root)
        self.db = None
        self.epoch = None
        try:
            self.db = sqlite3.connect(root / 'flow.sqlite3', timeout=1, check_same_thread=False,
                                      isolation_level=None)
            self.db.execute('PRAGMA trusted_schema=OFF')
            self.db.execute('PRAGMA synchronous=FULL')
            with self.transaction(write=True):
                version, = self.db.execute('PRAGMA user_version').fetchone()
                check(version in (0, 1), '数据库版本不兼容，请恢复匹配版本', 'schema')
                if version == 0:
                    check(not self.db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone(),
                          '无法识别已有数据库，请人工核实', 'schema')
                    for sql in SCHEMA:
                        self.db.execute(sql)
                    self.db.execute('INSERT INTO owner VALUES (?, 0)', (instance,))
                    self.db.execute('PRAGMA user_version=1')
                row = self.db.execute('SELECT instance, epoch FROM owner').fetchone()
                check(row and row[0] == instance, '目录已绑定其他插件实例', 'state')
                self.epoch = row[1] + 1
                self.db.execute('UPDATE owner SET epoch=?', (self.epoch,))
                self.recover()
            for name in ('runs', 'archive'):
                (root / name).mkdir(mode=0o700, exist_ok=True)
                safe_path(root / name, True)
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
    def transaction(self, write=False):
        with self.mutex:
            check(self.db is not None, '实例已停用', 'retired')
            self.db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            try:
                if self.epoch is not None:
                    row = self.db.execute('SELECT epoch FROM owner').fetchone()
                    check(row and row[0] == self.epoch, '执行代号已过期', 'retired')
                yield self
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def get(self, kind, key, revision=None):
        row = self.db.execute('''SELECT data FROM documents WHERE kind=? AND id=?
                                 AND (? IS NULL OR revision=?) ORDER BY revision DESC LIMIT 1''',
                              (kind, key, revision, revision)).fetchone()
        check(row, '片段、工作流或指定修订不存在', 'not_found')
        return json.loads(row[0])

    def catalog(self):
        result = {'snippets': [], 'workflows': []}
        rows = self.db.execute('''SELECT kind, data FROM documents JOIN
            (SELECT kind, id, MAX(revision) AS revision FROM documents GROUP BY kind, id)
            USING(kind, id, revision) ORDER BY documents.rowid DESC''')
        for kind, data in rows:
            result[kind].append(json.loads(data))
        return result

    def save(self, kind, obj):
        if obj['id']:
            latest = self.get(kind, obj['id'])
            check(latest['revision'] == obj['revision'], '已有更新版本，请保留草稿并刷新', 'conflict')
        saved = dict(obj, id=obj['id'] or uuid.uuid4().hex, revision=obj['revision'] + 1)
        self.db.execute('INSERT INTO documents VALUES (?,?,?,?)',
                        (kind, saved['id'], saved['revision'], encode(saved)))
        # v1 snapshot has no pagination. Never commit a catalog we cannot reopen.
        check(size(self.catalog()) <= 150 * 1024, '工作台文档已达快照容量上限', 'capacity')
        return saved

    def active_runs(self):
        rows = self.db.execute("SELECT data FROM runs WHERE status IN ('queued','running','cancelling') "
                               "ORDER BY rowid DESC")
        return [json.loads(data) for data, in rows]

    def snapshot(self, platform, languages):
        result = dict(self.catalog(), platform=platform, languages=languages, runs=self.active_runs())
        remaining = 248 * 1024 - size(result)
        rows = self.db.execute("SELECT data FROM runs WHERE status NOT IN ('queued','running','cancelling') "
                               "ORDER BY rowid DESC LIMIT ?", (100 - len(result['runs']),))
        for row in rows:
            run = json.loads(row[0])
            cost = size(run) + 1
            if cost > remaining:
                continue
            remaining -= cost
            result['runs'].append(run)
        return result

    def summary(self):
        counts = dict(self.db.execute("SELECT status, count(*) FROM runs WHERE status IN "
                                      "('queued','running','cancelling','unknown') GROUP BY status"))
        labels = {'queued': '排队', 'running': '执行中', 'cancelling': '取消中', 'unknown': '待核实'}
        if not counts:
            return {'summary': ''}
        items = '、'.join(f'{label} {counts[s]}' for s, label in labels.items() if s in counts)
        return {'summary': f'Flow：{items}。停用将中断本机任务；请先核对执行和产物，未确认结果不会自动重试。'}

    def run(self, rid):
        row = self.db.execute('SELECT data FROM runs WHERE id=?', (rid,)).fetchone()
        check(row, '运行不存在', 'not_found')
        return json.loads(row[0])

    def put(self, run):
        self.db.execute('UPDATE runs SET status=?, data=? WHERE id=?',
                        (run['status'], encode(run), run['id']))

    def accepted(self, request, confirmation):
        row = self.db.execute('SELECT request, confirmation, data FROM runs WHERE request=? OR confirmation=?',
                              (request, confirmation)).fetchone()
        if row:
            check(row[:2] == (request, confirmation), '重复的请求或确认版本', 'conflict')
            return json.loads(row[2])

    def create(self, rid, plan, request, confirmation):
        active = self.active_runs()
        check(len(active) < MAX_ACTIVE, '实例运行队列已满', 'busy')
        wf = plan['workflow']
        run = dict(id=rid, workflowId=wf['id'], name=wf['name'], status='queued', startedAt=now(),
                   steps=[dict(id=s['id'], name=s['name'], status='queued') for s in wf['steps']], artifacts=[])
        # Reserve room for exit codes and state changes. Even a full catalog
        # must leave every cancellable run visible in the one-page snapshot.
        check(sum(size(r) + 40 * len(r['steps']) + 32 for r in [*active, run]) <= 96 * 1024,
              '活动运行已达快照容量上限，请等待其他运行结束', 'busy')
        self.db.execute('INSERT INTO runs VALUES (?,?,?,?,?,?,?)',
                        (rid, request, confirmation, self.epoch, 'queued', encode(run), encode(plan)))
        self.db.executemany("INSERT INTO attempts(run,step,attempt,status) VALUES (?,?,1,'queued')",
                            [(rid, s['id']) for s in run['steps']])
        self.event(rid, '', f"工作流 v{wf['revision']} 已入队，已冻结片段和参数")
        return run

    def event(self, rid, step, message):
        seq, = self.db.execute('SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE run=?', (rid,)).fetchone()
        self.db.execute('INSERT INTO events VALUES (?,?,?,?,?)', (rid, seq, step, message, now()))
        if seq > 1024 and seq % 64 == 0:
            self.db.execute('DELETE FROM events WHERE run=? AND seq<=?', (rid, seq - 1024))

    def events(self, rid, after):
        run = self.run(rid)
        budget = 248 * 1024 - size(run)
        events = []
        rows = self.db.execute('SELECT seq,step,message,at FROM events WHERE run=? AND seq>? ORDER BY seq LIMIT 200',
                               (rid, after))
        for seq, step, message, at in rows:
            if not events and seq > after + 1:
                events.append(dict(seq=seq-1, stepId='', at=at, message='较早日志已轮转，以下为保留部分'))
            item = dict(seq=seq, stepId=step, message=message, at=at)
            budget -= size(item) + 1
            if budget < 0:
                break
            events.append(item)
        return {'events': events, 'run': run}

    def intent(self, rid, key, attempt, token):
        run = self.run(rid)
        if run['status'] != 'running':
            return False
        next(s for s in run['steps'] if s['id'] == key)['status'] = 'running'
        self.put(run)
        if attempt > 1:
            self.db.execute("INSERT INTO attempts(run,step,attempt,status) VALUES (?,?,?,'queued')",
                            (rid, key, attempt))
        self.db.execute("UPDATE attempts SET status='running', token=? WHERE run=? AND step=? AND attempt=?",
                        (token, rid, key, attempt))
        self.event(rid, key, f'准备启动，第 {attempt} 次尝试')
        return True

    def receipt(self, token, guardian, pid):
        self.db.execute('UPDATE attempts SET guardian=?,pid=? WHERE token=?', (guardian, pid, token))

    def result(self, token, result):
        self.db.execute('UPDATE attempts SET status=?,result=? WHERE token=?',
                        (result['status'], encode(result), token))

    def complete(self, rid, key, status, message, exit_code=None):
        run = self.run(rid)
        step = next(s for s in run['steps'] if s['id'] == key)
        step['status'] = status
        if exit_code is not None:
            step['exitCode'] = exit_code
        self.put(run)
        self.db.execute("UPDATE attempts SET status=? WHERE run=? AND step=? AND status IN ('queued','running')",
                        (status, rid, key))
        self.event(rid, key, message)

    def recover(self):
        # A PID is never authority to signal anything after a restart. Only a
        # matching, persisted exit receipt can turn an intent into a known result.
        rows = self.db.execute("SELECT data FROM runs WHERE status IN ('queued','running','cancelling')").fetchall()
        for data, in rows:
            run = json.loads(data)
            rid = run['id']
            for step in run['steps']:
                if step['status'] == 'queued':
                    step['status'] = 'cancelled'
                elif step['status'] == 'running':
                    token, pid, saved = self.db.execute('''SELECT token,pid,result FROM attempts WHERE run=?
                        AND step=? ORDER BY attempt DESC LIMIT 1''', (rid, step['id'])).fetchone()
                    result = json.loads(saved) if saved else self.exit_receipt(rid, token, pid)
                    self.result(token, result)
                    step['status'] = result['status']
                    if 'exitCode' in result:
                        step['exitCode'] = result['exitCode']
            self.db.execute("UPDATE attempts SET status='cancelled' WHERE run=? AND status='queued'", (rid,))
            # An interrupted archive, or a command without a proven outcome,
            # must not be replayed or reported as a successful run.
            run['status'] = 'cancelled' if all(s['status'] == 'cancelled' for s in run['steps']) else 'unknown'
            run['endedAt'] = now()
            self.put(run)
            self.event(rid, '', '上次执行中断：已核对进程回执，未重新派发；请核实结果及归档')

    def exit_receipt(self, rid, token, pid):
        if token and pid and os.name == 'posix':
            try:
                path = self.root / 'runs' / rid / 'receipts' / (token + '.json')
                if safe_path(path).st_size <= 1024:
                    receipt = json.loads(path.read_bytes())
                    if (receipt['token'] == token and receipt['pid'] == pid and receipt['cleared'] is True
                            and receipt['status'] in ('succeeded', 'failed', 'cancelled')):
                        return receipt
            except (OSError, ValueError, TypeError, KeyError, FlowError):
                pass
        return {'status': 'unknown'}
