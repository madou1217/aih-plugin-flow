"""Account-bound runtime receipts, tunnel assignment tracking and verified release."""

import os
from uuid import uuid4

from . import persistence
from .colab import Colab, spec, specs_from_usage
from .journal import now
from .jupyter import Jupyter, Local, execute, hidden_session
from .transport import CloudError, HttpError, check, digest


def resources(db, account):
    return db.get('runtimes:' + account['id'], {}) if account else {}


def sessions(db, account):
    owner = account['id'] if account else ''
    return {k: v for k, v in db.get('sessions', {}).items() if v['owner'] in ('', owner)}


def update(db, key, item, value):
    rows = db.get(key, {})
    if value is None:
        rows.pop(item, None)
    else:
        rows[item] = value
    db.set(key, rows)


def save_runtime(db, account, row):
    update(db, 'runtimes:' + account['id'], row['runtimeId'], row)


def runtime_fields(row):
    return {k: row[k] for k in ('runtimeId', 'spec', 'version')}


def owned(row):
    return bool(row.get('createJob') and row.get('receipt') and row.get('identity') and not row.get('lost'))


def find_created_row(db, account, job_id):
    for row in resources(db, account).values():
        if row.get('createJob') == job_id:
            return row
    return None


def _assign_rejection(spec_value, status):
    if status == 412:
        return CloudError('REJECTED', '无法分配（HTTP 412）：活动会话过多，或达到临时用量/容量限制；请释放已有实例或稍后重试')
    if status == 400:
        if spec_value['accelerator'] != 'NONE':
            return CloudError('REJECTED', f"Colab 后端拒绝了加速器 {spec_value['accelerator']}（HTTP 400）：账号可能没有该硬件的订阅资格或配额；请重新同步规格或改用其他硬件")
        return CloudError('REJECTED', 'Colab 后端拒绝了实例申请（HTTP 400）；请重新同步规格后重试')
    if status in (401, 403):
        return CloudError('REJECTED', f'Colab 授权失效或无权访问（HTTP {status}）；请撤销当前账号后重新授权')
    if status == 429:
        return CloudError('REJECTED', '请求过于频繁（HTTP 429），请稍后重试')
    if status in (502, 503, 504):
        return CloudError('UNVERIFIED', 'Colab 分配请求暂未确认（HTTP 5xx）：首次或新开通账号可能需先在浏览器打开 https://colab.research.google.com/ 接受 Colab 条款；也可能是容量临时不足。请刷新核实后对账，不会盲目重复申请')
    return CloudError('REJECTED', f'Colab 返回 HTTP {status}，请刷新状态后重试')


def refresh(task, client):
    account, db = client.account, task.db
    usage = client.usage()
    catalog = specs_from_usage(usage)
    actual = client.assignments()
    check(len(catalog) <= 256 and len(actual) <= 128, '资源清单过大', 'PROTOCOL')
    task.check_open()
    stored = dict(cuBalance=usage['cuBalance'], cuRate=usage['cuRate'],
                  assignmentsCount=usage['assignmentsCount'])
    with db.transaction():
        db.set('subscription:' + account['id'], stored)
        db.set('specs:' + account['id'], catalog)
        db.set('refreshedAt:' + account['id'], now())
        previous = resources(db, account)
        rows = {}
        for item in actual:
            rid = item['runtimeId']
            item_spec = item['spec']
            old = previous.get(rid)
            if old and old.get('createJob'):
                expected = dict(runtimeId=rid, spec=item_spec, version='')
                if (runtime_fields(old) != expected or old.get('releasedAt') or old.get('lost')
                        or old.get('identity') != digest([rid, item_spec])):
                    old.update(lost=True, status='identityChanged', releaseStatus='manualRequired')
                else:
                    old['verifiedAt'] = now()
                    if old.get('autoRenew') and old.get('status') in ('missing', 'expired'):
                        old['status'] = 'ready'
                        old['keepAliveError'] = ''
                rows[rid] = old
            else:
                rows[rid] = dict(runtimeId=rid, spec=item_spec, version='',
                                 status='available', releaseStatus='borrowed', verifiedAt=now())
        for rid, old in previous.items():
            if rid in rows:
                continue
            if old.get('createJob') and not old.get('releasedAt'):
                if old.get('receipt'):
                    if old.get('autoRenew') and not old.get('lost'):
                        old['status'] = 'missing'
                        old['keepAliveError'] = old.get('keepAliveError') or 'Colab 分配清单未找到实例，等待自动续租'
                    else:
                        old.update(lost=True, status='missing', releaseStatus='unverified')
                rows[rid] = old
        db.set('runtimes:' + account['id'], rows)
    return 'succeeded', '已刷新 Colab 用量、规格资格及实例清单'


