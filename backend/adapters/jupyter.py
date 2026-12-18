"""Jupyter REST sessions and parent-correlated kernel channels. Never replay code."""

import base64
import hashlib
import json
import logging
import os
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlencode
from uuid import uuid4

from . import vault
from .transport import CloudError, HttpError, check, digest, http, identifier, receive

KEEPALIVE_PATH = 'flow-keepalive.ipynb'


def loopback(name):
    port = os.environ.get(name, '')
    if port.isascii() and port.isdigit() and len(port) <= 5 and 1024 <= int(port) <= 65535:
        return 'http://127.0.0.1:' + str(int(port))
    return ''


class Local:
    kind = 'local'

    def __init__(self):
        self.url = loopback('FLOW_JUPYTER_PORT')
        self.anonymous = os.environ.get('FLOW_JUPYTER_ANONYMOUS') == '1'
        self.identity = digest([self.url, self.anonymous])

    @property
    def headers(self):
        check(self.url, '请在目标机配置自管 Jupyter 回环端口', 'LOCAL_REQUIRED')
        if self.anonymous:
            return {}
        token = vault.secret('jupyter:' + self.url)
        return {'Authorization': 'token ' + token}

    def expiring(self):
        return False


class Jupyter:
    def __init__(self, connection):
        self.connection = connection
        self.colab = getattr(connection, 'kind', 'local') == 'colab'

    def _api(self, path, method='GET', **kwargs):
        with http() as session:
            headers = self.connection.headers
            if not headers and method != 'GET':
                # Same-origin Tornado XSRF cookie for an explicitly anonymous local server.
                receive(session, 'GET', self.connection.url + '/', binary=True)
                check(session.cookies.get('_xsrf'), '自管 Jupyter 需要 XSRF 支持', 'XSRF')
                headers = {'X-XSRFToken': session.cookies['_xsrf']}
            return receive(session, method, self.connection.url + '/api/' + path,
                           headers=headers, **kwargs)

    def python(self):
        if self.colab:
            return 'python3'
        specs = self._api('kernelspecs')['kernelspecs']
        check(specs.get('python3', {}).get('spec', {}).get('language', '').lower() == 'python',
              '目标缺少 python3 内核', 'KERNEL_REQUIRED')
        return 'python3'

    def _create_colab_kernel(self, path):
        row = self._api('kernels', 'POST', json={'name': 'python3', 'path': path})
        check(isinstance(row, dict) and isinstance(row.get('id'), str)
              and row.get('name', 'python3') == 'python3',
              '新内核与请求不符，请人工核实', 'IDENTITY')
        return row

    def _contents_request(self, method, path, *, params=None, json_data=None, timeout=(10, 30)):
        check(self.colab, '仅 Colab 实例支持内容通道', 'PROTOCOL')
        quoted = quote(path.lstrip('/'), safe='/')
        url = self.connection.url.rstrip('/') + '/api/contents/' + quoted
        query = {'authuser': '0', 'colab-runtime-proxy-token': self.connection.token}
        if params:
            query.update(params)
        headers = {'X-Colab-Client-Agent': 'colab-cli', 'Accept': 'application/json'}
        with http() as session:
            return receive(session, method, url, headers=headers, params=query,
                           json=json_data, timeout=timeout)

    def contents_put(self, path, data, *, timeout=(10, 120)):
        check(isinstance(data, (bytes, bytearray)) and len(data) <= 8 << 20,
              '恢复分片无效或过大', 'INVALID_ARGUMENT')
        name = path.rsplit('/', 1)[-1]
        payload = {'name': name, 'path': path, 'type': 'file', 'format': 'base64',
                   'content': base64.b64encode(bytes(data)).decode('ascii'), 'chunk': 1}
        return self._contents_request('PUT', path, json_data=payload, timeout=timeout)

    def contents_delete(self, path):
        try:
            return self._contents_request('DELETE', path)
        except HttpError as exc:
            if exc.status != 404:
                raise
            return {}

    def contents_download_raw(self, path, dest, *, stop=None, max_bytes=None):
        check(self.colab, '仅 Colab 实例支持内容通道', 'PROTOCOL')
        quoted = quote(path.lstrip('/'), safe='/')
        url = self.connection.url.rstrip('/') + '/files/' + quoted
        query = {'authuser': '0', 'colab-runtime-proxy-token': self.connection.token}
        headers = {'X-Colab-Client-Agent': 'colab-cli'}
        for attempt in range(5):
            digest = hashlib.sha256()
            total = 0
            try:
                with http() as session:
                    with session.request('GET', url, headers=headers, params=query, stream=True,
                                         allow_redirects=False, timeout=(10, 60)) as response:
                        if not 200 <= response.status_code < 300:
                            raise HttpError(response.status_code)
                        with open(dest, 'wb') as handle:
                            for chunk in response.iter_content(1024 * 1024):
                                if stop is not None and stop.is_set():
                                    raise CloudError('CLOSED', '已停止')
                                if not chunk:
                                    continue
                                total += len(chunk)
                                if max_bytes is not None and total > max_bytes:
                                    raise CloudError('SNAPSHOT_FAILED', '快照归档超过体积上限')
                                digest.update(chunk)
                                handle.write(chunk)
                return total, digest.hexdigest()
            except CloudError as exc:
                if exc.code != 'NETWORK' or attempt == 4:
                    raise
                time.sleep(0.5 * (attempt + 1))

    def new_session(self, job_id, resume=False, saved_kernel='', ignore_kernels=()):
        path = 'flow-' + identifier(job_id) + '.ipynb'
        if self.colab:
            if resume:
                kernels = self._api('kernels')
                check(isinstance(kernels, list), '内核清单无效，请人工核实', 'PROTOCOL')
                if saved_kernel:
                    rows = [k for k in kernels if isinstance(k, dict) and k.get('id') == saved_kernel]
                    check(len(rows) == 1, '未找到唯一的原内核，请人工核实', 'UNVERIFIED')
                    row = rows[0]
                else:
                    hidden = set(ignore_kernels)
                    registered = [k for k in kernels if not (isinstance(k, dict)
                                  and (k.get('id') in hidden or k.get('path') == KEEPALIVE_PATH))]
                    check(not registered, '发现未登记的内核，无法确认原会话，请人工核实', 'UNVERIFIED')
                    row = self._create_colab_kernel(path)
            else:
                row = self._create_colab_kernel(path)
            kid = identifier(row['id'])
            return dict(sessionId='colab-' + kid, kernelId=kid, status='connected', path=path,
                        identity=self.connection.identity)
        if resume:
            rows = [s for s in self._api('sessions') if s.get('path') == path]
            check(len(rows) == 1, '未找到唯一的原会话，请人工核实', 'UNVERIFIED')
            row = rows[0]
        else:
            kernel = self.python()
            row = self._api('sessions', 'POST', json={
                'path': path, 'name': path, 'type': 'notebook', 'kernel': {'name': kernel}})
        check(row['path'] == path and row['kernel']['name'] == 'python3',
              '新会话与请求不符，请人工核实', 'IDENTITY')
        return dict(sessionId=identifier(row['id']), kernelId=identifier(row['kernel']['id']),
                    status='connected', path=path, identity=self.connection.identity)

    def verify(self, session, exclusive=False):
        check(session['identity'] == self.connection.identity, '连接目标已变化', 'IDENTITY')
        sid, kid = identifier(session['sessionId']), identifier(session['kernelId'])
        if self.colab:
            row = self._api('kernels/' + kid)
            check(isinstance(row, dict) and row.get('id') == kid
                  and row.get('name', 'python3') == 'python3', '原内核已变化，请人工核实', 'IDENTITY')
            return row
        row = self._api('sessions/' + sid)
        check(row['id'] == sid and row['path'] == session['path'] and row['kernel']['id'] == kid
              and row['kernel']['name'] == 'python3', '原会话已变更，请人工核实', 'IDENTITY')
        kernel = self._api('kernels/' + kid)
        check(kernel['id'] == kid and kernel['name'] == 'python3', '原内核已变化', 'IDENTITY')
        if exclusive:
            linked = [s['id'] for s in self._api('sessions') if s['kernel']['id'] == kid]
            check(linked == [sid], '无法确认内核独占，操作已阻止', 'BUSY')
        return kernel

    def ready(self, session, task, reconnect=False):
        kernel = self.verify(session, exclusive=True)
        if self.colab:
            # Colab's runtime proxy can keep "connections": 1 after a channel closes;
            # each plugin session owns a unique kernel id, so rely on execution_state.
            if reconnect or kernel.get('execution_state') == 'starting':
                from websockets.exceptions import WebSocketException
                try:
                    with self.channel(session, str(uuid4())):
                        for _ in range(20):
                            task.check_open()
                            kernel = self.verify(session, exclusive=True)
                            if kernel.get('execution_state') != 'starting':
                                break
                            task.wait(0.5)
                except (OSError, WebSocketException):
                    raise CloudError('NETWORK', '连接 Colab 内核通道失败，请重试或对账') from None
            if 'execution_state' in kernel:
                check(kernel.get('execution_state') == 'idle', '新内核未就绪，请对账', 'UNVERIFIED')
            return
        check(kernel.get('connections') == 0, '该内核正在使用中', 'BUSY')
        if reconnect or kernel.get('execution_state') == 'starting':
            # Jupyter Server completes kernel_info negotiation on the first channel.
            # Do not send an empty execute_request or leave an idle socket running.
            with self.channel(session, str(uuid4())):
                for _ in range(20):
                    task.check_open()
                    kernel = self.verify(session, exclusive=True)
                    if kernel.get('execution_state') != 'starting':
                        break
                    task.wait(0.5)
        check(kernel.get('execution_state') == 'idle', '新内核未就绪，请对账', 'UNVERIFIED')

    def disconnect(self, session, verify_only=False):
        kid = identifier(session['kernelId'])
        if self.colab:
            try:
                kernel = self.verify(session, exclusive=True)
                if 'execution_state' in kernel:
                    check(kernel.get('execution_state') in ('idle', 'starting'),
                          '内核未空闲，不关闭会话', 'BUSY')
                self._api('kernels/' + kid, 'DELETE')
            except HttpError as exc:
                if exc.status != 404:
                    raise
            kernels = self._api('kernels')
            check(isinstance(kernels, list)
                  and not any(isinstance(k, dict) and k.get('id') == kid for k in kernels),
                  '内核关闭待回查', 'UNVERIFIED')
            return
        try:
            kernel = self.verify(session, exclusive=True)
            check(kernel.get('connections') == 0 and kernel.get('execution_state') == 'idle',
                  '内核还有连接或未空闲，不关闭会话', 'BUSY')
            check(not verify_only, '原会话仍存在，未重复删除', 'UNVERIFIED')
            self._api('sessions/' + session['sessionId'], 'DELETE')
        except HttpError as exc:
            if exc.status != 404:
                raise
        check(not any(s['id'] == session['sessionId'] for s in self._api('sessions'))
              and not any(k['id'] == session['kernelId'] for k in self._api('kernels')),
              '会话或内核关闭待回查', 'UNVERIFIED')

    def vacant(self):
        if self.colab:
            kernels = self._api('kernels')
            check(kernels == [], '实例仍有内核占用或无法确认空闲，请人工核实', 'BUSY')
            return
        # No reliable occupancy evidence means no automatic release.
        for endpoint in ('sessions', 'kernels', 'terminals'):
            check(self._api(endpoint) == [], '实例仍有占用或无法确认空闲，请人工核实', 'BUSY')

    def keepalive(self, kernel_id='', on_created=None):
        """Run a tiny silent execution so Colab's idle policy sees kernel activity.

        Uses a hidden kernel; recreates it if the runtime restarted its kernels.
        Never touches user session kernels.
        """
        kid = ''
        if kernel_id:
            kid = identifier(kernel_id)
            try:
                row = self._api('kernels/' + kid)
                if not (isinstance(row, dict) and row.get('id') == kid
                        and row.get('name', 'python3') == 'python3'):
                    kid = ''
            except HttpError as exc:
                if exc.status != 404:
                    raise
                kid = ''
        if not kid:
            row = self._create_colab_kernel(KEEPALIVE_PATH)
            kid = identifier(row['id'])
            if on_created:
                on_created(kid)
        from websockets.exceptions import WebSocketException
        session = {'kernelId': kid}
        channel_id, msg_id = str(uuid4()), str(uuid4())
        reply, idle = None, False
        deadline = time.monotonic() + 30
        try:
            with self.channel(session, channel_id) as ws:
                ws.send(_message('pass', channel_id, msg_id))
                while not (reply and idle):
                    if time.monotonic() > deadline:
                        raise CloudError('NETWORK', '保活心跳等待内核回执超时')
                    try:
                        raw = ws.recv(timeout=0.5)
                    except TimeoutError:
                        continue
                    if not isinstance(raw, str):
                        continue
                    msg = json.loads(raw)
                    if msg.get('parent_header', {}).get('msg_id') != msg_id:
                        continue
                    header = msg.get('header') or {}
                    content = msg.get('content') or {}
                    kind = header.get('msg_type')
                    if kind == 'status' and msg.get('channel') == 'iopub':
                        if content.get('execution_state') == 'idle':
                            idle = True
                    elif kind == 'execute_reply' and msg.get('channel') == 'shell':
                        reply = content.get('status')
        except (OSError, WebSocketException):
            raise CloudError('NETWORK', '保活心跳连接中断，请稍后重试') from None
        check(reply == 'ok', '保活心跳未收到成功回执', 'PROTOCOL')
        return kid

    def cleanup_keepalive(self, saved_kernel=''):
        """Delete hidden keepalive kernels before verifying an instance is vacant."""
        if isinstance(saved_kernel, str):
            saved = {saved_kernel} if saved_kernel else set()
        else:
            saved = {item for item in saved_kernel if isinstance(item, str) and item}
        kernels = self._api('kernels')
        check(isinstance(kernels, list), '内核清单无效，请人工核实', 'PROTOCOL')
        ours = [k for k in kernels if isinstance(k, dict)
                and (k.get('id') in saved or k.get('path') == KEEPALIVE_PATH)]
        for row in ours:
            kid = row.get('id')
            if isinstance(kid, str) and kid:
                try:
                    self._api('kernels/' + identifier(kid), 'DELETE')
                except HttpError as exc:
                    if exc.status != 404:
                        raise
        kernels = self._api('kernels')
        check(isinstance(kernels, list) and not any(
            isinstance(k, dict) and (k.get('path') == KEEPALIVE_PATH
                                     or k.get('id') in saved)
            for k in kernels), '保活内核关闭待回查', 'UNVERIFIED')

    def interrupt(self, session):
        kernel = self.verify(session, exclusive=True)
        if self.colab:
            if 'execution_state' in kernel:
                check(kernel.get('execution_state') == 'busy', '无法核实内核活动，未中断', 'BUSY')
            self._api('kernels/' + identifier(session['kernelId']) + '/interrupt', 'POST')
            return
        check(kernel.get('connections') == 1 and kernel.get('execution_state') == 'busy',
              '无法核实独占内核活动，未中断', 'BUSY')
        self._api('kernels/' + session['kernelId'] + '/interrupt', 'POST')

    def channel(self, session, channel_id):
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import connect
        address = self.connection.url.replace('http', 'ws', 1)
        address += '/api/kernels/' + identifier(session['kernelId']) + '/channels'
        params = {'session_id': channel_id}
        if self.colab:
            params['token'] = self.connection.token
            params['colab-runtime-proxy-token'] = self.connection.token
        last = None
        for attempt in range(5):
            try:
                return connect(address + '?' + urlencode(params), additional_headers=self.connection.headers,
                               proxy=None, ping_interval=None, open_timeout=8, close_timeout=1,
                               max_size=4 << 20,
                               logger=logging.Logger('flow.kernel', level=logging.CRITICAL + 1))
            except (OSError, WebSocketException, TimeoutError) as exc:
                last = exc
                if attempt == 4:
                    raise
                time.sleep(0.5 * (attempt + 1))
        raise last


