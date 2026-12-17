"""Local-only desktop OAuth client wizard. Secrets never cross the host bridge."""
import hmac
import html
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from adapters import vault
from adapters.transport import CloudError, check, digest

CLIENT_ID = re.compile(r'[a-zA-Z0-9-]+\.apps\.googleusercontent\.com')
AUTH_URI = 'https://accounts.google.com/o/oauth2/auth'
TOKEN_URI = 'https://oauth2.googleapis.com/token'
MAX_BODY = 32 * 1024
LIFETIME = 180
PENDING = '等待在目标设备浏览器导入桌面应用客户端 JSON'
CONFIGURED = '桌面客户端已配置，可以继续授权 Google 账号'
UNCONFIGURED = '尚未配置 Google 桌面 OAuth 客户端'


def valid_client_id(value):
    return isinstance(value, str) and len(value) <= 256 and CLIENT_ID.fullmatch(value) is not None


def bootstrap(db):
    """Load only the saved non-sensitive client id, unless the environment is managed."""
    env = os.environ
    managed = bool(env.get('FLOW_COLAB_CLIENT_ID') or env.get('FLOW_COLAB_DESKTOP') == '1')
    if not managed:
        saved = db.get('desktopClient')
        if valid_client_id(saved):
            env['FLOW_COLAB_DESKTOP'] = '1'
            env['FLOW_COLAB_CLIENT_ID'] = saved
    return managed


def parse_client(obj):
    check(isinstance(obj, dict) and set(obj) == {'installed'} and isinstance(obj['installed'], dict),
          '请选择 Google Cloud 下载的桌面应用 OAuth 客户端 JSON（仅含 installed）', 'CLIENT')
    app = obj['installed']
    client_id, secret = app.get('client_id'), app.get('client_secret')
    check(valid_client_id(client_id), '客户端 JSON 的 client_id 无效，请确认类型为桌面应用', 'CLIENT')
    check(isinstance(secret, str) and 8 <= len(secret) <= 256
          and all(c.isprintable() and not c.isspace() for c in secret),
          '客户端 JSON 的 client_secret 无效', 'CLIENT')
    check(app.get('auth_uri') == AUTH_URI and app.get('token_uri') == TOKEN_URI,
          '客户端 JSON 的授权或令牌地址不是官方地址', 'CLIENT')
    uris = app.get('redirect_uris', [])
    check(isinstance(uris, list) and len(uris) <= 16
          and all(isinstance(item, str) and 1 <= len(item) <= 512 for item in uris),
          '客户端 JSON 的 redirect_uris 无效', 'CLIENT')
    return client_id, secret