def _allocate(task, client):
    job = task.job
    spec_value = spec(job['spec'])
    nbh = job['nbh']
    raw_retries = os.environ.get('COLAB_CLI_ASSIGN_RETRIES')
    try:
        max_retries = None if raw_retries in (None, '') else max(0, min(10, int(raw_retries)))
    except ValueError:
        max_retries = None
    try:
        backoff = float(os.environ.get('COLAB_CLI_RETRY_BACKOFF', '10') or '10')
    except ValueError:
        backoff = 10.0
    backoff = max(0.0, min(120.0, backoff))
    attempts = 0

    def retry_wait(reason):
        nonlocal attempts
        if max_retries is not None and attempts >= max_retries:
            if task.job.get('submitted'):
                raise CloudError('UNVERIFIED', reason + '；结果待核实，请刷新核实后对账')
            raise CloudError('REJECTED', reason + '；请稍后重试')
        delay = min(60.0, backoff * (2 ** min(attempts, 3)))
        started = task.db.job(task.job['jobId']).get('createdAt', 0)
        waited = max(0, int((now() - started) / 1000))
        wait_note = f'{int(round(delay))} 秒后自动继续等待' if delay >= 1 else '立即自动继续等待'
        task.patch(message=f'{reason}（已等待 {waited} 秒）；{wait_note}，无需手动对账')
        task.wait(delay)
        task.check_open()
        attempts += 1
        if task.cancelled() or task.expired():
            current = task.db.job(task.job['jobId'])
            if current.get('submitted'):
                raise CloudError('UNVERIFIED', '已取消或超过申请等待时限；原实例申请结果待核实，请刷新或对账')
            raise CloudError('CANCELLED', '已取消或超时，未派发')

    while True:
        task.check_open()
        job = task.db.job(task.job['jobId'])
        if (task.cancelled() or task.expired()) and not job.get('submitted'):
            raise CloudError('CANCELLED', '已取消或超时，未派发')
        try:
            state, payload = client.begin_assign(nbh, spec_value)
        except HttpError as exc:
            if exc.status in (502, 503, 504):
                if job.get('submitted'):
                    retry_wait(f'Colab 仍在分配中：分配接口暂不可用（HTTP {exc.status}）')
                else:
                    retry_wait(f'连接 Colab 分配接口暂不可用（HTTP {exc.status}）')
                continue
            if job.get('submitted') and exc.status in (401, 403):
                raise CloudError('UNVERIFIED', str(_assign_rejection(spec_value, exc.status))) from None
            raise _assign_rejection(spec_value, exc.status) from None
        except CloudError as exc:
            if exc.code != 'NETWORK':
                raise
            if job.get('submitted'):
                retry_wait('Colab 仍在分配中：核实分配状态的连接失败或超时')
            else:
                retry_wait('连接 Colab 分配接口失败或超时')
            continue
        if state == 'allocated':
            return payload
        xsrf = payload
        if task.cancelled() or task.expired():
            if job.get('submitted'):
                raise CloudError('UNVERIFIED', '已派发的实例申请结果待核实，请刷新或对账')
            raise CloudError('CANCELLED', '已取消或超时，未派发')
        if not job.get('submitted'):
            task.dispatch(message='已向 Colab 提交实例申请，等待分配')
        try:
            return client.post_assign(nbh, spec_value, xsrf)
        except HttpError as exc:
            if exc.status not in (502, 503, 504):
                raise _assign_rejection(spec_value, exc.status) from None
            retry_wait(f'Colab 仍在分配中：分配接口暂不可用（HTTP {exc.status}）')
        except CloudError as exc:
            if exc.code != 'NETWORK':
                raise
            retry_wait('Colab 仍在分配中：等待分配回执超时或连接中断')


