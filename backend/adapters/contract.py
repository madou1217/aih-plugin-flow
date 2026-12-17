"""Pure, local planning and whitelisted projections for the host confirmation boundary."""

import json
import socket
from uuid import uuid4

from .colab import spec
from .journal import now
from .output import reviewable
from .resources import owned, resources, sessions
from .transport import check, digest, identifier, installed

ACTIONS = {
    'cloudStatus': ('环境状态', ()),
    'colabSetup': ('配置 Google 桌面客户端', ()),
    'colabAuthorize': ('授权 Colab', ('scope',)),
    'colabSelectAccount': ('切换当前 Colab 账号', ('accountId',)),
    'colabRevoke': ('撤销当前账号 Colab 授权', ()),
    'colabRefresh': ('刷新 Colab 资源', ()),
    'colabCreate': ('创建 Colab 实例', ('spec', 'maxMinutes', 'releasePolicy')),
    'colabRelease': ('释放自建实例', ('runtimeId',)),
    'jupyterConnect': ('新建独立内核会话', ('runtimeId',)),
    'jupyterReconnect': ('重连原内核会话', ('sessionId',)),
    'jupyterDisconnect': ('断开本次内核会话', ('sessionId',)),
    'jupyterExecute': ('执行 Python 代码', ('sessionId', 'code')),
    'cloudCancel': ('请求取消作业', ('jobId',)),
    'cloudReconcile': ('核实原作业', ('jobId',)),
}
AUTH = ('colabAuthorize', 'colabRevoke')
CONTROL = ('cloudCancel', 'cloudReconcile')
RECONCILABLE = ('colabCreate', 'colabRelease', 'jupyterConnect', 'jupyterExecute', 'jupyterDisconnect')
DEVICE = socket.gethostname()[:128]


def account_rows(db):
    rows = db.get('accounts')
    if isinstance(rows, dict):
        return {k: v for k, v in rows.items() if isinstance(v, dict) and v.get('id') == k}
    legacy = db.get('account')
    if isinstance(legacy, dict) and isinstance(legacy.get('id'), str) and legacy['id']:
        return {legacy['id']: legacy}
    return {}


def active_account(db):
    rows = account_rows(db)
    active = db.get('activeAccount')
    if isinstance(active, str) and active in rows:
        return rows[active]
    return next(iter(rows.values()), None)


def account_data(db, account, key, default=None):
    return db.get(key + ':' + account['id'], default) if account else default


def migrate_accounts(db):
    """Move the legacy single account and global refresh data to per-account keys."""
    with db.transaction():
        rows = db.get('accounts')
        if not isinstance(rows, dict):
            legacy = db.get('account')
            rows = {}
            if isinstance(legacy, dict) and isinstance(legacy.get('id'), str) and legacy['id']:
                rows[legacy['id']] = legacy
                for key, empty in (('subscription', None), ('specs', []), ('refreshedAt', None)):
                    value = db.get(key)
                    if value is not None:
                        db.set(key + ':' + legacy['id'], value)
                    db.set(key, empty)
            db.set('accounts', rows)
            db.set('account', None)
        active = db.get('activeAccount')
        if (not isinstance(active, str) or active not in rows) and rows:
            active = next(iter(rows))
            db.set('activeAccount', active)
        elif not rows and active is None:
            db.set('activeAccount', '')
        return rows


def project(row, keys):
    return {k: row[k] for k in keys.split() if k in row}


def capabilities(cloud):
    libs = {'requests': 'requests', 'google-auth': 'google.auth', 'keyring': 'keyring', 'websockets': 'websockets'}
    missing = [pkg for pkg, name in libs.items() if not installed(name)]
    rest = 'requests' not in missing
    oauth = cloud.oauth
    desktop = cloud.desktop.status()
    auth = (rest and 'google-auth' not in missing and 'keyring' not in missing
            and oauth.desktop and desktop['configured'])
    local = cloud.local
    local_ok = bool(local.url) and (local.anonymous or 'keyring' not in missing)
    return dict(oauth=auth, jupyter=rest and 'websockets' not in missing and (local_ok or auth),
                local=rest and 'websockets' not in missing and local_ok, missing=missing)