def _message(code, channel_id, message_id, silent=False):
    return json.dumps({
        'header': {'msg_id': message_id, 'session': channel_id, 'username': 'flow',
                   'msg_type': 'execute_request', 'version': '5.3',
                   'date': datetime.now(timezone.utc).isoformat()},
        'channel': 'shell', 'parent_header': {}, 'metadata': {}, 'buffers': [],
        'content': {'code': code, 'silent': silent, 'store_history': False,
                    'user_expressions': {}, 'allow_stdin': False, 'stop_on_error': True}})


def hidden_session(connection, kernel_id, keep_id=''):
    kid = identifier(kernel_id)
    return dict(sessionId='keep-' + kid, kernelId=kid, path='flow-keepalive.ipynb',
                identity=connection.identity, status='connected', keepalive=True)


def run_code(api, session, code, *, stop, timeout=60, reconnect=None):
    """Run plugin-internal code in the hidden keep-alive kernel (no UI job)."""
    from websockets.exceptions import WebSocketException
    check(isinstance(code, str) and code, '内核代码为空')
    deadline = time.monotonic() + timeout
    channel_id = str(uuid4())
    msg_id = str(uuid4())
    try:
        api.verify(session)
        with api.channel(session, channel_id) as ws:
            ws.send(_message(code, channel_id, msg_id))
            reply, idle, error = None, False, ''
            outputs = []
            while not (reply is not None and idle):
                if stop is not None and stop.is_set():
                    try:
                        api.interrupt(session)
                    except Exception:
                        pass
                    raise CloudError('CLOSED', '已停止')
                if time.monotonic() > deadline:
                    raise CloudError('TIMEOUT', '内核维护操作超时')
                if api.connection.expiring() and reconnect is not None:
                    conn = reconnect()
                    api = Jupyter(conn)
                    session = dict(session, identity=conn.identity)
                    api.verify(session)
                try:
                    raw = ws.recv(timeout=0.5)
                except TimeoutError:
                    continue
                if not isinstance(raw, str):
                    continue
                msg = json.loads(raw)
                if msg.get('parent_header', {}).get('msg_id') != msg_id:
                    continue
                kind = msg.get('header', {}).get('msg_type')
                content = msg.get('content') or {}
                if msg.get('channel') == 'iopub':
                    if kind == 'stream':
                        outputs.append(str(content.get('text', '')))
                    elif kind in ('execute_result', 'display_data'):
                        text = (content.get('data') or {}).get('text/plain')
                        if isinstance(text, str):
                            outputs.append(text)
                    elif kind == 'error':
                        error = (str(content.get('ename', '')) + ': ' + str(content.get('evalue', ''))).strip()
                    elif kind == 'status' and content.get('execution_state') == 'idle':
                        idle = True
                elif msg.get('channel') == 'shell' and kind == 'execute_reply':
                    reply = content.get('status')
                    check(reply in ('ok', 'error', 'aborted', 'abort'), '内核回执无效', 'PROTOCOL')
            text = ''.join(outputs)
            if len(text) > 4 << 20:
                text = text[:4 << 20]
            if reply != 'ok' and not error:
                error = '内核执行未成功'
            return dict(reply=reply, text=text, error=error)
    except (OSError, WebSocketException):
        raise CloudError('NETWORK', '内核通道连接中断') from None