def create(task, client):
    job, db = task.job, task.db
    assignment = _allocate(task, client)
    rid = assignment['runtimeId']
    spec_value = assignment['spec']
    identity = digest([rid, spec_value])
    row = resources(db, client.account).get(job.get('runtimeId'))
    if not row or row.get('createJob') != job['jobId']:
        row = find_created_row(db, client.account, job['jobId'])
    check(row and row.get('createJob') == job['jobId'], '找不到原实例申请记录', 'IDENTITY')
    old_key = row['runtimeId']
    if row.get('autoRenew') and not row.get('keepId'):
        row['keepId'] = uuid4().hex
    minutes = max(1, int(row.get('leaseMinutes') or job.get('maxMinutes') or 30))
    with db.transaction():
        rows = resources(db, client.account)
        if old_key != rid:
            rows.pop(old_key, None)
        row.update(runtimeId=rid, endpoint=rid, spec=spec_value, version='', status='ready',
                   receipt=rid, identity=identity, verifiedAt=now())
        if row.get('autoRenew'):
            row['deadline'] = now() + minutes * 60000
        rows[rid] = row
        db.set('runtimes:' + client.account['id'], rows)
        db.patch(job['jobId'], runtimeId=rid, message='实例已分配，可连接独立内核会话')
    task.job = db.job(job['jobId'])
    if task.cancelled() or task.expired():
        return 'cancelled', '取消或超时后申请已成功，实例已登记，请查看释放状态'
    message = '已取得 Colab 分配回执，可连接独立内核会话'
    if row.get('autoRenew'):
        try:
            conn = assignment.get('connection') or client.connection_for(rid, identity)
            api = Jupyter(conn)
            def reconnect():
                return client.connection_for(rid, identity)
            def remember_kernel(kid):
                with db.transaction():
                    current = resources(db, client.account).get(rid)
                    if current is not None and not current.get('releasedAt'):
                        known = list(current.get('keepAliveKernels') or [])
                        previous = current.get('keepAliveKernel')
                        if previous and previous not in known:
                            known.append(previous)
                        if kid not in known:
                            known.append(kid)
                        current.update(keepAliveKernel=kid, keepAliveKernels=known)
                        save_runtime(db, client.account, current)
            kid = api.keepalive('', on_created=remember_kernel)
            session = hidden_session(conn, kid, row['keepId'])
            if persistence.load_baseline(db, client.account['id'], row['keepId']) is None:
                lines = persistence.capture_baseline(task.stopped, api, session, reconnect)
                persistence.save_baseline(db, client.account['id'], row['keepId'], lines)
            with db.transaction():
                current = resources(db, client.account).get(rid)
                if current is not None and not current.get('releasedAt'):
                    current.update(keepAliveKernel=kid, keepAliveAt=now(), keepAliveTryAt=now(),
                                   keepAliveError='')
                    save_runtime(db, client.account, current)
            message += '；已启用自动续期与工作区快照'
            if row.get('keepAlive'):
                message += '、保活心跳'
        except CloudError as exc:
            if task.stopped.is_set():
                raise
            with db.transaction():
                current = resources(db, client.account).get(rid)
                if current is not None and not current.get('releasedAt'):
                    current['keepAliveError'] = ('保活/快照初始化待重试：' + str(exc))[:200]
                    save_runtime(db, client.account, current)
            message += '；保活/快照初始化待重试'
    return 'succeeded', message


def _forget_snapshot(db, account, row):
    keep_id = row.get('keepId') or ''
    if not keep_id:
        return
    try:
        persistence.delete_keep(db, account['id'], keep_id)
    except CloudError:
        pass


