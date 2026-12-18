"""Local private workspace snapshots and restore helpers for keep-alive runtimes.

Snapshots live in the plugin's private state directory:
  cloud/snapshots/<account_id>/<keep_id>.tar.gz      workspace archive
  cloud/snapshots/<account_id>/<keep_id>.json        metadata + added pip packages
  cloud/snapshots/<account_id>/<keep_id>.base.json   baseline pip freeze of the VM

Only /content (excluding generated files, Drive mounts and sample_data) plus common
model caches under ~/.cache are archived. Python packages installed after the VM
baseline are reinstalled on restore.
"""

import hashlib
import json
import os
import re
import stat
from pathlib import Path

from . import jupyter
from .journal import now
from .transport import CloudError, check, identifier

CHUNK_SIZE = 8 * 1024 * 1024
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024 * 1024
SNAPSHOT_MARKER = 'FLOW_SNAPSHOT_READY='
PIP_MARKER = 'FLOW_PIP_FREEZE='
RESTORE_MARKER = 'FLOW_RESTORE_OK='
PIP_RESTORE_MARKER = 'FLOW_RESTORE_PIP='

SNAPSHOT_CODE = """import json, os, shutil, subprocess, sys
staging = '/tmp/.flow-workspace.tar.gz'
dest = '/content/.flow-workspace.tar.gz'
for path in (staging, dest):
    if os.path.exists(path):
        os.remove(path)
paths = []
if os.path.isdir('/content'):
    paths.append('content')
home = os.path.expanduser('~')
for rel in ('.cache/huggingface', '.cache/torch', '.cache/modelscope'):
    path = os.path.join(home, rel)
    if os.path.isdir(path):
        paths.append(os.path.relpath(path, '/'))
size = 0
error = ''
if not paths:
    error = '工作区 /content 不存在'
else:
    cmd = ['tar', '-czf', staging, '--exclude=content/.flow-*', '--exclude=content/drive',
           '--exclude=content/sample_data', '--exclude=*.ipynb_checkpoints',
           '--exclude=__pycache__', '-C', '/'] + paths
    data = subprocess.run(cmd, capture_output=True, text=True)
    if data.returncode not in (0, 1) or not os.path.exists(staging):
        error = (data.stderr or 'tar failed')[-400:]
    else:
        try:
            os.replace(staging, dest)
        except OSError:
            shutil.copyfile(staging, dest)
            try:
                os.remove(staging)
            except OSError:
                pass
        size = os.path.getsize(dest)
    try:
        os.remove(staging)
    except OSError:
        pass
if error and os.path.exists(dest):
    try:
        os.remove(dest)
    except OSError:
        pass
p = subprocess.run([sys.executable, '-m', 'pip', 'freeze', '--disable-pip-version-check'],
                   capture_output=True, text=True)
print('FLOW_SNAPSHOT_READY=' + json.dumps({'size': size, 'error': error,
      'pip': p.stdout.splitlines() if p.returncode == 0 else []}))
"""

PIP_CODE = """import json, subprocess, sys
p = subprocess.run([sys.executable, '-m', 'pip', 'freeze', '--disable-pip-version-check'],
                   capture_output=True, text=True)
print('FLOW_PIP_FREEZE=' + json.dumps({'rc': p.returncode, 'lines': p.stdout.splitlines()}))
"""

RESTORE_CODE = """import glob, hashlib, json, os, subprocess
archive = '/content/.flow-workspace.tar.gz'
parts = sorted(glob.glob('/content/.flow-restore-*'), key=lambda p: int(p.rsplit('-', 1)[1]))
h = hashlib.sha256()
error = ''
try:
    with open(archive, 'wb') as out:
        for path in parts:
            with open(path, 'rb') as src:
                while True:
                    block = src.read(1 << 20)
                    if not block:
                        break
                    h.update(block)
                    out.write(block)
    if h.hexdigest() != '@@HASH@@' or len(parts) != @@COUNT@@:
        error = '恢复分片哈希或数量不匹配'
    else:
        data = subprocess.run(['tar', '-xzf', archive, '-C', '/', '--no-same-owner'],
                              capture_output=True, text=True)
        if data.returncode != 0:
            error = (data.stderr or 'tar failed')[-400:]
except Exception as exc:
    error = str(exc)[-400:]
for path in parts + [archive]:
    try:
        os.remove(path)
    except OSError:
        pass
print('FLOW_RESTORE_OK=' + json.dumps({'ok': not error, 'error': error}))
"""