def snapshot(cloud):
    db = cloud.db
    accounts = account_rows(db)
    account = active_account(db)
    rows = resources(db, account) if account and account['scope'] == 'full' else {}
    runtime_keys = ('runtimeId spec version status createdAt deadline releasePolicy releaseStatus releasedAt '
                    'verifiedAt releaseJob createJob')
    session_keys = 'sessionId runtimeId kernelId status verifiedAt'
    job_keys = 'jobId action status message createdAt updatedAt runtimeId sessionId artifacts automatic deadline'
    result = dict(device=DEVICE, capabilities=capabilities(cloud), serverTime=now(),
                  refreshedAt=account_data(db, account, 'refreshedAt'),
                  account=project(account, 'id scope') if account else None,
                  accounts=[project(row, 'id scope') for row in accounts.values()],
                  subscription=account_data(db, account, 'subscription'),
                  specs=account_data(db, account, 'specs', []),
                  runtimes=[dict(project(r, runtime_keys), owned=owned(r)) for r in rows.values()],
                  sessions=[project(s, session_keys) for s in sessions(db, account).values()],
                  desktop=cloud.desktop.status(), jobs=[])
    budget = 240 * 1024 - len(json.dumps(result).encode())
    seen = set()
    for job in db.jobs(active=True) + db.unresolved() + db.jobs():
        key = job['jobId']
        if key in seen or job.get('owner') and (not account or account['id'] != job['owner']):
            continue
        seen.add(key)
        item = project(job, job_keys)
        if key in cloud.outputs:
            item['output'] = cloud.outputs[key]
        budget -= len(json.dumps(item).encode()) + 2
        if budget < 0 or len(result['jobs']) == 100:
            break
        result['jobs'].append(item)
    return result


def validate(action, params):
    check(isinstance(action, str) and action in ACTIONS and isinstance(params, dict)
          and set(params) == set(ACTIONS[action][1]), '动作或参数不符；不接受凭据、地址、额外字段或 CU 硬上限')
    for name in ('jobId', 'runtimeId', 'sessionId', 'accountId'):
        if name in params:
            identifier(params[name])
    if action == 'colabAuthorize':
        check(params['scope'] in ('readonly', 'full'), '授权范围无效')
    if action == 'colabRelease':
        check(params['runtimeId'] != 'local', '不能释放自管实例')
    if action == 'colabCreate':
        spec(params['spec'])
        check(type(params['maxMinutes']) is int and 1 <= params['maxMinutes'] <= 1440
              and params['releasePolicy'] in ('manual', 'whenIdle'), '请选择 1–1440 分钟和明确释放策略')
    if action == 'jupyterExecute':
        reviewable(params['code'])


def _target(db, account, action, params):
    related = None
    if action in CONTROL:
        related = db.job(params['jobId'])
        check(not related.get('owner') or account and related['owner'] == account['id'],
              '必须使用原授权账号核实此作业', 'IDENTITY')
        if action == 'cloudCancel':
            check(related['status'] in ('queued', 'running') and related['action'] not in ('colabRevoke', 'colabRelease'),
                  '此作业已结束或不可取消', 'CONFLICT')
        else:
            check(related['status'] == 'unknown' and related['action'] in RECONCILABLE and related.get('submitted'),
                  '只能核实已派发且结果未知的作业', 'CONFLICT')
    sid = params.get('sessionId')
    session = sessions(db, account).get(sid)
    check(not sid or session, '会话不存在或不属于该账号', 'NOT_FOUND')
    rid = session['runtimeId'] if sid else params.get('runtimeId')
    if related:
        rid = related.get('runtimeId')
    return related, session, rid