def _size_text(size):
    value = int(size or 0)
    if value >= 1024 * 1024 * 1024:
        return f'{value / 1073741824:.2f} GB'
    if value >= 1024 * 1024:
        return f'{value / 1048576:.1f} MB'
    if value >= 1024:
        return f'{max(1, value // 1024)} KB'
    return f'{value} B'


def renew_row(job, old_row, start):
    minutes = max(1, int(job.get('maxMinutes') or old_row.get('leaseMinutes') or 60))
    return dict(runtimeId=job['runtimeId'], spec=job['spec'], version='', status='creating',
                createdAt=start, deadline=start + minutes * 60000, releasePolicy='manual',
                releaseStatus='manual', createJob=job['jobId'], autoRenew=True,
                keepAlive=bool(old_row.get('keepAlive')), leaseMinutes=minutes,
                keepId=job.get('keepId') or old_row.get('keepId') or '',
                renewFrom=old_row['runtimeId'], restoreState='pending',
                renewCount=int(old_row.get('renewCount') or 0) + 1, recoveredAt=0)


def renew(task, client):
    job, db = task.job, task.db
    account, owner = client.account, client.account['id']
    old_rid = job.get('renewFrom')
    old = resources(db, account).get(old_rid)
    check(old and old.get('autoRenew') and (old.get('keepId') or '') == (job.get('keepId') or ''),
          '原自动续期记录不匹配，未重复申请', 'IDENTITY')
    row = find_created_row(db, account, job['jobId'])
    check(row and row.get('createJob') == job['jobId'], '找不到自动续租记录', 'IDENTITY')
    keep_id = row.get('keepId') or old.get('keepId') or ''
    has_snapshot = False
    if keep_id:
        try:
            has_snapshot = persistence.load_meta(db, owner, keep_id) is not None
        except CloudError:
            has_snapshot = True
    task.patch(message='正在按原规格重新申请实例')
    assignment = _allocate(task, client)
    rid, spec_value = assignment['runtimeId'], assignment['spec']
    check(spec_value == job['spec'], '续租返回的规格与申请不符，请人工核实', 'IDENTITY')
    identity = digest([rid, spec_value])
    old_key = row['runtimeId']
    minutes = max(1, int(row.get('leaseMinutes') or job.get('maxMinutes') or 60))
    with db.transaction():
        rows = resources(db, account)
        if old_key != rid:
            rows.pop(old_key, None)
        row.update(runtimeId=rid, endpoint=rid, spec=spec_value, version='', status='ready',
                   receipt=rid, identity=identity, verifiedAt=now(), keepAliveKernel='',
                   deadline=now() + minutes * 60000,
                   restoreState='restoring' if has_snapshot else 'none', restoreMessage='',
                   recoveredAt=now(), releaseStatus='manual')
        rows[rid] = row
        current_old = rows.get(old_rid)
        if current_old is not None:
            current_old.update(status='replaced', releaseStatus='released', releasedAt=now(),
                               lost=True, replacedBy=rid)
            rows[old_rid] = current_old
        db.set('runtimes:' + owner, rows)
        all_sessions = db.get('sessions', {})
        remaining = {sid: s for sid, s in all_sessions.items() if s.get('runtimeId') != old_rid}
        if len(remaining) != len(all_sessions):
            db.set('sessions', remaining)
        db.patch(job['jobId'], runtimeId=rid, message='已自动续租新实例，正在恢复环境')
    task.job = db.job(job['jobId'])
    if task.cancelled() or task.expired():
        return 'cancelled', '续租任务已取消或超时，但新实例已登记，请查看释放状态'
    message = '已自动续租新实例'
    try:
        conn = assignment.get('connection') or client.connection_for(rid, identity)
        api = Jupyter(conn)
        def reconnect():
            return client.connection_for(rid, identity)
        def remember_kernel(kid):
            with db.transaction():
                current = resources(db, account).get(rid)
                if current is not None and not current.get('releasedAt'):
                    known = list(current.get('keepAliveKernels') or [])
                    previous = current.get('keepAliveKernel')
                    if previous and previous not in known:
                        known.append(previous)
                    if kid not in known:
                        known.append(kid)
                    current.update(keepAliveKernel=kid, keepAliveKernels=known)
                    save_runtime(db, account, current)
        kid = api.keepalive('', on_created=remember_kernel)
        session = hidden_session(conn, kid, keep_id)
        with db.transaction():
            current = resources(db, account).get(rid)
            if current is not None and not current.get('releasedAt'):
                current.update(keepAliveKernel=kid, keepAliveAt=now(), keepAliveTryAt=now(), keepAliveError='')
                save_runtime(db, account, current)
        if keep_id and has_snapshot:
            try:
                def progress(text):
                    with db.transaction():
                        current_job = db.job(job['jobId'])
                        if current_job['status'] == 'running':
                            db.patch(job['jobId'], message=text)
                restored = persistence.restore_snapshot(task.stopped, db, owner, keep_id, rid, api, session,
                                                        reconnect, on_progress=progress)
                if restored and restored.get('ok'):
                    detail = f"已恢复快照（{_size_text(restored['bytes'])}，{restored['packages']} 个 pip 包）"
                    if restored.get('warning'):
                        detail += '；' + restored['warning']
                    with db.transaction():
                        current = resources(db, account).get(rid)
                        if current is not None and not current.get('releasedAt'):
                            current.update(restoreState='restored', restoreMessage=detail[:300])
                            save_runtime(db, account, current)
                    message += '，' + detail
                else:
                    detail = (restored or {}).get('warning') or '未找到可用快照'
                    with db.transaction():
                        current = resources(db, account).get(rid)
                        if current is not None and not current.get('releasedAt'):
                            current.update(restoreState='failed', restoreMessage=str(detail)[:300])
                            save_runtime(db, account, current)
                    message += '；快照恢复未完成：' + str(detail)[:120]
            except CloudError as exc:
                if task.stopped.is_set():
                    raise
                with db.transaction():
                    current = resources(db, account).get(rid)
                    if current is not None and not current.get('releasedAt'):
                        current.update(restoreState='failed', restoreMessage=str(exc)[:300])
                        save_runtime(db, account, current)
                message += '；快照恢复未完成：' + str(exc)[:120]
        if keep_id and persistence.load_baseline(db, owner, keep_id) is None:
            lines = persistence.capture_baseline(task.stopped, api, session, reconnect)
            persistence.save_baseline(db, owner, keep_id, lines)
    except CloudError as exc:
        if task.stopped.is_set():
            raise
        with db.transaction():
            current = resources(db, account).get(rid)
            if current is not None and not current.get('releasedAt'):
                current['keepAliveError'] = ('续租后保活/快照恢复待重试：' + str(exc))[:200]
                if current.get('restoreState') == 'restoring':
                    current['restoreState'] = 'failed'
                    current['restoreMessage'] = str(exc)[:300]
                save_runtime(db, account, current)
        message += '；保活/快照恢复待重试'
    with db.transaction():
        db.patch(job['jobId'], runtimeId=rid, message=message)
    return 'succeeded', message


