"""Launch isolated local steps. A private control pipe, never a saved PID, owns a tree."""
from contextlib import closing
import errno
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

WINDOWS = os.name == 'nt'
PYTHON = [sys.executable, '-I', '-B', '-u', '-X', 'utf8']
TRANSIENT = (errno.EAGAIN, errno.ENOMEM, errno.EMFILE, errno.ENFILE)


def interpreters():
    found = {'python': PYTHON}
    if not WINDOWS and os.access('/bin/sh', os.X_OK):
        found['shell'] = ['/bin/sh']
    ps = shutil.which('pwsh')
    if WINDOWS and not ps:
        ps = shutil.which('powershell.exe')
    if ps and os.path.isabs(ps):
        found['powershell'] = [ps, '-NoLogo', '-NonInteractive', '-NoProfile', '-File']
    return found


def identity(argv):
    path = Path(argv[0]).resolve(strict=True)
    info = path.stat()
    return [str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def environment(folder, key, params):
    home = str(folder / 'home')
    temp = str(folder / 'tmp')
    env = {'HOME': home, 'TMPDIR': temp, 'TMP': temp, 'TEMP': temp,
           'FLOW_RUN_ID': folder.name, 'FLOW_STEP_ID': key,
           'FLOW_WORK_DIR': str(folder / 'work'), 'FLOW_ARTIFACT_DIR': str(folder / 'artifacts')}
    paths = [str(Path(sys.executable).parent)]
    if WINDOWS:
        root = os.environ.get('SystemRoot', r'C:\Windows')
        paths.extend([root + r'\System32', root, root + r'\System32\WindowsPowerShell\v1.0'])
        env.update(SystemRoot=root, WINDIR=root, USERPROFILE=home, COMSPEC=root + r'\System32\cmd.exe')
    else:
        paths.extend(['/usr/bin', '/bin', '/usr/sbin', '/sbin'])
        env['LANG'] = 'en_US.UTF-8'
    env['PATH'] = os.pathsep.join(paths)
    env.update({'FLOW_PARAM_' + name: value for name, value in params.items()})
    return env


def result(status, code=None, **extra):
    if code is not None:
        extra['exitCode'] = code
    return dict(status=status, **extra)


def report(data):
    sys.stdout.buffer.write(json.dumps(data).encode() + b'\n')
    sys.stdout.buffer.flush()


def group_gone(pgid):
    try:
        os.killpg(pgid, 0)
        return False
    except ProcessLookupError:
        return True
    except PermissionError:
        return False


def wait_reason(pid, timeout):
    # Observe exit without waitpid: keep the group leader unreaped until the
    # last signal so that its PID cannot have become another process group.
    import select
    deadline = time.monotonic() + timeout
    if sys.platform == 'darwin':  # Includes system Python builds without os.waitid.
        with closing(select.kqueue()) as queue:
            changes = [select.kevent(pid, filter=select.KQ_FILTER_PROC,
                                     flags=select.KQ_EV_ADD, fflags=select.KQ_NOTE_EXIT),
                       select.kevent(sys.stdin.fileno(), filter=select.KQ_FILTER_READ,
                                     flags=select.KQ_EV_ADD)]
            try:
                events = queue.control(changes, 2, timeout)
            except ProcessLookupError:  # Already exited; still not reaped.
                return None
            if any(e.filter == select.KQ_FILTER_PROC for e in events):
                return None
            return 'cancel' if events else 'timeout'
    while True:
        info = os.waitid(os.P_PID, pid, os.WNOHANG | os.WEXITED | os.WNOWAIT)
        if info and info.si_pid == pid:
            return None
        if time.monotonic() >= deadline:
            return 'timeout'
        if select.select([sys.stdin.buffer], [], [], 0.05)[0]:
            return 'cancel'


def watch_group(proc, timeout):
    try:
        reason = wait_reason(proc.pid, timeout)
    except Exception as exc:
        print('Flow: watch', type(exc).__name__, getattr(exc, 'errno', None), file=sys.stderr)
        reason = 'unknown'  # Still own an unreaped leader; do not orphan its group.
    # Also stop background children left by a normally exited script.
    if reason:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            time.sleep(0.15)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        # Darwin may return EPERM for a group with only zombies. Still
        # require the wait and group disappearance before reporting success.
        pass
    code = proc.wait(timeout=1)
    until = time.monotonic() + 0.7
    while not group_gone(proc.pid):
        if time.monotonic() >= until:
            return result('unknown', code, cleared=False)
        time.sleep(0.02)
    if reason == 'unknown':
        return result('unknown', code, cleared=True)
    status = 'cancelled' if reason == 'cancel' else 'failed' if reason or code else 'succeeded'
    return result(status, code, cleared=True, timeout=reason == 'timeout')


def guard():
    """The supervisor cannot launch anything until its parent opens the gate."""
    line = sys.stdin.buffer.readline()
    if not line:
        return
    task = json.loads(line)
    try:
        child = subprocess.Popen(task['argv'], stdin=subprocess.DEVNULL, stdout=sys.stderr.buffer,
                                 stderr=subprocess.STDOUT, start_new_session=not WINDOWS)
    except OSError as exc:
        report(result('failed', notStarted=True, transient=exc.errno in TRANSIENT))
        return
    try:
        report({'pid': child.pid})
    except OSError:
        pass  # Still reap our group, even if the plugin has already died.
    if WINDOWS:
        code = child.wait()
        report(result('failed' if code else 'succeeded', code))
    else:
        outcome = watch_group(child, task['timeout'])
        outcome.update(token=task['token'], pid=child.pid)
        target = Path(task['receipt'])
        try:
            with target.open('xb') as f:
                f.write(json.dumps(outcome).encode())
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            pass  # The live parent can still commit the verified result.
        report(outcome)


class WindowsJob:
    """Bind the inert guardian before releasing it; no spawn-to-assignment race."""

    def __init__(self):
        from ctypes import WinDLL, Structure, POINTER, byref, sizeof, c_size_t, c_ulonglong, c_void_p, WinError
        from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR

        class Limits(Structure):
            _fields_ = [('per_process_time', c_ulonglong), ('per_job_time', c_ulonglong),
                        ('flags', DWORD), ('min_working_set', c_size_t), ('max_working_set', c_size_t),
                        ('active_process_limit', DWORD), ('affinity', c_size_t), ('priority', DWORD),
                        ('scheduling', DWORD), ('io_counters', c_ulonglong * 6), ('memory', c_size_t * 4)]

        class Accounting(Structure):
            _fields_ = [('times', c_ulonglong * 4), ('faults', DWORD), ('total', DWORD),
                        ('active', DWORD), ('ended', DWORD)]

        self.api = WinDLL('kernel32', use_last_error=True)
        signatures = {
            'CreateJobObjectW': (HANDLE, c_void_p, LPCWSTR),
            'CloseHandle': (BOOL, HANDLE),
            'SetInformationJobObject': (BOOL, HANDLE, DWORD, c_void_p, DWORD),
            'AssignProcessToJobObject': (BOOL, HANDLE, HANDLE),
            'TerminateJobObject': (BOOL, HANDLE, DWORD),
            'QueryInformationJobObject': (BOOL, HANDLE, DWORD, c_void_p, DWORD, POINTER(DWORD)),
        }
        for name, (restype, *args) in signatures.items():
            fn = getattr(self.api, name)
            fn.restype, fn.argtypes = restype, args
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise WinError()
        self.counts = Accounting()
        limits = Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle, 9, byref(limits), sizeof(limits)):
            self.close()
            raise WinError()

    def attach(self, proc):
        if not self.api.AssignProcessToJobObject(self.handle, int(proc._handle)):
            raise OSError('Job assignment failed')

    def stop(self):
        from ctypes import byref, sizeof
        if not self.api.TerminateJobObject(self.handle, 1):
            return False
        until = time.monotonic() + 1.0
        while self.api.QueryInformationJobObject(self.handle, 1, byref(self.counts), sizeof(self.counts), None):
            if not self.counts.active:
                return True
            if time.monotonic() >= until:
                break
            time.sleep(0.02)
        return False

    def close(self):
        self.api.CloseHandle(self.handle)


