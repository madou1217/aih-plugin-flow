"""Account-bound runtime receipts, operation tracking and verified release."""

from .colab import Colab, allocation, operation_name
from .journal import now
from .jupyter import Jupyter, Local, execute
from .transport import CloudError, check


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
    return bool(row.get('receipt') and row.get('identity') and not row.get('lost'))


def refresh(task, client):
    account, db = client.account, task.db
    sub, specs = client.subscription(), client.offers()
    actual = client.runtimes() if account['scope'] == 'full' else None
    check(len(specs) <= 256 and (actual is None or len(actual) <= 128), '资源清单过大', 'PROTOCOL')
    task.check_open()
    with db.transaction():
        db.set('subscription:' + account['id'], sub)
        db.set('specs:' + account['id'], specs)
        db.set('refreshedAt:' + account['id'], now())
        if actual is not None:
            previous = resources(db, account)
            rows = {}
            for item in actual:
                rid = item['runtimeId']
                old = previous.get(rid)
                if old and old.get('createJob'):
                    if runtime_fields(old) != item or old.get('releasedAt'):
                        old.update(lost=True, status='identityChanged', releaseStatus='manualRequired')
                    rows[rid] = old
                else:
                    rows[rid] = dict(item, status='available', releaseStatus='borrowed')
            for rid, old in previous.items():
                if rid not in rows and old.get('createJob') and not old.get('releasedAt'):
                    if old.get('receipt'):
                        old.update(lost=True, status='missing', releaseStatus='unverified')
                    rows[rid] = old
            db.set('runtimes:' + account['id'], rows)
    return 'succeeded', '已刷新 Colab 订阅、规格资格及实例清单'


def _operation(task, client):
    job = task.job
    name, op = job.get('operation'), None
    if not name:
        if job.get('submitted'):
            # Never POST a forgotten request on recovery: the idempotency window is not guaranteed.
            name = client.find_request(job['requestId'])
        else:
            client.eligible(job)
            task.dispatch(message='申请已派发，等待操作回执')
            try:
                op = client.create(job)
            except CloudError as exc:
                if exc.code != 'NETWORK':
                    raise
                task.wait(2)
                check(not task.cancelled() and not task.expired() and now() - job['createdAt'] < 30000,
                      '申请回执待核实；已阻止重复派发', 'UNVERIFIED')
                op = client.create(job)  # exact same UUIDv4 and runtimeId, once
            name = operation_name(op.get('name'))
        task.patch(operation=name, message='已取得操作标识，正在跟踪申请；取消后仍核实迟到回执')
    failures = 0
    interval = 1
    while not op or op.get('done') is not True:
        task.check_open()
        if op:
            task.wait(interval)
            interval = min(30, interval * 2)
        try:
            op = client.operation(name)
            check(op.get('name') == name, '操作标识不一致', 'IDENTITY')
            failures = 0
        except CloudError as exc:
            if exc.code not in ('NETWORK', 'HTTP_429', 'HTTP_500', 'HTTP_503', 'HTTP_504') or failures >= 5:
                raise
            task.wait(2 ** failures)
            failures += 1
    return op


def create(task, client):
    job, db = task.job, task.db
    rid = job['runtimeId']
    op = _operation(task, client)
    if 'error' in op:
        code = op['error'].get('code')
        if code == 6:
            raise CloudError('UNVERIFIED', '实例名已存在，未取得本次创建成功回执，不能接管')
        if code == 9:
            return 'failed', 'Colab 拒绝创建（FAILED_PRECONDITION）：可能账号无该规格的订阅资格或配额、并发会话已达上限，或当前容量不足；请核对订阅后重试'
        if code == 7:
            return 'failed', '账号无权创建该实例（PERMISSION_DENIED）；请确认该 Google 账号的 Colab 订阅与授权'
        if code == 3:
            return 'failed', 'Colab 判定规格参数无效（INVALID_ARGUMENT）；请刷新规格资格后重新选择'
        return 'failed', '申请未成功，请检查 Colab 订阅资格、配额和可用库存'
    actual = allocation(op['response'])
    check(actual['runtimeId'] == rid and actual['spec'] == job['spec'],
          '实际实例或规格与申请不符，请人工核实', 'IDENTITY')
    row = resources(db, client.account)[rid]
    check(not row.get('lost') and row['createJob'] == job['jobId'], '原实例身份待核实', 'IDENTITY')
    row.update(actual, receipt=task.job['operation'], status='allocated')
    with db.transaction():
        save_runtime(db, client.account, row)
    conn = client.connect(rid, row.get('identity'))
    check(conn.runtime == actual, '实例版本或规格已变化', 'IDENTITY')
    receipt_url = op['response'].get('connectionInfo', {}).get('url', '').rstrip('/')
    check((not receipt_url or receipt_url == conn.url) and (receipt_url or row.get('identity')
          or not job.get('submitted')), '无法核实原回执与当前连接的关系', 'IDENTITY')
    row.update(identity=conn.identity, verifiedAt=now())
    with db.transaction():
        save_runtime(db, client.account, row)
    if not (task.cancelled() or task.expired()):
        Jupyter(conn).python()
    with db.transaction():
        row.update(status='allocated' if task.cancelled() or task.expired() else 'ready')
        save_runtime(db, client.account, row)
    if task.cancelled() or task.expired():
        return 'cancelled', '取消或超时后申请仍成功，实例已登记，请查看释放状态'
    return 'succeeded', '创建回执、实际规格及 python3 内核规格已核实，请连接独立会话'


def release(task, client):
    job, db = task.job, task.db
    rid = job['runtimeId']
    row = resources(db, client.account)[rid]
    check(row.get('receipt') and row.get('identity') == job['identity'], '缺少原创建证据', 'IDENTITY')
    if not job.get('submitted'):
        check(owned(row), '实例身份已变化，不释放', 'IDENTITY')
        api = Jupyter(client.connect(rid, row['identity']))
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
            client.delete(rid)
        except CloudError as exc:
            if exc.code not in ('HTTP_404', 'NETWORK'):
                raise
    for delay in (0, 2, 4, 8):
        task.wait(delay)
        if client.released(rid):
            with db.transaction():
                row.update(status='released', releaseStatus='released', releasedAt=now(), lost=True)
                save_runtime(db, client.account, row)
            return 'succeeded', '已通过实例查询及列表回查确认释放'
    raise CloudError('UNVERIFIED', '释放未核实，请对账；不会重复删除')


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
            conn = Colab(oauth, account).connect(rid, task.job.get('identity'))
            check(conn.runtime == runtime_fields(row), '目标实例与已确认版本不符', 'IDENTITY')
        return conn

    if action == 'jupyterConnect':
        api = Jupyter(connect())
        if not job.get('submitted'):
            api.python()
            task.dispatch(identity=api.connection.identity)
        session = api.new_session(job['jobId'], resume=job.get('submitted', False))
        session.update(runtimeId=rid, owner=job['owner'], status='starting')
        sid = session['sessionId']
        with db.transaction():
            prior = db.get('sessions', {}).get(sid)
            check(not prior or prior == session, '会话身份冲突，请人工核查', 'IDENTITY')
            update(db, 'sessions', sid, session)
            db.patch(job['jobId'], sessionId=sid)
        api.ready(session, task)
        if task.cancelled() or task.expired():
            api.disconnect(session)
            with db.transaction():
                update(db, 'sessions', sid, None)
            return 'cancelled', '申请已取消，本次会话已断开'
    else:
        sid = job['sessionId']
        session = sessions(db, account)[sid]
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