def release(task, client):
    job, db = task.job, task.db
    rid = job['runtimeId']
    row = resources(db, client.account).get(rid)
    check(row and row.get('createJob') and row.get('identity') == job['identity'],
          '缺少原创建证据', 'IDENTITY')
    if not job.get('submitted'):
        check(owned(row), '实例身份已变化，不释放', 'IDENTITY')
        try:
            conn = client.connection_for(rid, row['identity'])
        except CloudError as exc:
            if exc.code == 'NOT_FOUND':
                with db.transaction():
                    row.update(status='released', releaseStatus='released', releasedAt=now(), lost=True)
                    save_runtime(db, client.account, row)
                _forget_snapshot(db, client.account, row)
                return 'succeeded', '实例已不在 Colab 分配清单中，已按释放核实'
            raise
        check(conn.spec == row['spec'], '目标实例规格与已确认版本不符', 'IDENTITY')
        api = Jupyter(conn)
        active = [s for s in sessions(db, client.account).values() if s['runtimeId'] == rid]
        if job.get('automatic') and len(active) == 1 and active[0]['sessionId'] == job.get('sessionId'):
            task.check_open()
            api.disconnect(active[0])
            with db.transaction():
                update(db, 'sessions', active[0]['sessionId'], None)
        else:
            check(not active, '还有未断开的会话，不释放', 'BUSY')
        api.cleanup_keepalive(row.get('keepAliveKernels') or row.get('keepAliveKernel') or '')
        api.vacant()
        task.dispatch(message='仅释放已核实空闲的自建实例，等待回查')
        try:
            client.unassign(rid)
        except HttpError as exc:
            if exc.status != 404:
                raise
        except CloudError as exc:
            if exc.code != 'NETWORK':
                raise
    for delay in (0, 2, 4, 8):
        task.wait(delay)
        if client.released(rid):
            with db.transaction():
                row.update(status='released', releaseStatus='released', releasedAt=now(), lost=True)
                save_runtime(db, client.account, row)
            _forget_snapshot(db, client.account, row)
            return 'succeeded', '已通过 Colab 分配清单回查确认释放'
    raise CloudError('UNVERIFIED', '释放结果未核实，请刷新或对账；不会重复删除')