def drain(stream, params, emit):
    """Drain even after the quota; never log a partial oversized/secret line."""
    from graph import SECRET_VALUE
    values = sorted({line for v in params.values() for line in v.splitlines() if line},
                    key=len, reverse=True)
    private = False
    quota = 128
    while True:
        data = stream.readline(4097)
        if not data:
            break
        if len(data) > 4096:
            while data and not data.endswith(b'\n'):
                data = stream.readline(4097)
            line = '[过长输出已省略]'
        else:
            line = data.decode('utf-8', 'replace').rstrip('\r\n')
        if not quota or not line:
            continue
        if '-----BEGIN ' in line and 'PRIVATE KEY' in line:
            private = True
        if private or SECRET_VALUE.search(line) or re.search(r'(?i)\b(?:authorization|set-cookie|cookie)\s*:', line):
            if '-----END ' in line:
                private = False
            line = '[敏感输出已隐藏]'
        else:
            for value in values:
                line = line.replace(value, '***')
            line = ''.join(c for c in line if c.isprintable() or c == '\t')[:1024]
        quota -= 1
        try:
            emit(line)
            if not quota:
                emit('单次尝试日志达到上限，继续排空输出')
        except Exception:
            quota = 0


def execute(folder, step, snippet, plan, token, lock, cancelled, release, emit, receipt):
    """Return retryable only for a proven pre-exec OS failure, never a lost reply."""
    key, language = step['id'], snippet['language']
    argv = plan['commands'][language]
    if identity(argv) != plan['identities'][language]:
        return result('failed', changed=True)
    suffix = {'python': '.py', 'shell': '.sh', 'powershell': '.ps1'}[language]
    script = folder / 'scripts' / (token + suffix)
    code = snippet['code'].encode('utf-8-sig' if language == 'powershell' else 'utf-8')
    with script.open('xb') as f:
        f.write(code)
    task = dict(argv=argv + [str(script)], timeout=step['timeout'], token=token,
                receipt=str(folder / 'receipts' / (token + '.json')))
    env = environment(folder, key, plan['params'])
    options = dict(creationflags=subprocess.CREATE_NO_WINDOW) if WINDOWS else dict(
        start_new_session=True, pass_fds=(lock.fileno(),))
    proc = job = thread = None
    started = False
    try:
        if WINDOWS:
            job = WindowsJob()
        proc = subprocess.Popen(PYTHON + [str(Path(__file__).resolve()), '--guard'], cwd=env['FLOW_WORK_DIR'],
                                env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, **options)
        if job:
            job.attach(proc)
        thread = threading.Thread(target=drain, args=(proc.stderr, plan['params'], emit), daemon=True)
        thread.start()
        with release:
            if cancelled.is_set():
                return result('cancelled')
            started = True
            proc.stdin.write(json.dumps(task).encode() + b'\n')
            proc.stdin.flush()
        head = json.loads(proc.stdout.readline(2048))
        if head.get('notStarted'):
            return head
        receipt(proc.pid, head['pid'])
        until = time.monotonic() + step['timeout']
        while proc.poll() is None:
            if cancelled.wait(0.05) or time.monotonic() > until + (0 if WINDOWS else 2):
                proc.stdin.close()
                if job:
                    if not job.stop():
                        return result('unknown')
                    return result('cancelled') if cancelled.is_set() else result('failed', timeout=True)
                break
        proc.wait(timeout=2.5)
        outcome = json.loads(proc.stdout.readline(2048))
        if job:
            if not job.stop():
                return result('unknown')
        elif outcome['token'] != token or outcome['pid'] != head['pid']:
            return result('unknown')
        return outcome
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        emit(f'Flow: process {type(exc).__name__} (guardian={proc.poll() if proc else None})')
        if not started:
            return result('failed', notStarted=True, transient=getattr(exc, 'errno', None) in TRANSIENT)
        return result('unknown')
    finally:
        if proc:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
        if job:
            job.close()
        if proc:
            try:
                proc.wait(timeout=2.5)
            except subprocess.TimeoutExpired:
                pass  # Never kill a supervisor that is still reaping its group.
            proc.stdout.close()
            if thread:
                thread.join(timeout=0.5)
            if not thread or not thread.is_alive():
                proc.stderr.close()


if __name__ == '__main__' and sys.argv[1:] == ['--guard']:
    try:
        guard()
    except Exception as exc:
        print('Flow: guardian', type(exc).__name__, getattr(exc, 'errno', None), file=sys.stderr)
        sys.exit(1)  # Never mix a traceback, script or task parameters into the stream.