def execute(task, session, connect, code):
    """Reattach only to the original channel. Idle alone is not proof of success."""
    from websockets.exceptions import WebSocketException
    job = task.job
    sent = job.get('submitted', False)
    check(sent or code, '原任务未留下派发回执，拒绝重放', 'UNVERIFIED')
    msg_id = job.get('msgId') or str(uuid4())
    channel_id = job.get('channelId') or str(uuid4())
    reply, idle = job.get('reply'), job.get('idle', False)
    interrupted = job.get('interrupted', False)
    cancel_deadline = None
    for attempt in range(4):
        if attempt:
            task.wait(2 ** (attempt - 1))
        try:
            api = Jupyter(connect())
            kernel = api.verify(session, exclusive=True)
            if not sent:
                if api.colab:
                    if 'execution_state' in kernel:
                        check(kernel.get('execution_state') == 'idle',
                              '内核还未就绪，请稍后重试', 'BUSY')
                else:
                    check(kernel.get('connections') == 0 and kernel.get('execution_state') == 'idle',
                          '内核还未就绪或有其他连接，请稍后重试', 'BUSY')
            elif not api.colab and kernel.get('connections', 0) > 0:
                raise CloudError('BUSY', '原内核有其他连接，已暂停')
            with api.channel(session, channel_id) as ws:
                if not sent:
                    kernel = api.verify(session, exclusive=True)
                    if api.colab:
                        if 'execution_state' in kernel:
                            check(kernel.get('execution_state') == 'idle',
                                  '内核尚未空闲，不派发代码', 'BUSY')
                    else:
                        check(kernel.get('connections') == 1 and kernel.get('execution_state') == 'idle',
                              '内核已被占用，不派发代码', 'BUSY')
                    task.dispatch(msgId=msg_id, channelId=channel_id)
                    sent = True
                    ws.send(_message(code, channel_id, msg_id))
                busy = False  # Never interrupt based on activity from a prior connection.
                last_event = time.monotonic()
                while not (reply and idle):
                    task.check_open()
                    if task.cancelled() or task.expired():
                        cancel_deadline = cancel_deadline or time.monotonic() + 10
                        if not interrupted and busy and not idle and not reply:
                            task.patch(interrupted=True)
                            interrupted = True
                            api.interrupt(session)
                        check(time.monotonic() < cancel_deadline, '中断结果待核实', 'UNVERIFIED')
                    if api.connection.expiring():
                        api = Jupyter(connect())
                        check(not api.connection.expiring(), '无法刷新连接凭据', 'EXPIRED')
                        api.verify(session)
                    try:
                        raw = ws.recv(timeout=0.5)
                    except TimeoutError:
                        if time.monotonic() - last_event > 30:
                            current = api.verify(session)
                            check(current.get('execution_state') == 'busy' and not idle,
                                  '连接恢复后缺少原执行回执，不重放代码', 'UNVERIFIED')
                            task.patch(message='原内核仍在执行，等待匹配的回执')
                            last_event = time.monotonic()
                        continue
                    if not isinstance(raw, str):
                        continue  # Binary display payloads are not execution receipts.
                    msg = json.loads(raw)
                    if msg.get('parent_header', {}).get('msg_id') != msg_id:
                        continue
                    kind, content = msg['header']['msg_type'], msg['content']
                    if msg['channel'] == 'iopub':
                        task.output.collect(kind, content)
                    if kind == 'status' and msg['channel'] == 'iopub':
                        state = content['execution_state']
                        if state == 'busy':
                            busy = True
                            task.patch(message='已确认内核开始执行')
                        elif state == 'idle':
                            idle = True
                            task.patch(idle=True)
                    elif kind == 'execute_reply' and msg['channel'] == 'shell':
                        reply = content['status']
                        check(reply in ('ok', 'error', 'aborted', 'abort'), '内核回执无效', 'PROTOCOL')
                        task.patch(reply=reply)
                if reply == 'ok':
                    return 'succeeded', '收到匹配的 execute_reply 和 idle，内核执行成功'
                if interrupted:
                    return 'cancelled', '本次内核执行已中断并回到空闲'
                return 'failed', '内核返回执行错误，请在目标设备检查代码'
        except (OSError, WebSocketException, CloudError) as exc:
            if isinstance(exc, CloudError) and exc.code not in ('NETWORK', 'HTTP_401', 'EXPIRED'):
                raise
            if not sent or attempt == 3:
                raise CloudError('NETWORK', '内核连接中断，未重发代码') from None
            task.patch(message='连接中断，正在恢复原内核通道，不重发代码')
