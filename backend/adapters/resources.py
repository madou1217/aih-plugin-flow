"""Account-bound runtime receipts, tunnel assignment tracking and verified release."""

import os

from .colab import Colab, spec, specs_from_usage
from .journal import now
from .jupyter import Jupyter, Local, execute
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
                rows[rid] = old
            else:
                rows[rid] = dict(runtimeId=rid, spec=item_spec, version='',
                                 status='available', releaseStatus='borrowed', verifiedAt=now())
        for rid, old in previous.items():
            if rid in rows:
                continue
            if old.get('createJob') and not old.get('releasedAt'):
                if old.get('receipt'):
                    old.update(lost=True, status='missing', releaseStatus='unverified')
                rows[rid] = old
        db.set('runtimes:' + account['id'], rows)
    return 'succeeded', '已刷新 Colab 用量、规格资格及实例清单'


def _allocate(task, client):
    job = task.job
    spec_value = spec(job['spec'])
    nbh = job['nbh']
    try:
        retries = int(os.environ.get('COLAB_CLI_ASSIGN_RETRIES', '3') or '3')
    except ValueError:
        retries = 3
    try:
        backoff = float(os.environ.get('COLAB_CLI_RETRY_BACKOFF', '10') or '10')
    except ValueError:
        backoff = 10.0
    retries = max(0, min(10, retries))
    backoff = max(0.0, min(120.0, backoff))
    attempts = 0
    while True:
        task.check_open()
        job = task.db.job(task.job['jobId'])
        if (task.cancelled() or task.expired()) and not job.get('submitted'):
            raise CloudError('CANCELLED', '已取消或超时，未派发')
        try:
            state, payload = client.begin_assign(nbh, spec_value)
        except HttpError as exc:
            if exc.status in (502, 503, 504) or (job.get('submitted') and exc.status in (401, 403)):
                error = _assign_rejection(spec_value, exc.status)
                if job.get('submitted'):
                    raise CloudError('UNVERIFIED', str(error)) from None
                raise error from None
            raise _assign_rejection(spec_value, exc.status) from None
        except CloudError as exc:
            if exc.code == 'NETWORK':
                message = '连接 Colab 分配接口失败或超时；请稍后重试或刷新核实'
                if job.get('submitted'):
                    raise CloudError('UNVERIFIED', message) from None
                raise CloudError('REJECTED', message) from None
            raise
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
            transient = _assign_rejection(spec_value, exc.status)
        except CloudError as exc:
            if exc.code != 'NETWORK':
                raise
            transient = CloudError('UNVERIFIED', '连接 Colab 分配接口失败或超时；结果待核实，请刷新核实后对账，不会盲目重复申请')
        attempts += 1
        if attempts > retries:
            raise transient
        task.wait(backoff * (2 ** (attempts - 1)))
        if task.cancelled() or task.expired():
            raise CloudError('UNVERIFIED', '取消或超时后原实例申请结果待核实，请刷新核实后对账')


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
    with db.transaction():
        rows = resources(db, client.account)
        if old_key != rid:
            rows.pop(old_key, None)
        row.update(runtimeId=rid, endpoint=rid, spec=spec_value, version='', status='ready',
                   receipt=rid, identity=identity, verifiedAt=now())
        rows[rid] = row
        db.set('runtimes:' + client.account['id'], rows)
        db.patch(job['jobId'], runtimeId=rid, message='实例已分配，可连接独立内核会话')
    task.job = db.job(job['jobId'])
    if task.cancelled() or task.expired():
        return 'cancelled', '取消或超时后申请已成功，实例已登记，请查看释放状态'
    return 'succeeded', '已取得 Colab 分配回执，可连接独立内核会话'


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
                                  saved_kernel=job.get('kernelId') or '')
        session.update(runtimeId=rid, owner=job['owner'], status='starting')
        sid = session['sessionId']
        with db.transaction():
            prior = db.get('sessions', {}).get(sid)
            check(not prior or prior == session, '会话身份冲突，请人工核实', 'IDENTITY')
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
