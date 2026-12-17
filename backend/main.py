"""Flow process RPC. Only the published generation accepts UI business calls."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND))  # -I excludes the script directory as well as cwd.

from adapters import Cloud, CloudError
import graph
from graph import FlowError, check, digest, encode, fields, identifier, number, size, text
import processes
from runner import Runner
from store import Store, state_root

CONTRIBUTION = 'aih.flow.ui'
ACTIONS = (
    ('snapshot', '工作台快照', 'read'),
    ('events', '运行日志', 'read'),
    ('retireSummary', '停用前检查', 'read'),
    ('saveSnippet', '保存片段', 'write'),
    ('saveWorkflow', '保存工作流', 'write'),
    ('start', '启动运行', 'confirm'),
    ('cancel', '取消运行', 'confirm'),
)
DESCRIPTOR = dict(schemaVersion=1, title='Flow', retireAction='retireSummary', actions=[
    dict(name=name, label=label, mode=mode) for name, label, mode in ACTIONS
])
DESCRIPTOR['actions'].extend(Cloud.describe_actions())
CLOUD_ACTIONS = {item['name'] for item in Cloud.describe_actions()}
OK = {'ok': True}


def resolve(db, wf):
    return {step['id']: db.get('snippets', step['snippetId'], step.get('snippetRevision'))
            for step in wf['steps']}


def plan_start(db, params):
    fields(params, ('workflowId', 'revision', 'params'))
    wf = db.get('workflows', identifier(params['workflowId']))
    check(wf['revision'] == number(params['revision'], 1), '工作流已更新，请刷新后重试', 'conflict')
    order = graph.workflow(wf)
    overrides = graph.parameters(params['params'])
    check(overrides.keys() <= wf['params'].keys(), '运行参数必须先在工作流中声明')
    values = graph.parameters({**wf['params'], **overrides})
    snippets = resolve(db, wf)
    available = processes.interpreters()
    commands = {}
    for key in order:
        language = snippets[key]['language']
        check(language in available, f'步骤 {key} 缺少 {language} 解释器', 'unavailable')
        commands[language] = available[language]
    return dict(workflow=wf, snippets=snippets, order=order, params=values, commands=commands,
                identities={lang: processes.identity(argv) for lang, argv in commands.items()},
                platform=sys.platform, device=socket.gethostname(), adapter='local@1',
                root=str(db.root), epoch=db.epoch)


def start_summary(plan, rid):
    wf = plan['workflow']
    cwd = Path(plan['root']) / 'runs' / rid / 'work'
    lines = [f"本机 {plan['device']} ({plan['platform']}) · {wf['name']} v{wf['revision']} · 并发 {wf['concurrency']}",
             f'工作目录：{cwd}', '环境参数名：' + (', '.join(plan['params']) or '无'),
             '仅按所选次数退避重试确定脚本未启动的临时资源错误；非零退出、超时、结果不明均不重试。',
             '以服务账户权限运行，非沙箱。结束回收进程树，仅归档 FLOW_ARTIFACT_DIR 内的文件。']
    for lang, argv in plan['commands'].items():
        lines.append(f"{lang}: {' '.join(argv)} <脚本>")
    steps = {s['id']: s for s in wf['steps']}
    shown = set()
    for key in plan['order']:
        step = steps[key]
        snippet = plan['snippets'][key]
        lines.append(f"{key} {step['name']} ← {','.join(step['needs']) or '无'} / {step.get('condition') or 'success()'}"
                     f" / {step['timeout']}s / 重试 {step['retries']} 次 / {snippet['language']}"
                     f" {snippet['name']} v{snippet['revision']}")
        ref = snippet['id'], snippet['revision']
        if ref not in shown:
            shown.add(ref)
            code = snippet['code']
            excerpt = json.dumps(code[:768], ensure_ascii=False)
            if len(code) > 768:
                excerpt += ' …（仅节选，请先核对完整脚本）sha256:' + hashlib.sha256(code.encode()).hexdigest()
            lines.append(excerpt)
    return '\n'.join(lines)


class Workbench:
    def __init__(self, db):
        self.db = db
        self.cloud = Cloud(str(db.root))
        self.runner = Runner(db)
        self.secret = secrets.token_bytes(32)  # Preview cannot cross a publication.

    def close(self):
        try:
            self.cloud.close()
        finally:
            self.runner.shutdown()
            self.db.close()

    def call(self, value):
        fields(value, ('schemaVersion', 'kind', 'action', 'params', 'phase', 'requestId'), ('revision',))
        check(size(value) <= 256 * 1024, '请求超过 256 KiB', 'limit')
        action, params = value['action'], value['params']
        request = text(value['requestId'], 256)
        check(isinstance(params, dict), '未知动作或参数类型无效')
        if action in CLOUD_ACTIONS:
            try:
                return self.cloud.call(action, params, value['phase'], request, value.get('revision', ''))
            except CloudError as exc:
                raise FlowError(re.sub('[^a-z0-9_]', '_', str(exc.code).lower()), str(exc)) from None
        mode = next((mode for name, _, mode in ACTIONS if name == action), None)
        check(mode, '未知动作或参数类型无效')
        if mode == 'confirm':
            return self.confirm(action, params, request, value['phase'], value.get('revision'))
        check(value['phase'] == 'execute' and not value.get('revision'), '此动作无需预览')
        with self.db.transaction(write=mode == 'write') as db:
            if action == 'saveSnippet':
                graph.snippet(params)
                return db.save('snippets', params)
            if action == 'saveWorkflow':
                graph.workflow(params)
                resolve(db, params)
                return db.save('workflows', params)
            if action == 'events':
                fields(params, ('runId', 'after'))
                return db.events(identifier(params['runId']), number(params['after']))
            fields(params, ())
            if action == 'retireSummary':
                local = db.summary().get('summary', '')
                cloud = self.cloud.retire_summary()
                summary = '\n'.join(part for part in (local, cloud) if part)
                if len(summary) > 4000:
                    summary = summary[:3990] + '…（摘要过长，请在插件内核对）'
                return {'summary': summary}
            return db.snapshot(sys.platform, list(processes.interpreters()))

    def confirm(self, action, params, request, phase, revision):
        preview = phase == 'preview'
        if preview:
            check(not revision, '预览不能指定确认版本')
            nonce = secrets.token_hex(16)
        else:
            check(phase == 'execute' and isinstance(revision, str)
                  and re.fullmatch('[0-9a-f]{96}', revision), '请先预览并确认', 'confirmation')
            nonce = revision[:32]
        with self.runner.gate:
            check(not self.runner.retired, '实例已停用', 'retired')
            with self.db.transaction(write=not preview) as db:
                if action == 'start':
                    plan = plan_start(db, params)
                else:
                    fields(params, ('runId',))
                    run = db.run(identifier(params['runId']))
                    check(run['status'] in ('queued', 'running') and run['id'] in self.runner.active,
                          '运行已结束或正在取消，请刷新', 'conflict')
                    plan = dict(id=run['id'], status=run['status'], startedAt=run['startedAt'], epoch=db.epoch)
                payload = encode([nonce, action, params, plan]).encode()
                expected = nonce + hmac.digest(self.secret, payload, 'sha256').hex()
                if preview:
                    summary = start_summary(plan, nonce) if action == 'start' else (
                        f"取消本机运行 {run['name']} ({run['id']}, {run['status']})。停止派发，终止本次进程树；"
                        '已发生的副作用不会回滚，不自动重试。')
                    return dict(summary=summary, revision=expected)
                check(hmac.compare_digest(revision, expected), '预览内容已变化或已失效，请重新确认', 'conflict')
                if action == 'start':
                    key = digest(request)
                    existing = db.accepted(key, digest(revision))
                    if existing:
                        return existing
                    run = db.create(nonce, plan, key, digest(revision))
                else:
                    run = self.runner.mark_cancel(db, run)
            if action == 'start':
                self.runner.enqueue(nonce, plan)
            else:
                self.runner.active[run['id']].set()
            return run


class Plugin:
    def __init__(self):
        self.state = 'new'
        self.generation = self.workbench = None

    def close(self):
        self.state = 'retired'
        if self.workbench:
            self.workbench.close()
            self.workbench = None

    def prepare(self, params):
        check(self.state == 'new', '进程已准备', 'state')
        generation = number(params.get('generation'), 1, 2**63 - 1)
        plugins = params.get('plugins')
        check(isinstance(plugins, list) and len(plugins) == 1 and isinstance(plugins[0], dict),
              '只支持单实例进程')
        spec = plugins[0]
        manifest = spec.get('manifest', {})
        check(isinstance(manifest, dict) and manifest.get('pluginId', 'aih.flow') == 'aih.flow', '插件身份不匹配')
        self.instance = text(spec.get('instanceId'), 256)
        self.root = state_root(spec.get('stateDir'), BACKEND.parent)
        check(sys.version_info >= (3, 9) and (sys.platform in ('win32', 'darwin') or all(hasattr(os, name) for name in
              ('waitid', 'P_PID', 'WEXITED', 'WNOWAIT', 'killpg'))), '需要支持进程树回收的 Python 3.9+', 'runtime')
        for argv in processes.interpreters().values():
            processes.identity(argv)
        self.generation, self.state = generation, 'prepared'
        return dict(state=self.state, lifecycleVersion=1)

    def dispatch(self, method, params):
        check(isinstance(params, dict), '需要对象参数')
        if method in ('status', 'ping'):
            return dict(ok=True, state=self.state)
        if method == 'prepare':
            return self.prepare(params)
        if method == 'shutdown':
            self.close()
            return OK
        check(number(params.get('generation'), 1, 2**63 - 1) == self.generation, '代次不匹配', 'generation')
        if method in ('retiring', 'dispose'):
            self.close()
            return OK if method == 'retiring' else {'state': 'disposed'}
        if method == 'activate':
            check(self.state == 'prepared', '实例未准备', 'state')
            self.state = 'active'
            return {'state': self.state}
        if method == 'published':
            check(self.state == 'active', '实例未激活或已发布', 'state')
            root = state_root(str(self.root), BACKEND.parent)
            self.workbench = Workbench(Store(root, self.instance))
            self.state = 'published'
            return OK
        check(method == 'invoke' and self.state != 'retired' and params.get('contributionId') == CONTRIBUTION,
              '未知方法或视图已失效', 'state')
        value = params.get('value')
        check(isinstance(value, dict) and type(value.get('schemaVersion')) is int
              and value['schemaVersion'] == 1, '不支持的视图协议')
        if value.get('kind') == 'describe':
            fields(value, ('schemaVersion', 'kind'))
            return DESCRIPTOR
        check(value.get('kind') == 'call' and self.state == 'published', '实例未发布或请求无效', 'state')
        return self.workbench.call(value)


def serve():
    os.umask(0o077)
    plugin = Plugin()
    try:
        while True:
            line = sys.stdin.buffer.readline(1024 * 1024 + 1)
            if not line or len(line) > 1024 * 1024:
                break
            request_id = ''
            try:
                msg = json.loads(line)
                fields(msg, ('id', 'method'), ('params',))
                request_id = text(msg['id'], 256)
                result = plugin.dispatch(msg['method'], msg.get('params', {}))
                check(size(result) <= 256 * 1024, '响应超过 256 KiB', 'limit')
                response = dict(id=request_id, result=result)
            except FlowError as exc:
                response = dict(id=request_id, error=dict(code=exc.code, message=str(exc)))
            except (ValueError, TypeError, RecursionError):
                response = dict(id=request_id, error=dict(code='flow_invalid', message='请求格式无效'))
            except Exception:
                response = dict(id=request_id, error=dict(code='flow_internal', message='操作未确认，请核实状态及实例目录'))
            sys.stdout.buffer.write(encode(response).encode() + b'\n')
            sys.stdout.buffer.flush()
    finally:
        plugin.close()


if __name__ == '__main__':
    try:
        serve()
    except Exception:
        sys.exit(1)  # Never emit raw requests or stack traces to host diagnostics.
