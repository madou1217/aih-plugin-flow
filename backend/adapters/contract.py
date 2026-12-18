"""Pure, local planning and whitelisted projections for the host confirmation boundary."""

import json
import socket
from uuid import uuid4

from .colab import notebook_hash, spec
from .journal import now
from .output import reviewable
from .resources import owned, resources, sessions
from .transport import check, digest, identifier, installed

ACTIONS = {
    'cloudStatus': ('环境状态', ()),
    'colabAuthorize': ('授权 Google 账号', ()),
    'colabSelectAccount': ('切换当前 Colab 账号', ('accountId',)),
    'colabRevoke': ('撤销当前账号 Colab 授权', ()),
    'colabRefresh': ('刷新 Colab 资源', ()),
    'colabCreate': ('创建 Colab 实例', ('spec', 'maxMinutes', 'releasePolicy', 'autoRenew', 'keepAlive')),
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
RECONCILABLE = ('colabCreate', 'colabRenew', 'colabRelease', 'jupyterConnect', 'jupyterExecute', 'jupyterDisconnect')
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


def prune_foreign_accounts(db, client_digest):
    """Drop accounts bound to a previous (non-bundled) OAuth client."""
    with db.transaction():
        rows = account_rows(db)
        keep = {k: v for k, v in rows.items() if v.get('client') == client_digest}
        if len(keep) != len(rows):
            db.set('accounts', keep)
            active = db.get('activeAccount')
            if active not in keep:
                db.set('activeAccount', next(iter(keep), ''))
            for key in set(rows) - set(keep):
                db.set('subscription:' + key, None)
                db.set('specs:' + key, [])
                db.set('refreshedAt:' + key, None)
        if db.get('desktopClient'):
            db.set('desktopClient', None)


def project(row, keys):
    return {k: row[k] for k in keys.split() if k in row}


def capabilities(cloud):
    libs = {'requests': 'requests', 'google-auth': 'google.auth', 'keyring': 'keyring', 'websockets': 'websockets'}
    missing = [pkg for pkg, name in libs.items() if not installed(name)]
    rest = 'requests' not in missing
    auth = rest and 'google-auth' not in missing and 'keyring' not in missing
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
                    'verifiedAt releaseJob createJob autoRenew keepAlive leaseMinutes renewedAt '
                    'keepAliveAt keepAliveError snapshotAt snapshotBytes snapshotState snapshotMessage '
                    'restoreState restoreMessage renewCount recoveredAt renewFrom replacedBy')
    session_keys = 'sessionId runtimeId kernelId status verifiedAt'
    job_keys = 'jobId action status message createdAt updatedAt runtimeId sessionId artifacts automatic deadline'
    result = dict(device=DEVICE, capabilities=capabilities(cloud), serverTime=now(),
                  auth=dict(source='google-colab-cli', client=cloud.oauth.client,
                            message='使用 google-colab-cli 官方 OAuth 客户端；无需 Google Cloud 项目或自建 OAuth 客户端'),
                  refreshedAt=account_data(db, account, 'refreshedAt'),
                  account=project(account, 'id scope email') if account else None,
                  accounts=[project(row, 'id scope email') for row in accounts.values()],
                  subscription=account_data(db, account, 'subscription'),
                  specs=account_data(db, account, 'specs', []),
                  runtimes=[dict(project(r, runtime_keys), owned=owned(r)) for r in rows.values()],
                  sessions=[project(s, session_keys) for s in sessions(db, account).values()],
                  jobs=[])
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
    if action == 'colabRelease':
        check(params['runtimeId'] != 'local', '不能释放自管实例')
    if action == 'colabCreate':
        spec(params['spec'])
        check(type(params['maxMinutes']) is int and 1 <= params['maxMinutes'] <= 1440
              and params['releasePolicy'] in ('manual', 'whenIdle')
              and type(params['autoRenew']) is bool and type(params['keepAlive']) is bool,
              '请选择 1–1440 分钟、明确释放策略和续期/保活开关')
        check(params['releasePolicy'] == 'manual' or not (params['autoRenew'] or params['keepAlive']),
              'whenIdle 会在本次执行结束后自动释放实例；自动续期/保活需选择 manual 手动释放', 'CONFLICT')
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
    remote = (action.startswith('colab') and action != 'colabSelectAccount') or bool(rid and rid != 'local')
    if related:
        remote = related['remote']
    active = db.jobs(active=True)
    caps = capabilities(cloud)
    if action == 'colabSelectAccount':
        check(p['accountId'] in accounts, '要切换的 Colab 账号不存在，请刷新', 'NOT_FOUND')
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
        check(account, '请先授权 Google 账号', 'REAUTHORIZE')
    if action == 'colabRevoke' and account:
        check(not any(j.get('owner') == owner for j in active), '当前账号仍有进行中的作业，请稍后撤销', 'BUSY')
        check(not any(j.get('owner') == owner for j in db.unresolved()), '当前账号存在待核实作业，请先核实再撤销', 'UNVERIFIED')
    row = resources(db, account).get(rid) if remote else None
    if action == 'colabSelectAccount':
        title = f'{DEVICE} · {ACTIONS[action][0]} · 插件本机'
    elif action == 'colabAuthorize':
        title = f'{DEVICE} · {ACTIONS[action][0]} · 账号 ' + (owner[:12] if owner else '待选择')
    else:
        title = f'{DEVICE} · {ACTIONS[action][0]} · ' + (f'账号 {owner or "待选择"}' if remote else '自管本机')
    data = dict(remote=remote, owner=owner if remote and action not in ('colabAuthorize', 'colabRevoke') else '')
    if rid:
        data.update(runtimeId=rid)
    if related:
        detail = f"{related['action']} {related['jobId']} · {related['status']}；不会重放代码或工作流。"
        if related['action'] == 'colabCreate':
            detail += '创建中取消不会终止已派发的申请，迟到的成功仍按原释放策略管理。'
        if action == 'cloudCancel':
            detail += '只中断有独占证据的本次作业；已产生的副作用不会回滚。'
    elif action == 'colabSelectAccount':
        target = accounts[p['accountId']]
        data.update(accountId=target['id'], scope=target['scope'])
        label = target.get('email') or target['id'][:12]
        detail = (f"切换当前操作账号为 {label}。"
                  '其他已授权账号及其资源保持独立，不合并、不改投；已有作业仍按原账号记录。')
    elif action == 'colabAuthorize':
        check(caps['oauth'], '请先安装目标 Python 环境的 requests、google-auth[requests] 与 keyring 依赖', 'DEPENDENCY')
        detail = ('使用 google-colab-cli 内置的官方 OAuth 客户端（项目 colab-cli，允许访问 Colab API），'
                  '无需 Google Cloud 项目或自建 OAuth 客户端。在目标设备打开系统浏览器，选择要授权的 Google 账号；'
                  '可访问的实例规格与高内存由该账号的 Colab 订阅决定。授权会新增账号或更新同账号并设为当前账号，'
                  '其他已授权账号保留。')
    elif action == 'colabRevoke':
        live = [k for k, v in resources(db, account).items() if v.get('createJob') and not v.get('releasedAt')]
        data['accountId'] = owner
        detail = ('撤销当前账号的 Google 授权并移除本地刷新凭据；其他已授权账号保留；不会释放该账号的实例，'
                  '自动回收、自动续期与保活将暂停。请先处理：' + (', '.join(live) or '无自建实例'))
    elif action == 'colabRefresh':
        detail = '使用 google-colab-cli 同一 Colab 后端查询 CU 余额/费率、可用 GPU/TPU 规格和实际实例列表。'
    elif action == 'colabCreate':
        check(caps['jupyter'], '请先安装 Jupyter 通道依赖再创建实例', 'DEPENDENCY')
        check(not any(j['action'] == 'colabCreate' and j.get('owner') == owner for j in active),
              '当前账号已有实例申请进行中，请等待回执', 'BUSY')
        check(any(item['eligible'] and item['key'] == p['spec'] for item in account_data(db, account, 'specs', [])),
              '请先同步并选择账号有资格的规格；资格不保证库存', 'INELIGIBLE')
        check(not any(j['owner'] == owner and j['action'] == 'colabCreate' for j in db.unresolved()),
              '存在结果未知的原申请，请先对账，避免重复扣费', 'UNVERIFIED')
        data.update(p)
        detail = (f"{json.dumps(p['spec'])} · 本地时限 {p['maxMinutes']} 分钟（本机计时）；可能消耗 Colab CU，"
                  '余额和费率以同步结果为准，本地时限非扣费上限；建议优先复用；后端按当前账号订阅判定资格与容量。')
        if p['releasePolicy'] == 'whenIdle':
            detail += '授权自动释放：执行结束、取消、断开或到期后，关闭本次空闲独占会话，仅删除可核实无其他占用的自建实例。离线或无法核实时需手动处理。'
        else:
            detail += '手动释放：超时只停止派发，可能继续计费，必须自行释放。'
        if p['spec']['accelerator'] != 'NONE':
            detail += 'GPU/TPU 分配可能受 Colab 容量与排队影响较久；提交申请后会自动核实并持续等待分配，不会重复创建实例，无需手动对账。'
        if p['autoRenew']:
            detail += (f"自动续期：本地时限到期前按 {p['maxMinutes']} 分钟周期自动延长，不会因本地倒计时停止使用或自动释放；"
                       '执行或断开后自动保存工作区快照，若实例被 Colab 平台回收，将按相同规格自动重新申请并恢复 /content 文件、'
                       '常见模型缓存与已安装 pip 包（内存中进程与变量不保留）；快照保存在目标设备插件私有状态目录，释放实例时删除。')
        if p['keepAlive']:
            detail += '保活：约每 5 分钟在实例内独立保活内核执行一次轻量心跳，降低 Colab 空闲回收概率；'
        if p['autoRenew'] or p['keepAlive']:
            detail += '续期与保活会持续消耗 CU 直到手动释放，且不能阻止 Google 的平台回收或最长会话限制。'
        elif p['releasePolicy'] == 'manual':
            detail += '未启用自动续期/保活：实例被回收后本地文件会丢失。'
    else:
        check(rid == 'local' or row and not row.get('releasedAt') and not row.get('lost'),
              '实例已回收或不在已核实清单中，请刷新', 'NOT_FOUND')
        data.update(identity=cloud.local.identity if rid == 'local' else row.get('identity'))
        if session:
            data.update(sessionId=session['sessionId'], identity=session['identity'])
        detail = f"实例 {rid} · " + ('自建' if row and owned(row) else '自管或借用')
        if action == 'colabRelease':
            check(row and owned(row), '仅允许释放有创建回执的自建实例', 'IDENTITY')
            check(not (rid in getattr(cloud, '_snapshot_busy', set())), '正在保存工作区快照，请稍后释放', 'BUSY')
            affected = [s['sessionId'] for s in sessions(db, account).values() if s['runtimeId'] == rid]
            unknown = [j['jobId'] for j in db.unresolved() if j.get('runtimeId') == rid and j['owner'] == owner]
            check(not affected and not unknown, '需先断开会话或核实受影响作业：' + ', '.join(affected + unknown), 'BUSY')
            detail += '；受影响活动任务与会话：无。再次核实空闲后永久释放，未归档数据可能丢失。'
            modes = [name for flag, name in ((row.get('autoRenew'), '自动续期'), (row.get('keepAlive'), '保活')) if flag]
            if modes:
                detail += '该实例启用了' + '与'.join(modes) + '：释放后会停止对应维护'
                if row.get('autoRenew'):
                    detail += '并删除本机保存的工作区快照'
                detail += '。'
        else:
            check(caps['jupyter'] and (rid != 'local' or caps['local']), '目标 Jupyter 配置或依赖不可用', 'DEPENDENCY')
            if row and action != 'jupyterDisconnect':
                renewable = bool(row.get('autoRenew'))
                ready = row['status'] in ('available', 'ready') or (renewable and row['status'] == 'expired')
                check(ready and (renewable or not row.get('deadline') or now() < row['deadline']),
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
                    detail += '仅核实原内核，不重放代码。' if action == 'jupyterReconnect' else '仅关闭本次会话内核并释放其内核内变量；不释放实例，运行环境文件保留。'
            else:
                detail += '；创建隔离的 python3 会话，不接管已有内核。'
            if row and (row.get('autoRenew') or row.get('keepAlive')):
                modes = [name for flag, name in ((row.get('autoRenew'), '自动续期与工作区快照'), (row.get('keepAlive'), '保活心跳')) if flag]
                detail += '已启用' + '、'.join(modes) + '。'
            elif row and row.get('releasePolicy') == 'whenIdle':
                detail += '已授权在执行结束、断开或超时且确认空闲后自动释放。'
    volatile = {'keepAliveAt', 'keepAliveError', 'keepAliveKernel', 'snapshotAt', 'snapshotBytes',
                'snapshotState', 'snapshotMessage', 'snapshotDue', 'snapshotRetryAt', 'presenceAt',
                'deadline', 'renewedAt', 'renewRetryAt'}
    binding_row = {k: v for k, v in row.items() if k not in volatile} if row else row
    binding = [title, detail, data, account if remote else None, binding_row, session, related,
               cloud.oauth.client if remote else '', account_data(db, account, 'refreshedAt') if remote else None,
               sorted((aid, value.get('scope'), value.get('client'), value.get('email', ''))
                      for aid, value in accounts.items())
               if action in ('colabAuthorize', 'colabSelectAccount', 'colabRevoke') else None]
    return title + '\n' + detail, digest(binding), data


def new_job(action, data, row=None):
    start = now()
    job = dict(jobId=uuid4().hex, action=action, status='queued', createdAt=start, updatedAt=start,
               deadline=start + 3600000, message='已确认，正在准备', **data)
    if action == 'colabCreate':
        job.update(requestId=str(uuid4()), runtimeId='flow-' + uuid4().hex, nbh=notebook_hash(),
                   deadline=start + data['maxMinutes'] * 60000,
                   leaseMinutes=data['maxMinutes'], autoRenew=data['autoRenew'], keepAlive=data['keepAlive'],
                   keepId=uuid4().hex if data['autoRenew'] else '')
    if (action in ('jupyterExecute', 'jupyterConnect') and row and row.get('deadline')
            and not row.get('autoRenew')):
        job.update(deadline=min(job['deadline'], row['deadline']))
    return job


def new_renew_job(owner, old_row):
    start = now()
    minutes = old_row.get('leaseMinutes') or 60
    return dict(jobId=uuid4().hex, action='colabRenew', status='queued', createdAt=start,
                updatedAt=start, deadline=start + 3600000, message='实例已被回收，正在自动续租',
                remote=True, owner=owner, spec=old_row['spec'], maxMinutes=minutes,
                releasePolicy='manual', autoRenew=True, keepAlive=bool(old_row.get('keepAlive')),
                keepId=old_row.get('keepId', ''), renewFrom=old_row['runtimeId'],
                runtimeId='flow-' + uuid4().hex, requestId=str(uuid4()), nbh=notebook_hash())