def open_browser(url):
    if sys.platform == 'win32':
        os.startfile(url)
        return
    opener = '/usr/bin/open' if sys.platform == 'darwin' else '/usr/bin/xdg-open'
    subprocess.run([opener, url], check=True, timeout=8, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="flow-setup-nonce" content="{nonce}">
<meta name="referrer" content="no-referrer">
<title>Flow · 配置 Google 桌面客户端</title>
<link rel="stylesheet" href="/setup.css?{query}"></head>
<body><main>
<h1>配置 Google 桌面 OAuth 客户端</h1>
<p>此页面仅绑定本机回环地址，短时有效，只用于把 Google Cloud 的<b>桌面应用</b> OAuth 客户端 JSON 导入目标设备。不授权 Colab，也不申请任何实例。</p>
<ol>
<li>在 Google Cloud 项目启用 Colab API，创建类型为「桌面应用」的 OAuth 客户端并下载 JSON。</li>
<li>在下面选择该 JSON 文件。仅 <code>installed</code> 客户端可用，授权和令牌地址必须是 Google 官方地址。</li>
<li>客户端密钥写入目标系统的安全库；插件私有状态只保存非敏感 client_id。文件内容不会发送到网络或显示在 Flow 页面。</li>
</ol>
<p><input id="client-file" type="file" accept=".json,application/json"></p>
<p><button id="import" type="button">导入客户端 JSON</button></p>
<p id="status" role="status" aria-live="polite">尚未导入。</p>
<p class="hint">完成后关闭此页面，返回 Flow 插件的 Colab 面板继续授权账号。</p>
</main><script src="/setup.js?{query}" defer></script></body></html>
"""

SCRIPT = r"""(() => {
  'use strict';
  const state = new URLSearchParams(location.search).get('state') || '';
  const meta = document.querySelector('meta[name="flow-setup-nonce"]');
  const nonce = meta ? meta.content : '';
  const input = document.getElementById('client-file');
  const button = document.getElementById('import');
  const status = document.getElementById('status');
  function show(text) { status.textContent = text; }
  button.addEventListener('click', async () => {
    const file = input.files && input.files[0];
    if (!file) { show('请先选择桌面应用 OAuth 客户端 JSON 文件。'); return; }
    if (file.size < 1 || file.size > 32768) { show('文件为空或超过 32 KiB，请确认选择的是客户端 JSON。'); return; }
    let parsed;
    try { parsed = JSON.parse(await file.text()); } catch (error) { show('文件不是有效 JSON。'); return; }
    button.disabled = true;
    show('正在保存客户端配置…');
    try {
      const response = await fetch('/import?' + new URLSearchParams({state}).toString(), {
        method: 'POST', cache: 'no-store', credentials: 'omit', redirect: 'error',
        headers: {'Content-Type': 'application/json', 'X-Flow-Setup': nonce},
        body: JSON.stringify({client: parsed})
      });
      let data = null;
      try { data = await response.json(); } catch (error) { data = null; }
      if (!response.ok || !data || data.ok !== true) {
        show(data && typeof data.message === 'string' ? data.message : '导入未完成，请检查文件后重试。');
        button.disabled = false;
        return;
      }
      show(typeof data.message === 'string' ? data.message : '已保存客户端配置。');
    } catch (error) {
      show('无法连接本机配置页，请在目标设备重新打开配置向导。');
      button.disabled = false;
    }
  });
})();
"""

STYLE = """*{box-sizing:border-box}
body{margin:0;background:#f4f7f9;color:#172f39;font:15px/1.65 -apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif}
main{max-width:680px;margin:6vh auto;padding:28px 30px;background:#fff;border:1px solid #dce4e8;border-radius:14px;box-shadow:0 8px 28px #24455b12}
h1{margin:0 0 14px;font-size:21px;letter-spacing:-.02em}
p{margin:10px 0}
ol{padding-left:20px}
li{margin:8px 0}
code{font-family:ui-monospace,Consolas,monospace;background:#eef3f5;padding:1px 5px;border-radius:4px}
input[type=file]{max-width:100%;font:inherit}
button{font:inherit;font-weight:600;padding:8px 16px;border:0;border-radius:8px;background:#00786c;color:#fff;cursor:pointer}
button:disabled{opacity:.5;cursor:not-allowed}
#status{margin-top:16px;padding:10px 12px;border-radius:8px;background:#eef3f5;overflow-wrap:anywhere}
.hint{color:#5c707b;font-size:13px}
@media (prefers-color-scheme:dark){body{background:#10191e;color:#e5f0f1}main{background:#18252c;border-color:#344850}code,#status{background:#22343d}button{background:#64e0c2;color:#0a322a}.hint{color:#9cb3bc}}
@media (max-width:520px){main{margin:0;padding:20px 16px;border-radius:0;border:0;min-height:100vh}}
"""


class _Server(HTTPServer):
    allow_reuse_address = False
    timeout = 0.25

    def handle_error(self, request, client_address):
        pass


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'
    timeout = 3

    def log_message(self, *args):
        pass

    def _host(self):
        return '127.0.0.1:' + str(self.server.server_port)

    def _origin_ok(self):
        hosts = self.headers.get_all('Host') or []
        if hosts != [self._host()]:
            return False
        origins = self.headers.get_all('Origin')
        if origins is not None and origins != ['http://' + self._host()]:
            return False
        return True

    def _state_ok(self, target):
        try:
            query = parse_qs(target.query, max_num_fields=8, strict_parsing=True)
        except ValueError:
            return False
        states = query.get('state', [])
        return (set(query) == {'state'} and len(states) == 1
                and hmac.compare_digest(states[0].encode(), self.server.state))

    def _send(self, status, kind, body, extra=None):
        data = body if isinstance(body, bytes) else body.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy',
                         "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                         "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        if extra:
            self.send_header(*extra)
        self.end_headers()
        self.wfile.write(data)

    def _plain(self, status, text, extra=None):
        self._send(status, 'text/plain; charset=utf-8', text, extra)

    def do_GET(self):
        if self.client_address[0] != '127.0.0.1' or not self._origin_ok():
            return self._plain(403, 'Forbidden.')
        target = urlsplit(self.path)
        if target.scheme or target.netloc or target.fragment or not self._state_ok(target):
            return self._plain(404, 'Not found.')
        query = target.query
        if target.path == '/':
            page = PAGE.format(nonce=html.escape(self.server.nonce), query=html.escape(query))
            return self._send(200, 'text/html; charset=utf-8', page)
        if target.path == '/setup.js':
            return self._send(200, 'application/javascript; charset=utf-8', SCRIPT)
        if target.path == '/setup.css':
            return self._send(200, 'text/css; charset=utf-8', STYLE)
        return self._plain(404, 'Not found.')

    def do_POST(self):
        if self.client_address[0] != '127.0.0.1' or not self._origin_ok():
            return self._plain(403, 'Forbidden.')
        target = urlsplit(self.path)
        if target.scheme or target.netloc or target.fragment or target.path != '/import' or not self._state_ok(target):
            return self._plain(404, 'Not found.')
        nonces = self.headers.get_all('X-Flow-Setup') or []
        if len(nonces) != 1 or not hmac.compare_digest(nonces[0].encode(), self.server.nonce.encode()):
            return self._plain(403, 'Forbidden.')
        if self.headers.get('Transfer-Encoding') or self.headers.get_content_type() != 'application/json':
            return self._plain(415, 'Unsupported request.')
        lengths = self.headers.get_all('Content-Length') or []
        if len(lengths) != 1 or not lengths[0].isdigit():
            return self._plain(400, 'Invalid request.')
        length = int(lengths[0])
        if length < 1 or length > MAX_BODY:
            return self._plain(413, 'Request too large.')
        try:
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError
            envelope = json.loads(body.decode('utf-8'))
            check(isinstance(envelope, dict) and set(envelope) == {'client'}, '请求内容无效', 'CLIENT')
            message = self.server.accept(envelope['client'])
            self.server.done = True
        except CloudError as exc:
            return self._json(400, dict(ok=False, message=str(exc)))
        except (ValueError, UnicodeDecodeError, RecursionError):
            return self._json(400, dict(ok=False, message='请求内容无效'))
        except Exception:
            return self._json(500, dict(ok=False, message='配置未保存，请重试'))
        return self._json(200, dict(ok=True, message=message))

    def _json(self, status, value):
        self._send(status, 'application/json; charset=utf-8', json.dumps(value, ensure_ascii=False))

    def do_HEAD(self):
        self._plain(405, 'Method not allowed.', ('Allow', 'GET, POST'))

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD


class Desktop:
    """One published instance owns the setup state and its short-lived loopback server."""

    def __init__(self, cloud, managed):
        self.cloud = cloud
        self.db = cloud.db
        self.managed = managed
        self._lock = threading.Lock()
        self._pending = False
        self._message = ''

    def status(self):
        with self._lock:
            pending, message = self._pending, self._message
        oauth = self.cloud.oauth
        configured = False
        if oauth.desktop and oauth.configured:
            try:
                configured = bool(vault.lookup('desktop:' + oauth.client))
            except CloudError:
                configured = False
        if self.managed:
            message = '桌面 OAuth 客户端由目标环境变量管理' if not configured else '桌面 OAuth 客户端已由目标环境变量配置'
        elif pending:
            message = PENDING
        elif configured:
            message = CONFIGURED
        else:
            message = message or UNCONFIGURED
        return dict(configured=configured, pending=pending, message=message, managed=self.managed)

    def precheck(self, cloud, active, caps):
        check(not self.managed, '桌面 OAuth 客户端由目标环境变量管理，插件内向导不可覆盖', 'DESKTOP')
        check(not any(j['remote'] for j in active), '云端任务仍在运行，请稍后再配置', 'BUSY')
        check(not any(j['action'] == 'colabSetup' for j in active), '配置向导已在进行中', 'BUSY')
        check(not caps['missing'], '目标 Python 环境缺少 ' + '、'.join(caps['missing'])
              + '，请先安装 adapters/requirements.txt', 'DEPENDENCY')

    def configure(self, task):
        cloud = self.cloud
        with self._lock:
            if self._pending:
                raise CloudError('BUSY', '配置向导已在进行中')
            self._pending = True
            self._message = ''
        server = None
        try:
            state = secrets.token_urlsafe(32)
            nonce = secrets.token_urlsafe(24)
            server = _Server(('127.0.0.1', 0), _Handler)
            server.state = state.encode()
            server.nonce = nonce
            server.done = False

            def accept(client):
                client_id, secret = parse_client(client)
                with cloud.db.mutex:
                    cloud._open()
                    rows = cloud.accounts()
                    check(not any(row.get('client') != digest(client_id) for row in rows.values()),
                          '已有授权账号使用其他客户端，请先撤销全部授权再更换客户端', 'IDENTITY')
                    check(not any(j['remote'] for j in cloud.db.jobs(active=True)),
                          '云端任务仍在运行，请稍后配置', 'BUSY')
                    existing = vault.lookup('desktop:' + client_id)
                    check(existing is None or existing == secret,
                          '系统安全库已存在不同的客户端密钥，未覆盖；请先移除原记录', 'KEYRING')
                    if existing is None:
                        vault.save('desktop:' + client_id, secret)
                    with cloud.db.transaction():
                        cloud.db.set('desktopClient', client_id)
                    os.environ['FLOW_COLAB_DESKTOP'] = '1'
                    os.environ['FLOW_COLAB_CLIENT_ID'] = client_id
                    cloud.configure_desktop(client_id)
                return '已保存到系统安全库和插件私有状态，可以返回 Flow 授权 Google 账号。'

            server.accept = accept
            port = server.server_port
            url = 'http://127.0.0.1:' + str(port) + '/?' + urlencode({'state': state})
            deadline = time.monotonic() + LIFETIME
            try:
                open_browser(url)
            except (OSError, subprocess.SubprocessError):
                with self._lock:
                    self._message = '无法在目标设备打开系统浏览器；请确认桌面会话后重试'
                return 'failed', '无法打开系统浏览器，配置未保存'
            task.patch(message='已打开目标设备本机配置页，等待导入客户端 JSON')
            while not server.done:
                task.check_open()
                if task.cancelled():
                    with self._lock:
                        self._message = '配置向导已取消，未保存新的客户端配置'
                    return 'cancelled', '配置向导已取消'
                if time.monotonic() >= deadline:
                    with self._lock:
                        self._message = '配置向导已超时，请重新打开'
                    return 'failed', '配置向导已超时，请重新打开'
                server.handle_request()
            with self._lock:
                self._message = CONFIGURED
            return 'succeeded', '已保存桌面客户端配置，可以授权 Google 账号'
        finally:
            if server is not None:
                server.server_close()
            with self._lock:
                self._pending = False
