"""Local confirmation, idempotent admission and fenced worker lifecycle."""

import hmac
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from uuid import uuid4

from . import contract, persistence, resources
from .colab import Colab
from .journal import Journal, Task, now
from .jupyter import Jupyter, Local, hidden_session
from .oauth import OAuth
from .transport import CloudError, HttpError, check, digest

KEEPALIVE_INTERVAL_MS = 5 * 60 * 1000
PRESENCE_INTERVAL_MS = 60 * 1000
SNAPSHOT_RETRY_MS = 2 * 60 * 1000
RENEW_RETRY_MS = 5 * 60 * 1000
KEEPALIVE_RETRY_MS = 60 * 1000


class Cloud:
    @staticmethod
    def describe_actions() -> list[dict]:
        return [dict(name=name, label=label, mode='read' if name == 'cloudStatus' else 'confirm')
                for name, (label, _) in contract.ACTIONS.items()]

    def __init__(self, state_dir: str):
        self.db = Journal(state_dir)
        contract.migrate_accounts(self.db)
        self.oauth = OAuth(self.db.namespace)
        contract.prune_foreign_accounts(self.db, self.oauth.client_digest)
        self.local = Local()
        self.outputs = OrderedDict()
        self._secret = secrets.token_bytes(32)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads = set()
        self._keep_alive_busy = set()
        self._snapshot_busy = set()
        self._presence_busy = set()
        with self.db.mutex:
            try:
                self._recover()
                self._spawn(self._watch)
            except Exception:
                self._stop.set()
                if not self._threads:
                    self.db.close()
                raise

    def accounts(self) -> dict:
        return contract.account_rows(self.db)

    def _open(self):
        check(not self._stop.is_set(), '本代实例已退役', 'CLOSED')

    def close(self) -> None:
        # Bound the entire handoff, including waiting for an in-flight transaction.
        # A timeout must never be acknowledged as successful retirement.
        end = time.monotonic() + 2
        self._stop.set()
        self._wake.set()
        timeout = '云端作业尚未交接或写锁尚未释放，请等待原进程退出'
        check(self.db.mutex.acquire(timeout=2), timeout, 'CLOSE_TIMEOUT')
        try:
            self.outputs.clear()
            threads = tuple(self._threads)
            if not threads:
                try:
                    self.db.close()
                except Exception:
                    raise CloudError('CLOSE_FAILED', '无法关闭云端记录和写锁') from None
        finally:
            self.db.mutex.release()
        # The last worker releases the lock, never an overlapping generation.
        for thread in threads:
            thread.join(max(0, end - time.monotonic()))
        check(not any(thread.is_alive() for thread in threads) and self.db.db is None and self.db.lock.closed,
              timeout, 'CLOSE_TIMEOUT')

    def _spawn(self, function, *args):
        def worker():
            try:
                function(*args)
            finally:
                with self.db.mutex:
                    self._threads.discard(threading.current_thread())
                    if self._stop.is_set() and not self._threads:
                        self.db.close()
        thread = threading.Thread(target=worker, daemon=True, name='flow.cloud')
        self._threads.add(thread)
        try:
            thread.start()
        except RuntimeError:
            self._threads.discard(thread)
            raise CloudError('BUSY', '无法启动工作线程，请核实作业') from None

    def call(self, action: str, params: dict, phase: str, request_id: str, revision: str = '') -> dict:
        try:
            with self.db.mutex:
                self._open()
                check(isinstance(request_id, str) and 0 < len(request_id) <= 256, '请求标识无效')
                check(phase in ('preview', 'execute'), '请求阶段无效')
                contract.validate(action, params)
                if action == 'cloudStatus':
                    check(phase == 'execute' and not revision, '读取状态无需确认')
                    return contract.snapshot(self)
                encoded = json.dumps(params, ensure_ascii=False, allow_nan=False)
                check(len(encoded.encode()) <= 224 * 1024, '动作参数过大')
                params = json.loads(encoded)  # independent of caller mutation after acceptance
                preview = phase == 'preview'
                if preview:
                    check(not revision, '预览不能指定旧确认版本')
                    nonce = f'{now():016x}' + secrets.token_hex(8)
                else:
                    check(isinstance(revision, str) and re.fullmatch('[0-9a-f]{96}', revision),
                          '请先由宿主预览和确认', 'CONFIRMATION')
                    nonce = revision[:32]
                    key = digest(request_id)
                    fingerprint = digest([action, params, revision])
                    prior = self.db.previous(key, fingerprint)
                    if prior:
                        return contract.project(prior, 'jobId status')
                    check(0 <= now() - int(nonce[:16], 16) < 180000 and
                          not self.db.previous('preview:' + nonce, fingerprint), '预览已过期或已使用', 'CONFLICT')
                summary, binding, data = contract.plan(self, action, params)
                payload = digest([nonce, action, params, binding])
                expected = nonce + hmac.digest(self._secret, payload.encode(), 'sha256').hex()
                if preview:
                    return dict(summary=summary, revision=expected)
                check(hmac.compare_digest(revision, expected), '预览目标或内容已变化，请重新确认', 'CONFLICT')
                with self.db.transaction():
                    job = self._admit(action, params, data)
                    self.db.remember(key, fingerprint, job['jobId'])
                    self.db.remember('preview:' + nonce, fingerprint, job['jobId'])
                if action != 'cloudCancel':
                    self._spawn(self._run, job['jobId'], params)
                return contract.project(job, 'jobId status')
        except CloudError:
            raise
        except (TypeError, ValueError, RecursionError):
            raise CloudError('INVALID_ARGUMENT', '参数不是受支持的 JSON 对象') from None
        except Exception:
            raise CloudError('STORAGE', '无法核实本机作业状态，请检查目标设备') from None

    def _admit(self, action, params, data):
        db = self.db
        owner = data.get('owner') or ''
        account = contract.account_rows(db).get(owner) if owner else None
        if account is None:
            account = contract.active_account(db)
        if action == 'cloudReconcile':
            return db.patch(params['jobId'], status='queued', message='正在核实原作业，不重发')
        row = resources.resources(db, account).get(data.get('runtimeId'))
        job = contract.new_job(action, data, row)
        if action == 'cloudCancel':
            db.patch(params['jobId'], cancel=True, status='cancelling', message='已请求取消，等待核实')
            job.update(status='succeeded', message='已登记取消请求，最终状态请查看原作业')
        if action == 'colabCreate':
            row = contract.project(job, 'runtimeId spec releasePolicy createdAt deadline')
            row.update(status='creating', version='', createJob=job['jobId'],
                       releaseStatus='armed' if row['releasePolicy'] == 'whenIdle' else 'manual',
                       autoRenew=bool(job.get('autoRenew')), keepAlive=bool(job.get('keepAlive')),
                       leaseMinutes=int(job.get('maxMinutes') or 30),
                       keepId=job.get('keepId', ''), restoreState='none', renewCount=0)
            resources.save_runtime(db, account, row)
        if action == 'colabRelease':
            row.update(releaseStatus='releasing', releaseJob=job['jobId'])
            resources.save_runtime(db, account, row)
        db.record(job)
        return job

    def _run(self, job_id, params):
        with self.db.transaction():
            job = self.db.job(job_id)
            if not job.get('cancel'):
                job = self.db.patch(job_id, status='running')
        task = Task(self.db, job, self._stop)
        try:
            task.check_open()
            check(not task.cancelled() or job.get('submitted'), '已取消，未派发', 'CANCELLED')
            status, message = self._dispatch(task, params)
        except Exception as error:
            status = 'unknown' if task.job.get('submitted') else 'failed'
            message = '目标未返回可核实的结果，请检查设备和依赖'
            if isinstance(error, CloudError):
                message = str(error)
                if error.code == 'CANCELLED' or error.code == 'DENIED' and task.cancelled():
                    status = 'cancelled'
                if error.code == 'REJECTED':
                    status = 'failed'
                if error.code == 'UNVERIFIED' and task.job.get('submitted'):
                    status = 'unknown'
            if isinstance(error, ImportError):
                message = '缺少可选依赖，请安装 adapters/requirements.txt'
            if status == 'unknown':
                message += '；结果待核实，请对账或在目标设备手动处理'
        with self.db.transaction():
            if self._stop.is_set() and status == 'unknown' and job['action'] in contract.RECONCILABLE:
                return  # retain the durable in-flight record for next published generation
            job = self.db.patch(job_id, status=status, message=message)
            output = task.output.result()
            if output and not self._stop.is_set():
                self.outputs[job_id] = output
                while len(self.outputs) > 16:
                    self.outputs.popitem(last=False)
            self._settle(job)
        self._wake.set()

    def _dispatch(self, task, params):
        job = task.job
        action = job['action']
        owner = job.get('owner') or ''
        account = contract.account_rows(self.db).get(owner) if owner else None
        if action == 'colabRevoke' and not owner:
            account = contract.account_rows(self.db).get(job.get('accountId') or '')
        if owner:
            check(account and account['id'] == owner, '原账户授权不可用，未切换目标', 'IDENTITY')
        if action == 'colabSelectAccount':
            target = params.get('accountId')
            with self.db.transaction():
                rows = contract.account_rows(self.db)
                check(target in rows, '要切换的 Colab 账号不存在，请刷新', 'NOT_FOUND')
                self.db.set('activeAccount', target)
            return 'succeeded', '已切换当前 Colab 账号'
        if action in contract.AUTH:
            return self._authorize(task, account, params)
        if action.startswith('jupyter'):
            return resources.notebook(task, self.oauth, account, params)
        check(account, '请先在目标设备授权 Colab', 'REAUTHORIZE')
        handler = {'colabRefresh': resources.refresh, 'colabCreate': resources.create,
                   'colabRenew': resources.renew, 'colabRelease': resources.release}[action]
        return handler(task, Colab(self.oauth, account))

    def _authorize(self, task, account, params):
        if task.job['action'] == 'colabAuthorize':
            def cancelled():
                return self._stop.is_set() or task.cancelled()
            rows = contract.account_rows(self.db)
            new = self.oauth.authorize(rows, cancelled)
            with self.db.transaction():
                current = contract.account_rows(self.db)
                previous = current.get(new['id'])
                current[new['id']] = new
                self.db.set('accounts', current)
                self.db.set('activeAccount', new['id'])
                self.db.set('subscription:' + new['id'], None)
                self.db.set('specs:' + new['id'], [])
                self.db.set('refreshedAt:' + new['id'], None)
            if previous and previous.get('grant') != new['grant']:
                try:
                    self.oauth.discard(previous)
                except CloudError:
                    return 'succeeded', '新授权生效并已设为当前账号；原系统凭据清理未核实，请手动检查'
            return 'succeeded', '已授权并设为当前 Colab 账号，请同步 Colab 订阅与实例'
        check(account, '请先选择要撤销的 Colab 账号', 'REAUTHORIZE')
        rows = contract.account_rows(self.db)
        check(rows.get(account['id']), '原账号授权不可用', 'IDENTITY')
        task.dispatch()
        self.oauth.revoke(account)
        with self.db.transaction():
            current = contract.account_rows(self.db)
            current.pop(account['id'], None)
            active = self.db.get('activeAccount')
            if active == account['id'] or active not in current:
                active = next(iter(current), '')
            self.db.set('accounts', current)
            self.db.set('activeAccount', active)
            self.db.set('subscription:' + account['id'], None)
            self.db.set('specs:' + account['id'], [])
            self.db.set('refreshedAt:' + account['id'], None)
        self.outputs.clear()
        if current:
            return 'succeeded', '已撤销当前账号授权，未释放其实例；其他已授权账号保留'
        return 'succeeded', '已撤销授权，未释放实例'

    def _settle(self, job):
        action, status = job['action'], job['status']
        db = self.db
        owner = job.get('owner') or ''
        account = contract.account_rows(db).get(owner) if owner else None
        if action.startswith('jupyter') and status == 'unknown' and job.get('sessionId'):
            session = db.get('sessions', {}).get(job['sessionId'])
            if session:
                session['status'] = 'unverified'
                resources.update(db, 'sessions', session['sessionId'], session)
        if not owner or not account or account['id'] != owner:
            return
        if action in ('colabCreate', 'colabRenew'):
            row = resources.find_created_row(db, account, job['jobId'])
        else:
            row = resources.resources(db, account).get(job.get('runtimeId'))
        if not row or not row.get('createJob') or row.get('releasedAt'):
            return
        if action in ('colabCreate', 'colabRenew') and not row.get('receipt'):
            if status in ('failed', 'cancelled'):
                resources.update(db, 'runtimes:' + job['owner'], row['runtimeId'], None)
                if action == 'colabRenew':
                    old = resources.resources(db, account).get(job.get('renewFrom'))
                    if old and not old.get('releasedAt'):
                        old['keepAliveError'] = ('自动续租未完成：' + str(job.get('message', '')))[:200]
                        resources.save_runtime(db, account, old)
                return
            row.update(status='unverified', releaseStatus='unverified')
        if action == 'colabRenew' and status == 'unknown':
            old = resources.resources(db, account).get(job.get('renewFrom'))
            if old and not old.get('releasedAt'):
                old['keepAliveError'] = '自动续租结果待核实，请先处理未知作业'
                resources.save_runtime(db, account, old)
        if action == 'colabRelease':
            row.update(releaseStatus='unverified' if status == 'unknown' else 'manualRequired')
        if action in ('jupyterExecute', 'jupyterDisconnect') or (
                action in ('colabCreate', 'jupyterConnect') and status != 'succeeded'):
            row.update(cleanup=True, lastSession=job.get('sessionId'))
        if row.get('receipt') and resources.owned(row) and row['releaseStatus'] == 'unverified' and not row.get('releaseJob'):
            row.update(releaseStatus='armed' if row['releasePolicy'] == 'whenIdle' else 'manual')
        if row.get('autoRenew') and row.get('receipt'):
            if action == 'jupyterExecute' and status != 'unknown':
                row['snapshotDue'] = True
                row['snapshotRetryAt'] = 0
            elif action == 'jupyterDisconnect' and status == 'succeeded':
                row['snapshotDue'] = True
                row['snapshotRetryAt'] = 0
        resources.save_runtime(db, account, row)

    def _recover(self):
        accounts = contract.account_rows(self.db)
        for job in self.db.interrupted:
            if not job.get('submitted'):
                with self.db.transaction():
                    self._settle(self.db.job(job['jobId']))
                continue
            owner = job.get('owner') or ''
            account = accounts.get(owner) if owner else None
            if job['action'] not in contract.RECONCILABLE or (owner and (
                    not account or account['scope'] != 'full')):
                continue
            with self.db.transaction():
                self.db.patch(job['jobId'], status='queued', message='正在恢复原作业，不重新派发')
            self._spawn(self._run, job['jobId'], {})
        self.db.interrupted.clear()

    def _watch(self):
        # Local clock and opt-in keepalive only; status reads never touch the network.
        while not self._stop.is_set():
            self._wake.wait(2)
            self._wake.clear()
            with self.db.mutex:
                if self._stop.is_set():
                    break
                ts = now()
                active_jobs = self.db.jobs(active=True)
                unresolved_jobs = self.db.unresolved()
                for account in contract.account_rows(self.db).values():
                    if account['scope'] != 'full':
                        continue
                    for row in list(resources.resources(self.db, account).values()):
                        if row.get('releasedAt') or not resources.owned(row):
                            continue
                        if row.get('autoRenew'):
                            period = max(1, int(row.get('leaseMinutes') or 30)) * 60000
                            if row['deadline'] - ts <= period // 2:
                                with self.db.transaction():
                                    row['deadline'] = ts + period
                                    row['renewedAt'] = ts
                                    if row.get('status') == 'expired':
                                        row['status'] = 'ready'
                                    resources.save_runtime(self.db, account, row)
                        expired = not row.get('autoRenew') and row['deadline'] <= ts
                        if expired and row['status'] != 'expired':
                            with self.db.transaction():
                                row['status'] = 'expired'
                                resources.save_runtime(self.db, account, row)
                        if row['releaseStatus'] == 'armed' and (expired or row.get('cleanup')):
                            self._auto_release(account, row)
                        rid = row['runtimeId']
                        if row.get('autoRenew') and row.get('receipt') and not row.get('lost'):
                            if row.get('status') == 'missing':
                                if ts >= int(row.get('renewRetryAt') or 0) and len(active_jobs) < 6:
                                    busy = any(j.get('owner') == account['id']
                                               and (j.get('runtimeId') == rid or j.get('renewFrom') == rid)
                                               for j in active_jobs + unresolved_jobs)
                                    if not busy:
                                        self._auto_renew_start(account, row, ts)
                            else:
                                if (row.get('status') in ('ready', 'available', 'expired')
                                        and rid not in self._presence_busy
                                        and ts - int(row.get('presenceAt') or 0) >= PRESENCE_INTERVAL_MS
                                        and not any(j.get('runtimeId') == rid
                                                    or (j.get('owner') == account['id']
                                                        and j['action'] in contract.AUTH + ('colabRefresh',))
                                                    for j in active_jobs)):
                                    self._presence_busy.add(rid)
                                    self._spawn_detached(self._auto_renew_presence, account['id'], rid)
                                if (row.get('snapshotDue') and row.get('status') in ('ready', 'available')
                                        and rid not in self._snapshot_busy
                                        and ts >= int(row.get('snapshotRetryAt') or 0)
                                        and not any(j.get('runtimeId') == rid
                                                    or j.get('owner') == account['id']
                                                    for j in active_jobs)):
                                    self._snapshot_busy.add(rid)
                                    with self.db.transaction():
                                        row['snapshotState'] = 'saving'
                                        row['snapshotMessage'] = '正在准备保存快照'
                                        resources.save_runtime(self.db, account, row)
                                    self._spawn_detached(self._workspace_snapshot, account['id'], rid)
                        last_attempt = max(int(row.get('keepAliveAt') or 0),
                                           int(row.get('keepAliveTryAt') or 0))
                        interval = (KEEPALIVE_RETRY_MS if row.get('keepAliveError')
                                    else KEEPALIVE_INTERVAL_MS)
                        if (row.get('keepAlive') and not row.get('lost') and not expired
                                and row.get('status') in ('ready', 'available')
                                and rid not in self._keep_alive_busy
                                and ts - last_attempt >= interval
                                and not any(j.get('runtimeId') == rid
                                            or j.get('owner') == account['id']
                                            or j['action'] in contract.AUTH + ('colabRefresh',)
                                            for j in active_jobs)):
                            self._keep_alive_busy.add(rid)
                            self._spawn_detached(self._keep_alive, account['id'], rid)

    def _spawn_detached(self, function, *args):
        def worker():
            try:
                function(*args)
            except Exception:
                pass
        threading.Thread(target=worker, daemon=True, name='flow.keepalive').start()

    def _keep_alive_update(self, owner, rid, identity, **fields):
        with self.db.mutex:
            if self._stop.is_set() or self.db.db is None:
                return False
            accounts = contract.account_rows(self.db)
            account = accounts.get(owner)
            rows = resources.resources(self.db, account) if account else {}
            current = rows.get(rid)
            if not current or current.get('identity') != identity or current.get('releasedAt'):
                return False
            with self.db.transaction():
                current.update(fields)
                resources.save_runtime(self.db, account, current)
            return True

    def _record_hidden_kernel(self, owner, rid, identity, kid):
        with self.db.mutex:
            if self._stop.is_set() or self.db.db is None:
                return
            account = contract.account_rows(self.db).get(owner)
            row = resources.resources(self.db, account).get(rid) if account else None
            if not row or row.get('identity') != identity or row.get('releasedAt'):
                return
            known = list(row.get('keepAliveKernels') or [])
            previous = row.get('keepAliveKernel')
            if previous and previous not in known:
                known.append(previous)
            if kid not in known:
                known.append(kid)
            with self.db.transaction():
                row.update(keepAliveKernel=kid, keepAliveKernels=known)
                resources.save_runtime(self.db, account, row)

    def _keep_alive(self, owner, rid):
        identity = None
        try:
            with self.db.mutex:
                if self._stop.is_set():
                    return
                account = contract.account_rows(self.db).get(owner)
                row = resources.resources(self.db, account).get(rid) if account else None
                if (not account or account.get('scope') != 'full' or not row or row.get('releasedAt')
                        or row.get('lost') or not row.get('identity')):
                    return
                account, identity = dict(account), row['identity']
                saved_kernel = row.get('keepAliveKernel') or ''
                auto_renew = bool(row.get('autoRenew'))
            client = Colab(self.oauth, account)
            try:
                conn = client.connection_for(rid, identity)
            except CloudError as exc:
                if exc.code == 'NOT_FOUND':
                    if auto_renew:
                        self._keep_alive_update(owner, rid, identity, status='missing',
                                                keepAliveTryAt=now(),
                                                keepAliveError='Colab 分配清单未找到实例，等待自动续租')
                    else:
                        self._keep_alive_update(owner, rid, identity, lost=True, status='missing',
                                                releaseStatus='unverified', keepAliveTryAt=now(),
                                                keepAliveError='Colab 分配清单未找到实例，可能已被平台回收；请刷新核实')
                    return
                raise
            def remember(kid):
                self._record_hidden_kernel(owner, rid, identity, kid)
            kid = Jupyter(conn).keepalive(saved_kernel, on_created=remember)
            self._keep_alive_update(owner, rid, identity, keepAliveAt=now(),
                                    keepAliveTryAt=now(), keepAliveKernel=kid, keepAliveError='')
        except CloudError as exc:
            if identity:
                self._keep_alive_update(owner, rid, identity, keepAliveTryAt=now(),
                                        keepAliveError=('保活失败：' + str(exc))[:200])
        except Exception:
            if identity:
                self._keep_alive_update(owner, rid, identity, keepAliveTryAt=now(),
                                        keepAliveError='保活心跳失败，请检查网络、依赖或实例状态')
        finally:
            with self.db.mutex:
                self._keep_alive_busy.discard(rid)

    def _auto_renew_start(self, account, row, ts):
        owner, rid = account['id'], row['runtimeId']
        with self.db.transaction():
            if not row.get('keepId'):
                row['keepId'] = uuid4().hex
            row['status'] = 'missing'
            row['renewRetryAt'] = ts + RENEW_RETRY_MS
            row['keepAliveError'] = '实例已被回收，正在自动续租'
            resources.save_runtime(self.db, account, row)
            job = contract.new_renew_job(owner, row)
            new_row = resources.renew_row(job, row, ts)
            resources.save_runtime(self.db, account, new_row)
            self.db.record(job)
        self._spawn(self._run, job['jobId'], {})

    def _auto_renew_presence(self, owner, rid):
        identity = None
        try:
            with self.db.mutex:
                if self._stop.is_set() or self.db.db is None:
                    return
                account = contract.account_rows(self.db).get(owner)
                row = resources.resources(self.db, account).get(rid) if account else None
                if (not account or account.get('scope') != 'full' or not row or row.get('releasedAt')
                        or row.get('lost') or not row.get('identity') or not row.get('autoRenew')):
                    return
                account, identity, status = dict(account), row['identity'], row.get('status')
            client = Colab(self.oauth, account)
            try:
                client.connection_for(rid, identity)
            except CloudError as exc:
                if exc.code == 'NOT_FOUND':
                    self._keep_alive_update(owner, rid, identity, presenceAt=now(), status='missing',
                                            keepAliveError='Colab 分配清单未找到实例，等待自动续租')
                    return
                raise
            fields = dict(presenceAt=now())
            if status == 'missing':
                fields.update(status='ready', keepAliveError='')
            self._keep_alive_update(owner, rid, identity, **fields)
        except CloudError as exc:
            if identity:
                self._keep_alive_update(owner, rid, identity, presenceAt=now(),
                                        keepAliveError=('实例检查失败：' + str(exc))[:200])
        except Exception:
            if identity:
                self._keep_alive_update(owner, rid, identity, presenceAt=now(),
                                        keepAliveError='实例状态检查失败，请检查网络或实例状态')
        finally:
            with self.db.mutex:
                self._presence_busy.discard(rid)

    def _workspace_snapshot(self, owner, rid):
        identity = None
        try:
            with self.db.mutex:
                if self._stop.is_set() or self.db.db is None:
                    return
                account = contract.account_rows(self.db).get(owner)
                row = resources.resources(self.db, account).get(rid) if account else None
                if (not account or account.get('scope') != 'full' or not row or row.get('releasedAt')
                        or row.get('lost') or not row.get('identity') or not row.get('autoRenew')
                        or not row.get('receipt') or not row.get('keepId')):
                    return
                account, identity = dict(account), row['identity']
                keep_id, saved_kernel = row['keepId'], row.get('keepAliveKernel') or ''
            client = Colab(self.oauth, account)
            def reconnect():
                return client.connection_for(rid, identity)
            try:
                conn = reconnect()
            except CloudError as exc:
                if exc.code == 'NOT_FOUND':
                    self._keep_alive_update(owner, rid, identity, status='missing',
                                            snapshotState='failed', snapshotMessage='实例已被回收，等待自动续租',
                                            snapshotRetryAt=now() + SNAPSHOT_RETRY_MS,
                                            keepAliveError='Colab 分配清单未找到实例，等待自动续租')
                    return
                raise
            api = Jupyter(conn)
            def keep_kernel(kid):
                self._record_hidden_kernel(owner, rid, identity, kid)
            kid = api.keepalive(saved_kernel, on_created=keep_kernel)
            self._keep_alive_update(owner, rid, identity, keepAliveKernel=kid,
                                    keepAliveAt=now(), keepAliveTryAt=now())
            session = hidden_session(conn, kid, keep_id)
            if persistence.load_baseline(self.db, owner, keep_id) is None:
                lines = persistence.capture_baseline(self._stop, api, session, reconnect)
                persistence.save_baseline(self.db, owner, keep_id, lines)
            def progress(message):
                self._keep_alive_update(owner, rid, identity, snapshotMessage=message)
            meta = persistence.take_snapshot(self._stop, self.db, owner, keep_id, rid, api, session,
                                             reconnect, on_progress=progress)
            updated = self._keep_alive_update(
                owner, rid, identity, snapshotAt=meta['createdAt'], snapshotBytes=meta['bytes'],
                snapshotState='saved', snapshotMessage='', snapshotDue=False, snapshotRetryAt=0,
                keepAliveAt=now(), keepAliveTryAt=now(), keepAliveError='')
            if not updated and not self._stop.is_set():
                with self.db.mutex:
                    if self._stop.is_set() or self.db.db is None:
                        return
                    account_now = contract.account_rows(self.db).get(owner)
                    rows = resources.resources(self.db, account_now) if account_now else {}
                    if not any(r.get('keepId') == keep_id and not r.get('releasedAt') and not r.get('lost')
                               for r in rows.values()):
                        persistence.delete_keep(self.db, owner, keep_id)
        except CloudError as exc:
            if self._stop.is_set():
                return
            if identity:
                if exc.code == 'NOT_FOUND':
                    self._keep_alive_update(owner, rid, identity, status='missing',
                                            snapshotState='failed', snapshotMessage='实例已被回收，等待自动续租',
                                            snapshotRetryAt=now() + SNAPSHOT_RETRY_MS,
                                            keepAliveError='Colab 分配清单未找到实例，等待自动续租')
                else:
                    self._keep_alive_update(owner, rid, identity, snapshotState='failed',
                                            snapshotMessage=str(exc)[:200],
                                            snapshotRetryAt=now() + SNAPSHOT_RETRY_MS)
        except Exception:
            if identity and not self._stop.is_set():
                self._keep_alive_update(owner, rid, identity, snapshotState='failed',
                                        snapshotMessage='工作区快照保存失败，请检查本机磁盘、目录权限或实例状态',
                                        snapshotRetryAt=now() + SNAPSHOT_RETRY_MS)
        finally:
            with self.db.mutex:
                self._snapshot_busy.discard(rid)

    def retire_summary(self) -> str:
        """Plain-text obligations the user must see before stopping this instance."""
        with self.db.mutex:
            accounts = contract.account_rows(self.db)
            active = self.db.jobs(active=True)
            unresolved = self.db.unresolved()
            rows = []
            for account in accounts.values():
                rows.extend(resources.resources(self.db, account).values())
            owned_live = [row['runtimeId'] for row in rows
                          if row.get('createJob') and not row.get('releasedAt') and not row.get('lost')]
            borrowed = [row['runtimeId'] for row in rows if row.get('releaseStatus') == 'borrowed']
            kernels = list(self.db.get('sessions', {}).values())
        lines = []
        if active:
            lines.append('云端活动作业 ' + str(len(active)) + ' 项：' + '、'.join(
                f"{j['action']}({j['status']}, {j['jobId']})" for j in active[:6]))
        if unresolved:
            lines.append('云端待核实作业 ' + str(len(unresolved)) + ' 项：' + '、'.join(
                f"{j['action']}({j['jobId']})" for j in unresolved[:6]))
        if owned_live:
            lines.append('自建实例 ' + str(len(owned_live)) + ' 个尚未释放：' + '、'.join(owned_live[:8]))
        if borrowed:
            lines.append('借用实例 ' + str(len(borrowed)) + ' 个：' + '、'.join(borrowed[:8]))
        if kernels:
            lines.append('已连接内核会话 ' + str(len(kernels)) + ' 个：' + '、'.join(
                s['sessionId'] for s in kernels[:8]))
        if accounts or active or unresolved or owned_live or borrowed or kernels:
            lines.append('停用或退役不会释放云端实例，自动回收、自动续期、保活与工作区快照保存将暂停，也不会撤销已授权账号；'
                         '请先在插件内断开会话、释放自建实例并核实待处理作业。')
        text = '\n'.join(lines)
        return text if len(text) <= 3500 else text[:3490] + '…（摘要过长，请在插件内核对）'

    def _auto_release(self, account, row):
        rid = row['runtimeId']
        active = self.db.jobs(active=True)
        if len(active) >= 6 or any(j.get('runtimeId') == rid or (
                j.get('owner') == account['id'] and j['action'] in contract.AUTH + ('colabRefresh',)) for j in active):
            return
        if any(j.get('runtimeId') == rid and j['owner'] == account['id'] for j in self.db.unresolved()):
            if row['status'] not in ('unverified', 'expired'):
                with self.db.transaction():
                    row['status'] = 'unverified'
                    resources.save_runtime(self.db, account, row)
            return
        live = [s for s in resources.sessions(self.db, account).values() if s['runtimeId'] == rid]
        data = dict(owner=account['id'], remote=True, runtimeId=rid, identity=row['identity'], automatic=True)
        if len(live) == 1 and (not row.get('lastSession') or live[0]['sessionId'] == row['lastSession']):
            data['sessionId'] = live[0]['sessionId']
        with self.db.transaction():
            job = self._admit('colabRelease', {}, data)
        self._spawn(self._run, job['jobId'], {})