PIP_RESTORE_CODE = """import json, os, subprocess, sys
snapshot = []
for line in open('/content/.flow-snapshot-pip.txt', encoding='utf-8'):
    line = line.strip()
    if line:
        snapshot.append(line)

def parse(line):
    if line.startswith('-') or '==' not in line:
        return None, None
    name, version = line.split('==', 1)
    if name and version and all(c.isalnum() or c in '_.-' for c in name):
        return name.lower(), version
    return None, None

current = subprocess.run([sys.executable, '-m', 'pip', 'freeze', '--disable-pip-version-check'],
                         capture_output=True, text=True)
cur = {}
for line in (current.stdout or '').splitlines():
    name, version = parse(line.strip())
    if name is not None:
        cur[name] = version
install = []
for line in snapshot:
    name, version = parse(line)
    if name is not None and cur.get(name) != version:
        install.append(line)
rc = 0
tail = ''
installed = 0
if install:
    with open('/content/.flow-requirements.txt', 'w', encoding='utf-8') as out:
        out.write(chr(10).join(install) + chr(10))
    p = subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
                        '-r', '/content/.flow-requirements.txt'], capture_output=True, text=True)
    rc = p.returncode
    tail = ((p.stdout or '') + chr(10) + (p.stderr or ''))[-800:]
    installed = len(install)
for path in ('/content/.flow-requirements.txt', '/content/.flow-snapshot-pip.txt'):
    try:
        os.remove(path)
    except OSError:
        pass
print('FLOW_RESTORE_PIP=' + json.dumps({'rc': rc, 'tail': tail, 'installed': installed}))
"""


def _private_dir(path, message='快照目录无效'):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    check(stat.S_ISDIR(info.st_mode) and not path.is_symlink(), message, 'STORAGE')
    return path


def _root(db):
    return _private_dir(Path(db.root) / 'snapshots')


def _account_dir(db, account_id):
    check(isinstance(account_id, str) and re.fullmatch(r'[0-9a-f]{32}', account_id),
          '账号标识无效', 'STORAGE')
    return _private_dir(_root(db) / account_id)


def _keep_id(keep_id):
    check(isinstance(keep_id, str) and re.fullmatch(r'[0-9a-f]{32}', keep_id),
          '快照标识无效', 'STORAGE')
    return keep_id


def _paths(db, account_id, keep_id):
    base = _account_dir(db, account_id)
    keep = _keep_id(keep_id)
    return dict(base=base,
                archive=base / (keep + '.tar.gz'),
                meta=base / (keep + '.json'),
                baseline=base / (keep + '.base.json'),
                tmp=base / (keep + '.tar.gz.tmp'))