def notebook(task, oauth, account, params):
    job, db = task.job, task.db
    rid, action = job['runtimeId'], job['action']
    row = resources(db, account).get(rid)

    def connect():
        task.check_open()
        if rid == 'local':
            conn = Local()
            check(conn.identity == task.job['identity'], '本机连接目标已变更', 'IDENTITY')
        else:
            check(row and not row.get('lost'), '原实例已回收或身份变化，请重新核实', 'IDENTITY')
            conn = Colab(oauth, account).connection_for(rid, task.job.get('identity'))
            check(conn.spec == row['spec'], '目标实例与已确认规格不符', 'IDENTITY')
        return conn

    if action == 'jupyterConnect':
        api = Jupyter(connect())
        if not job.get('submitted'):
            api.python()
            task.dispatch(identity=api.connection.identity)
        session = api.new_session(job['jobId'], resume=job.get('submitted', False),
                                  saved_kernel=job.get('kernelId') or '',
                                  ignore_kernels=(row.get('keepAliveKernel') or '',) if row else ())
        session.update(runtimeId=rid, owner=job['owner'], status='starting')
        sid = session['sessionId']
        with db.transaction():
            prior = db.get('sessions', {}).get(sid)
            if prior:
                same = all(prior.get(k) == session.get(k)
                           for k in ('sessionId', 'kernelId', 'runtimeId', 'owner', 'identity', 'path'))
                check(same, '会话身份冲突，请人工核实', 'IDENTITY')
            update(db, 'sessions', sid, session)
            db.patch(job['jobId'], sessionId=sid, kernelId=session['kernelId'])
        api.ready(session, task)
        if task.cancelled() or task.expired():
            api.disconnect(session)
            with db.transaction():
                update(db, 'sessions', sid, None)
            return 'cancelled', '申请已取消，本次会话已断开'
    else:
        sid = job['sessionId']
        session = sessions(db, account).get(sid)
        if session is None and action == 'jupyterDisconnect' and job.get('submitted'):
            return 'succeeded', '原会话已断开，核对通过'
        check(session, '会话不存在或不属于该账号', 'NOT_FOUND')
        check(session['identity'] == job['identity'], '会话目标已变化', 'IDENTITY')
        if action == 'jupyterExecute':
            return execute(task, session, connect, params.get('code'))
        api = Jupyter(connect())
        if action == 'jupyterDisconnect':
            if not job.get('submitted'):
                task.dispatch()
            api.disconnect(session, verify_only=job.get('submitted', False))
            with db.transaction():
                update(db, 'sessions', sid, None)
            return 'succeeded', '已核实本次会话及内核关闭；借用实例不会释放'
        api.ready(session, task, reconnect=True)
    with db.transaction():
        session.update(status='connected', verifiedAt=now())
        update(db, 'sessions', sid, session)
    return 'succeeded', '已核实独立 python3 会话和内核，未执行代码'
