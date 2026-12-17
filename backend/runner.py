"""Bounded run/step queues, durable attempt checkpoints and local file archival."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import hashlib
import os
import stat
import threading
import uuid

from graph import check, edges, eligible, size
import processes
from store import ACTIVE, now, safe_path


class Runner:
    def __init__(self, store):
        self.store = store
        self.runs = ThreadPoolExecutor(max_workers=2, thread_name_prefix='flow-run')
        self.steps = ThreadPoolExecutor(max_workers=8, thread_name_prefix='flow-step')
        # Same gate guards cancellation, admission, finalization and the last
        # handoff to the inert process supervisor. Always take it before SQLite.
        self.gate = threading.Lock()
        self.active = {}
        self.retired = False

    def enqueue(self, rid, plan):
        # Called under gate, after the start transaction has committed.
        cancelled = self.active[rid] = threading.Event()
        try:
            self.runs.submit(self._run, rid, plan, cancelled)
        except Exception:
            self.active.pop(rid)
            with self.store.transaction(write=True) as db:
                self._finish(db, rid, 'failed', [], '无法派发，未开始运行')
            raise

    @staticmethod
    def mark_cancel(db, run):
        # The caller sets the cancellation event after committing, still under gate.
        run['status'] = 'cancelling'
        db.put(run)
        db.event(run['id'], '', '已请求取消，停止派发并等待进程树退出')
        return run

    def shutdown(self):
        with self.gate:
            self.retired = True
            for event in self.active.values():
                event.set()
            with self.store.transaction(write=True) as db:
                for rid in self.active:
                    run = db.run(rid)
                    if run['status'] in ('queued', 'running'):
                        run['status'] = 'cancelling'
                        db.put(run)
                        db.event(rid, '', '实例停用，停止派发并回收本机进程')
        self.runs.shutdown(wait=True)
        self.steps.shutdown(wait=True)

    def _run(self, rid, plan, cancelled):
        folder = self.store.root / 'runs' / rid
        status, artifacts, message = 'unknown', [], '调度中断，请核实结果；不会自动重试'
        try:
            with self.store.transaction(write=True) as db:
                run = db.run(rid)
                if run['status'] != 'queued' or cancelled.is_set():
                    status, message = 'cancelled', '派发前已取消'
                    return
                run['status'] = 'running'
                db.put(run)
                db.event(rid, '', '开始本机运行')
            safe_path(folder.parent, True)
            folder.mkdir(mode=0o700)
            for child in ('scripts', 'receipts', 'work', 'home', 'tmp', 'artifacts'):
                (folder / child).mkdir(mode=0o700)
            status = self._schedule(folder, plan, cancelled)
            if status == 'unknown':
                message = '有进程结果或退出状态待核实；未归档，不会自动重试'
            else:
                try:
                    artifacts = archive(folder, self.store.root / 'archive')
                    message = f'进程已回收，已归档 {len(artifacts)} 个文件'
                except Exception:
                    status, message = 'failed', '产物归档失败，请核对目录、文件类型、大小和磁盘空间'
        except Exception:
            status, message = 'unknown', '调度或检查点中断，请核实结果；不会自动重试'
            cancelled.set()
        finally:
            with self.gate:
                with self.store.transaction(write=True) as db:
                    self._finish(db, rid, status, artifacts, message)
                self.active.pop(rid, None)

    @staticmethod
    def _finish(db, rid, status, artifacts, message):
        run = db.run(rid)
        if run['status'] not in ACTIVE:
            return
        if run['status'] == 'cancelling' and status == 'succeeded':
            status = 'cancelled'
        for step in run['steps']:
            if step['status'] in ACTIVE:
                step['status'] = 'unknown' if step['status'] == 'running' else 'cancelled'
                if step['status'] == 'unknown':
                    status = 'unknown'
                db.complete(rid, step['id'], step['status'], '中止派发或结果待核实')
        run.update(status=status, artifacts=artifacts, endedAt=now())
        db.put(run)
        db.event(rid, '', f'{message}（{status}）')

    def _schedule(self, folder, plan, cancelled):
        wf = plan['workflow']
        steps = {step['id']: step for step in wf['steps']}
        children, pending, ready = edges(wf['steps'])
        live, done = {}, {}

        def finish(key, status):
            done[key] = status
            for child in children[key]:
                pending[child] -= 1
                if not pending[child]:
                    ready.append(child)

        try:
            while ready or live:
                while ready and len(live) < wf['concurrency'] and not cancelled.is_set():
                    key = ready.popleft()
                    step = steps[key]
                    if eligible(step, plan['params'], [done[d] for d in step['needs']]):
                        future = self.steps.submit(self._step, folder, step, plan, cancelled)
                        live[future] = key
                    else:
                        with self.store.transaction(write=True) as db:
                            db.complete(folder.name, key, 'skipped', '依赖结果或条件未满足，已跳过')
                        finish(key, 'skipped')
                if not live:
                    break
                for future in wait(live, return_when=FIRST_COMPLETED).done:
                    key = live.pop(future)
                    status = future.result()
                    if status == 'unknown':
                        cancelled.set()  # Unsafe to launch even a cleanup step now.
                    finish(key, status)
        finally:
            if live:
                cancelled.set()
                wait(live)
        if 'unknown' in done.values():
            return 'unknown'
        if cancelled.is_set():
            return 'cancelled'
        return 'failed' if 'failed' in done.values() else 'succeeded'

    def _step(self, folder, step, plan, cancelled):
        rid, key = folder.name, step['id']

        def emit(line):
            with self.store.transaction(write=True) as db:
                db.event(rid, key, line)

        def receipt(guardian, pid):
            with self.store.transaction(write=True) as db:
                db.receipt(token, guardian, pid)

        for attempt in range(1, step['retries'] + 2):
            token = uuid.uuid4().hex
            with self.store.transaction(write=True) as db:
                if cancelled.is_set() or not db.intent(rid, key, attempt, token):
                    db.complete(rid, key, 'cancelled', '派发前已取消')
                    return 'cancelled'
            outcome = processes.execute(folder, step, plan['snippets'][key], plan, token,
                                        self.store.lock, cancelled, self.gate, emit, receipt)
            retry = (outcome.get('notStarted') and outcome.get('transient')
                     and attempt <= step['retries'] and not cancelled.is_set())
            with self.store.transaction(write=True) as db:
                db.result(token, outcome)
                if not retry:
                    status = outcome['status']
                    db.complete(rid, key, status, describe_result(outcome), outcome.get('exitCode'))
                    return status
                delay = 0.25 * 2 ** (attempt - 1)
                db.event(rid, key, f'系统资源暂不可用，确认脚本未启动，{delay:g} 秒后重试')
            if cancelled.wait(delay):
                with self.store.transaction(write=True) as db:
                    db.complete(rid, key, 'cancelled', '已取消重试')
                return 'cancelled'


def describe_result(outcome):
    if outcome.get('changed'):
        return '解释器在确认后变化，拒绝执行'
    if outcome.get('notStarted'):
        return '启动失败，未运行脚本'
    if outcome.get('timeout'):
        return '执行超时，进程树已回收，不重试'
    if outcome['status'] == 'unknown':
        return '进程结果或回收待核实，不重试'
    code = outcome.get('exitCode')
    return f"{outcome['status']}，退出码 {code}" if code is not None else '启动前已取消'


def archive(folder, root):
    """Publish a complete manifest only after copying stable regular files."""
    safe_path(root, True)
    source = folder / 'artifacts'
    staging = root / ('.' + folder.name)
    staging.mkdir(mode=0o700)
    artifacts, total, entries = [], 0, 0

    def visit(directory, depth):
        nonlocal total, entries
        safe_path(directory, True)
        check(depth <= 8, '产物目录过深')
        with os.scandir(directory) as files:
            for entry in files:
                entries += 1
                check(entries <= 256 and entry.name.isprintable() and not set('\\:') & set(entry.name),
                      '产物路径无效或过多')
                path = directory / entry.name
                name = path.relative_to(source).as_posix()
                check(len(name.encode()) <= 240, '产物名称过长')
                target = staging / name
                if stat.S_ISDIR(path.lstat().st_mode):
                    target.mkdir(mode=0o700)
                    visit(path, depth + 1)
                    continue
                info = safe_path(path)
                total += info.st_size
                check(len(artifacts) < 64 and total <= 256 * 1024**2, '产物过多或过大')
                sha = hashlib.sha256()
                with path.open('rb') as src, target.open('xb') as dst:
                    check(os.path.samestat(os.fstat(src.fileno()), info), '产物已替换')
                    remaining = info.st_size
                    while remaining:
                        block = src.read(min(1024**2, remaining))
                        check(block, '产物已变化')
                        sha.update(block)
                        dst.write(block)
                        remaining -= len(block)
                    check(not src.read(1) and os.fstat(src.fileno()).st_mtime_ns == info.st_mtime_ns,
                          '产物已变化')
                    dst.flush()
                    os.fsync(dst.fileno())
                artifacts.append(dict(name=name, size=info.st_size, sha256=sha.hexdigest()))

    visit(source, 0)
    check(size(artifacts) <= 32 * 1024, '产物清单过大')
    os.replace(staging, root / folder.name)
    return sorted(artifacts, key=lambda item: item['name'])