def _write_json(path, value):
    tmp = path.with_name(path.name + '.tmp')
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=1).encode('utf-8')
    try:
        with open(tmp, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise CloudError('STORAGE', '本机无法写入工作区快照，请检查磁盘与目录权限') from None


def _read_json(path):
    try:
        with open(path, 'rb') as handle:
            value = json.loads(handle.read(4 << 20))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        raise CloudError('STORAGE', '本机工作区快照记录损坏') from None
    check(isinstance(value, dict), '本机工作区快照记录损坏', 'STORAGE')
    return value


def load_baseline(db, account_id, keep_id):
    value = _read_json(_paths(db, account_id, keep_id)['baseline'])
    if value is None:
        return None
    lines = value.get('pip')
    check(isinstance(lines, list) and all(isinstance(x, str) for x in lines),
          '本机快照基线记录损坏', 'STORAGE')
    return lines


def save_baseline(db, account_id, keep_id, lines):
    check(isinstance(lines, list) and all(isinstance(x, str) for x in lines),
          'pip 基线清单无效', 'PROTOCOL')
    _write_json(_paths(db, account_id, keep_id)['baseline'], {'version': 1, 'pip': lines})


def load_meta(db, account_id, keep_id):
    return _read_json(_paths(db, account_id, keep_id)['meta'])


def has_archive(db, account_id, keep_id):
    return _paths(db, account_id, keep_id)['archive'].is_file()


def delete_keep(db, account_id, keep_id):
    paths = _paths(db, account_id, keep_id)
    for key in ('tmp', 'archive', 'meta', 'baseline'):
        try:
            paths[key].unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _marker(text, prefix):
    for line in reversed((text or '').splitlines()):
        line = line.strip()
        if line.startswith(prefix):
            try:
                value = json.loads(line[len(prefix):].strip())
            except ValueError:
                break
            check(isinstance(value, dict), '内核维护脚本返回无效结果', 'PROTOCOL')
            return value
    raise CloudError('PROTOCOL', '内核维护脚本未返回预期结果')


def capture_baseline(stop, api, session, reconnect, timeout=120):
    res = jupyter.run_code(api, session, PIP_CODE, stop=stop, timeout=timeout, reconnect=reconnect)
    check(res['reply'] == 'ok', '无法读取基线 pip 环境', 'KEEPALIVE')
    info = _marker(res['text'], PIP_MARKER)
    check(info.get('rc') == 0, '无法读取基线 pip 环境', 'KEEPALIVE')
    lines = info.get('lines')
    check(isinstance(lines, list) and all(isinstance(x, str) for x in lines),
          'pip 基线清单无效', 'PROTOCOL')
    return lines


def take_snapshot(stop, db, account_id, keep_id, runtime_id, api, session, reconnect, on_progress=None):
    if on_progress:
        on_progress('正在打包工作区与 pip 清单')
    res = jupyter.run_code(api, session, SNAPSHOT_CODE, stop=stop, timeout=1800, reconnect=reconnect)
    check(res['reply'] == 'ok', '快照打包失败：' + (res.get('error') or res.get('text') or '内核错误')[:180],
          'SNAPSHOT_FAILED')
    info = _marker(res['text'], SNAPSHOT_MARKER)
    check(not info.get('error'), '快照打包失败：' + str(info.get('error'))[:180], 'SNAPSHOT_FAILED')
    size = info.get('size')
    check(type(size) is int and 0 < size <= MAX_ARCHIVE_BYTES, '快照归档大小无效', 'SNAPSHOT_FAILED')
    pip = info.get('pip')
    check(isinstance(pip, list) and all(isinstance(x, str) for x in pip),
          '快照 pip 清单无效', 'PROTOCOL')
    baseline = load_baseline(db, account_id, keep_id)
    if baseline is None:
        save_baseline(db, account_id, keep_id, pip)
        added = []
    else:
        added = sorted(set(pip) - set(baseline))
    paths = _paths(db, account_id, keep_id)
    tmp = paths['tmp']
    try:
        if on_progress:
            on_progress('正在下载工作区快照')
        total, sha256 = api.contents_download_raw(
            'content/.flow-workspace.tar.gz', tmp, stop=stop, max_bytes=MAX_ARCHIVE_BYTES)
        check(total == size, '快照归档下载不完整', 'SNAPSHOT_FAILED')
        if on_progress:
            on_progress('正在保存工作区快照')
        os.replace(tmp, paths['archive'])
        try:
            os.chmod(paths['archive'], 0o600)
        except OSError:
            pass
        meta = dict(version=2, createdAt=now(), bytes=size, sha256=sha256,
                    runtimeId=runtime_id, packages=added, pip=pip)
        _write_json(paths['meta'], meta)
        return meta
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise CloudError('STORAGE', '本机无法保存工作区快照，请检查磁盘与目录权限') from None
    finally:
        try:
            api.contents_delete('content/.flow-workspace.tar.gz')
        except Exception:
            pass
        try:
            tmp.unlink()
        except OSError:
            pass


def restore_snapshot(stop, db, account_id, keep_id, runtime_id, api, session, reconnect, on_progress=None):
    meta = load_meta(db, account_id, keep_id)
    paths = _paths(db, account_id, keep_id)
    if meta is None:
        return None
    if not paths['archive'].is_file():
        return dict(ok=False, bytes=0, packages=0, warning='快照元数据存在但归档缺失')
    expected_hash = meta.get('sha256')
    expected_size = meta.get('bytes')
    check(isinstance(expected_hash, str) and len(expected_hash) == 64,
          '快照摘要无效', 'STORAGE')
    check(type(expected_size) is int and expected_size > 0, '快照大小无效', 'STORAGE')
    total = paths['archive'].stat().st_size
    check(total == expected_size, '快照归档大小不符，可能被截断', 'STORAGE')
    count = (total + CHUNK_SIZE - 1) // CHUNK_SIZE
    uploaded = []
    try:
        with open(paths['archive'], 'rb') as handle:
            for index in range(count):
                if stop is not None and stop.is_set():
                    raise CloudError('CLOSED', '已停止')
                chunk = handle.read(CHUNK_SIZE)
                check(chunk and len(chunk) == min(CHUNK_SIZE, total - index * CHUNK_SIZE),
                      '快照归档读取失败', 'STORAGE')
                name = 'content/.flow-restore-%d' % index
                if on_progress:
                    on_progress('正在上传恢复分片 %d/%d' % (index + 1, count))
                api.contents_put(name, chunk, timeout=(10, 120))
                uploaded.append(name)
        if on_progress:
            on_progress('正在校验并恢复工作区文件')
        code = RESTORE_CODE.replace('@@HASH@@', expected_hash).replace('@@COUNT@@', str(count))
        res = jupyter.run_code(api, session, code, stop=stop, timeout=1800, reconnect=reconnect)
        check(res['reply'] == 'ok', '快照解压失败：' + (res.get('error') or res.get('text') or '内核错误')[:180],
              'RESTORE_FAILED')
        info = _marker(res['text'], RESTORE_MARKER)
        check(info.get('ok') is True, '快照解压失败：' + str(info.get('error') or '校验未通过')[:180],
              'RESTORE_FAILED')
    finally:
        for name in uploaded:
            try:
                api.contents_delete(name)
            except Exception:
                pass
        try:
            api.contents_delete('content/.flow-workspace.tar.gz')
        except Exception:
            pass
    pip_lines = meta.get('pip')
    packages = meta.get('packages') or []
    warning = ''
    installed = 0
    if isinstance(pip_lines, list) and pip_lines and all(isinstance(x, str) for x in pip_lines):
        if on_progress:
            on_progress('正在核对并恢复 pip 环境')
        pip_path = 'content/.flow-snapshot-pip.txt'
        req = 'content/.flow-requirements.txt'
        try:
            data = ('\n'.join(pip_lines) + '\n').encode('utf-8')
            check(len(data) <= 8 << 20, 'pip 清单过大', 'SNAPSHOT_FAILED')
            api.contents_put(pip_path, data, timeout=(10, 60))
            res = jupyter.run_code(api, session, PIP_RESTORE_CODE, stop=stop, timeout=1800, reconnect=reconnect)
            if res['reply'] == 'ok':
                info = _marker(res['text'], PIP_RESTORE_MARKER)
                installed = int(info.get('installed') or 0) if isinstance(info.get('installed'), int) else 0
                warning = ('' if info.get('rc') == 0 else
                           'pip 包恢复未完全成功：' + str(info.get('tail') or '')[-160:].replace('\n', ' '))
            else:
                warning = 'pip 包恢复脚本失败：' + (res.get('error') or '')[:160]
        except CloudError as exc:
            warning = 'pip 包恢复未完成：' + str(exc)[:160]
        finally:
            for name in (pip_path, req):
                try:
                    api.contents_delete(name)
                except Exception:
                    pass
    elif isinstance(packages, list) and packages and all(isinstance(x, str) for x in packages):
        if on_progress:
            on_progress('正在恢复 %d 个 pip 包' % len(packages))
        req = 'content/.flow-requirements.txt'
        try:
            api.contents_put(req, ('\n'.join(packages) + '\n').encode('utf-8'), timeout=(10, 60))
            res = jupyter.run_code(api, session, PIP_RESTORE_CODE.replace(
                "/content/.flow-snapshot-pip.txt", "/content/.flow-requirements.txt"),
                stop=stop, timeout=1800, reconnect=reconnect)
            if res['reply'] == 'ok':
                info = _marker(res['text'], PIP_RESTORE_MARKER)
                installed = int(info.get('installed') or 0) if isinstance(info.get('installed'), int) else 0
                warning = ('' if info.get('rc') == 0 else
                           'pip 包恢复未完全成功：' + str(info.get('tail') or '')[-160:].replace('\n', ' '))
            else:
                warning = 'pip 包恢复脚本失败：' + (res.get('error') or '')[:160]
        except CloudError as exc:
            warning = 'pip 包恢复未完成：' + str(exc)[:160]
        finally:
            try:
                api.contents_delete(req)
            except Exception:
                pass
    elif packages:
        warning = '快照中的 pip 包清单格式无效'
    return dict(ok=True, bytes=total, packages=installed, warning=warning)