def plan(cloud, action, p):
    db = cloud.db
    accounts = account_rows(db)
    account = active_account(db)
    related, session, rid = _target(db, account, action, p)
    owner = account['id'] if account else ''
    remote = (action.startswith('colab') and action not in ('colabSetup', 'colabSelectAccount')) or bool(rid and rid != 'local')
    if related:
        remote = related['remote']
    active = db.jobs(active=True)
    caps = capabilities(cloud)
    if action == 'colabSelectAccount':
        check(p['accountId'] in accounts, '要切换的 Colab 账号不存在，请刷新', 'NOT_FOUND')
        check(not any(j['action'] == 'colabSetup' for j in active), '桌面配置向导进行中，请稍候', 'BUSY')
    elif action == 'colabSetup':
        cloud.desktop.precheck(cloud, active, caps)
    elif action != 'cloudCancel':
        check(not any(j['action'] == 'colabSetup' for j in active), '桌面配置向导进行中，请稍候', 'BUSY')
    if action not in ('cloudCancel', 'colabSelectAccount'):
        check(len(active) < 6, '已有多个活动作业，请稍候', 'BUSY')
        for job in active:
            if remote and job['remote']:
                if job.get('owner') == owner or action in AUTH + ('colabRefresh',) or job['action'] in AUTH + ('colabRefresh',):
                    check(action not in AUTH + ('colabRefresh',) and job['action'] not in AUTH + ('colabRefresh',),
                          '该账号有活动作业，请稍后操作', 'BUSY')
            if rid and rid != 'local':
                check(job.get('runtimeId') != rid, '该实例正在执行其他作业', 'BUSY')
            if session or related:
                target = session or related
                check(not target.get('sessionId') or target['sessionId'] != job.get('sessionId'), '原会话仍在使用', 'BUSY')
    if remote and action not in ('colabAuthorize', 'cloudCancel'):
        check(account, '请先在目标设备授权 Colab', 'REAUTHORIZE')
        check(account['scope'] == 'full' or action in ('colabRefresh', 'colabRevoke'),
              '需要重新授予完整 Colab 范围', 'SCOPE')
    if action == 'colabRevoke' and account:
        check(not any(j.get('owner') == owner for j in active), '当前账号仍有进行中的作业，请稍后撤销', 'BUSY')
        check(not any(j.get('owner') == owner for j in db.unresolved()), '当前账号存在待核实作业，请先核实再撤销', 'UNVERIFIED')
    row = resources(db, account).get(rid) if remote else None
    if action == 'colabSelectAccount':
        title = f'{DEVICE} · {ACTIONS[action][0]} · 插件本机'
    elif action == 'colabAuthorize':
        title = f'{DEVICE} · {ACTIONS[action][0]} · 账号 ' + (owner[:12] if owner else '待选择')
    else:
        title = f'{DEVICE} · {ACTIONS[action][0]} · ' + (f'账号 {owner or "待选择"}' if remote else ('插件本机' if action == 'colabSetup' else '自管本机'))
    data = dict(remote=remote, owner=owner if remote and action not in ('colabAuthorize', 'colabRevoke') else '')
    if rid:
        data.update(runtimeId=rid)
    if related:
        detail = f"{related['action']} {related['jobId']} · {related['status']}；不会重放代码或工作流。"
        if related['action'] == 'colabCreate':
            detail += '创建中取消不会终止已派发的申请，迟到的成功仍按原释放策略管理。'
        if action == 'cloudCancel':
            detail += '只中断有独占证据的本次作业；已产生的副作用不会回滚。'
    elif action == 'colabSetup':
        detail = ('将在目标设备打开仅绑定 127.0.0.1 的短时配置页（180 秒，一次性 state 与页面 nonce），'
                  '由你选择 Google Cloud 下载的桌面应用 OAuth 客户端 JSON。'
                  '仅把 client_secret 写入目标系统安全库，插件私有状态只保存非敏感的 client_id；'
                  '不授权 Google 账号、不联网查询、不申请任何 Colab 实例。')
        data['desktopManaged'] = cloud.desktop.managed
    elif action == 'colabSelectAccount':
        target = accounts[p['accountId']]
        data.update(accountId=target['id'], scope=target['scope'])
        detail = (f"切换当前操作账号为 {target['id'][:12]}（{'完整授权' if target['scope'] == 'full' else '只读授权'}）。"
                  '其他已授权账号及其资源保持独立，不合并、不改投；已有作业仍按原账号记录。')
    elif action == 'colabAuthorize':
        check(caps['oauth'], '请在目标设备配置桌面客户端、安全存储及可选依赖', 'DESKTOP')
        detail = ('只读：仅订阅和规格。' if p['scope'] == 'readonly' else '完整：可列出、连接、创建及释放资源。')
        detail += ('在目标设备打开系统浏览器，选择要授权的 Google 账号；该账号会新增或更新并设为当前账号，'
                   '其他已授权账号保留。同一账号不能从完整降为只读，需先撤销原授权。')
    elif action == 'colabRevoke':
        live = [k for k, v in resources(db, account).items() if v.get('createJob') and not v.get('releasedAt')]
        data['accountId'] = owner
        detail = ('撤销当前账号的 Google 授权并移除本地刷新凭据；其他已授权账号保留；不会释放该账号的实例，'
                  '自动回收将暂停。请先处理：' + (', '.join(live) or '无自建实例'))
    elif action == 'colabRefresh':
        detail = '查询订阅、规格资格' + ('和实际实例列表。' if account['scope'] == 'full' else '。只读不列实例。')
    elif action == 'colabCreate':
        check(caps['jupyter'], '请先安装 Jupyter 通道依赖再创建实例', 'DEPENDENCY')
        check(not any(j['action'] == 'colabCreate' and j.get('owner') == owner for j in active),
              '当前账号已有实例申请进行中，请等待回执', 'BUSY')
        check(any(item['eligible'] and item['key'] == p['spec'] for item in account_data(db, account, 'specs', [])),
              '请先刷新并选择有资格的规格；资格不保证库存', 'INELIGIBLE')
        check(not any(j['owner'] == owner and j['action'] == 'colabCreate' for j in db.unresolved()),
              '存在结果未知的原申请，请先对账，避免重复扣费', 'UNVERIFIED')
        data.update(p)
        detail = (f"{json.dumps(p['spec'])} · 最长 {p['maxMinutes']} 分钟（本机计时）；可能消耗 CU，"
                  '余额和费率未知，非扣费上限；建议优先复用。')
        if p['releasePolicy'] == 'whenIdle':
            detail += '授权自动释放：执行结束、取消、断开或到期后，关闭本次空闲独占会话，仅删除可核实无其他占用的自建实例。离线或无法核实时需手动处理。'
        else:
            detail += '手动释放：超时只停止派发，可能继续计费，必须自行释放。'
    else:
        check(rid == 'local' or row and not row.get('releasedAt') and not row.get('lost'),
              '实例已回收或不在已核实清单中，请刷新', 'NOT_FOUND')
        data.update(identity=cloud.local.identity if rid == 'local' else row.get('identity'))
        if session:
            data.update(sessionId=session['sessionId'], identity=session['identity'])
        detail = f"实例 {rid} · " + ('自建' if row and owned(row) else '自管或借用')
        if action == 'colabRelease':
            check(row and owned(row), '仅允许释放有创建回执的自建实例', 'IDENTITY')
            affected = [s['sessionId'] for s in sessions(db, account).values() if s['runtimeId'] == rid]
            unknown = [j['jobId'] for j in db.unresolved() if j.get('runtimeId') == rid and j['owner'] == owner]
            check(not affected and not unknown, '需先断开会话或核实受影响作业：' + ', '.join(affected + unknown), 'BUSY')
            detail += '；受影响活动任务与会话：无。再次核实空闲后永久释放，未归档数据可能丢失。'
        else:
            check(caps['jupyter'] and (rid != 'local' or caps['local']), '目标 Jupyter 配置或依赖不可用', 'DEPENDENCY')
            if row and action != 'jupyterDisconnect':
                check(row['status'] in ('available', 'ready') and (not row.get('deadline') or now() < row['deadline']),
                      '实例未就绪或本地期限已过，请核实或释放', 'EXPIRED')
            if session:
                detail += f"；会话 {session['sessionId']} / 内核 {session['kernelId']}。"
                if action == 'jupyterExecute':
                    check(session['status'] == 'connected', '请先重连原会话', 'CONFLICT')
                    check(not any(j.get('sessionId') == session['sessionId'] for j in db.unresolved()), '原作业待核实，不能重复执行', 'UNVERIFIED')
                    detail += '以目标内核权限执行，非沙箱。' + json.dumps(p['code'][:1024], ensure_ascii=False)
                    if len(p['code']) > 1024:
                        detail += '…请核对完整代码，摘要 ' + digest(p['code'])
                else:
                    detail += '仅核实原内核，不重放代码。' if action == 'jupyterReconnect' else '关闭本次会话和内核，未保存的数据会丢失。'
            else:
                detail += '；创建隔离的 python3 会话，不接管已有内核。'
            if row and row.get('releasePolicy') == 'whenIdle':
                detail += '已授权在执行结束、断开或超时且确认空闲后自动释放。'
    binding = [title, detail, data, account if remote else None, row, session, related,
               cloud.oauth.client if remote else '', account_data(db, account, 'refreshedAt') if remote else None,
               cloud.desktop.managed if action == 'colabSetup' else None,
               sorted((aid, value.get('scope'), value.get('client')) for aid, value in accounts.items())
               if action in ('colabAuthorize', 'colabSelectAccount', 'colabRevoke') else None]
    return title + '\n' + detail, digest(binding), data


def new_job(action, data, row=None):
    start = now()
    job = dict(jobId=uuid4().hex, action=action, status='queued', createdAt=start, updatedAt=start,
               deadline=start + 3600000, message='已确认，正在准备', **data)
    if action == 'colabCreate':
        job.update(requestId=str(uuid4()), runtimeId='flow-' + uuid4().hex, deadline=start + data['maxMinutes'] * 60000)
    if action == 'colabSetup':
        job.update(deadline=start + 240000)
    if action in ('jupyterExecute', 'jupyterConnect') and row and row.get('deadline'):
        job.update(deadline=min(job['deadline'], row['deadline']))
    return job
