"""Google OAuth using the public google-colab-cli OAuth client (allowed for Colab API).

The public OAuth client id and public installed-app secret are the same values
shipped in googlecolab/google-colab-cli (Apache-2.0).  No Google Cloud project,
Colab API enablement or user-created OAuth client is needed; eligibility is
determined by the authorized Google account's Colab subscription.
"""

import base64
import hashlib
import hmac
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from . import vault
from .transport import CloudError, HttpError, check, digest, http, receive

GOOGLE = 'https://oauth2.googleapis.com/'
# Bundled public OAuth client from googlecolab/google-colab-cli (oauth_config.json).
CLIENT_ID = '764086051850-6qr4p6gpi6hn506pt8ejuq83di341hur.apps.googleusercontent.com'
CLIENT_SECRET = 'd-FL95Q19q7MQmFpd7hHD0Ty'
COLAB_SCOPE = 'https://www.googleapis.com/auth/colaboratory'
# Same public scopes as google-colab-cli (auth.PUBLIC_SCOPES).
SCOPES = (
    'openid',
    'https://www.googleapis.com/auth/userinfo.profile',
    'https://www.googleapis.com/auth/userinfo.email',
    'https://www.googleapis.com/auth/cloud-platform',
    COLAB_SCOPE,
    'https://www.googleapis.com/auth/drive.file',
)


def _browser(url):
    if sys.platform == 'win32':
        os.startfile(url)
    else:
        app = '/usr/bin/open' if sys.platform == 'darwin' else '/usr/bin/xdg-open'
        subprocess.run([app, url], check=True, timeout=8, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class _Loopback(HTTPServer):
    # Never let stdlib error logging include a callback path or code.
    allow_reuse_address = False
    timeout = 0.4

    def handle_error(self, *args):
        pass


class _Callback(BaseHTTPRequestHandler):
    timeout = 2

    def log_message(self, *args):
        pass

    def do_GET(self):
        target = urlsplit(self.path)
        args = parse_qs(target.query, max_num_fields=24)
        hosts = self.headers.get_all('Host') or []
        ok = (self.client_address[0] == '127.0.0.1' and
              len(hosts) == 1 and hosts[0] in self.server.allowed_hosts and
              not target.scheme and not target.netloc and target.path == '/' and
              len(args.get('state', [])) == 1 and
              hmac.compare_digest(args['state'][0].encode(), self.server.state) and
              time.monotonic() < self.server.deadline)
        if ok:
            self.server.code = (args['code'][0] if len(args.get('code', [])) == 1
                                and 'error' not in args else '')
        self.send_response(200 if ok else 400)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.end_headers()
        self.wfile.write(b'Return to Flow to check authorization.' if ok else b'Invalid callback.')


def _grant(cancelled):
    state, nonce, verifier = (secrets.token_urlsafe(48) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    with _Loopback(('127.0.0.1', 0), _Callback) as server:
        server.host = f'localhost:{server.server_port}'
        server.allowed_hosts = {server.host, f'127.0.0.1:{server.server_port}'}
        server.state = state.encode()
        server.deadline = time.monotonic() + 180
        server.code = None
        redirect = 'http://' + server.host + '/'
        query = urlencode(dict(client_id=CLIENT_ID, redirect_uri=redirect, response_type='code',
                               scope=' '.join(SCOPES), access_type='offline',
                               state=state, nonce=nonce, prompt='select_account consent',
                               code_challenge=challenge.rstrip(b'='), code_challenge_method='S256'))
        try:
            _browser('https://accounts.google.com/o/oauth2/v2/auth?' + query)
        except (OSError, subprocess.SubprocessError):
            raise CloudError('DESKTOP', '请在目标设备打开桌面浏览器授权') from None
        while server.code is None and not cancelled():
            check(time.monotonic() < server.deadline, '授权回调超时，请在目标设备重新授权', 'TIMEOUT')
            server.handle_request()
        check(not cancelled() and server.code, '授权已取消或被拒绝', 'DENIED')
        return nonce, dict(code=server.code, code_verifier=verifier, redirect_uri=redirect,
                           grant_type='authorization_code')


class OAuth:
    def __init__(self, namespace):
        self.client = CLIENT_ID
        self.client_digest = digest(self.client)
        self.namespace = namespace
        self._lock = threading.Lock()
        self._access = None

    def _key(self, account):
        check(account.get('client') == self.client_digest,
              'OAuth 客户端已更换，请撤销旧账号后重新授权', 'IDENTITY')
        return 'refresh:' + self.namespace + ':' + account['id'] + ':' + account['grant']

    def _exchange(self, data, nonce=None):
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.id_token import verify_oauth2_token
        except ImportError:
            raise CloudError('DEPENDENCY', '请安装 google-auth[requests]') from None
        for attempt in range(5):
            try:
                with http() as session:
                    try:
                        result = receive(session, 'POST', GOOGLE + 'token', data={
                            'client_id': self.client, 'client_secret': CLIENT_SECRET, **data})
                    except HttpError as exc:
                        if exc.status in (400, 401):
                            raise CloudError('REAUTHORIZE', '授权失效，请在目标设备重新授权') from None
                        raise
                    # Never treat an access token or an unverified JWT as account identity.
                    identity = None
                    email = ''
                    if nonce or 'id_token' in result:
                        try:
                            request = Request(session=session)

                            def certificates(url, **kwargs):
                                try:
                                    return request(url, timeout=8, allow_redirects=False, **kwargs)
                                except Exception:
                                    raise CloudError('NETWORK', '无法校验 Google 身份证书，请稍后重试') from None

                            claims = verify_oauth2_token(result['id_token'], certificates, self.client)
                            if nonce:
                                check(hmac.compare_digest(claims['nonce'], nonce), '授权校验失败')
                            check(claims['sub'], '缺少身份')
                            identity = digest([self.client, claims['sub']])[:32]
                            raw_email = claims.get('email', '')
                            if (isinstance(raw_email, str) and len(raw_email) <= 254
                                    and re.fullmatch(r'[^@\s]+@[^@\s]+', raw_email)):
                                email = raw_email
                        except CloudError:
                            raise
                        except Exception:
                            raise CloudError('IDENTITY', 'Google 身份校验失败，请重新授权') from None
                if nonce:
                    scopes = set(result.get('scope', '').split())
                    check(COLAB_SCOPE in scopes, '授权范围不含 Colab 权限，请重新授权并同意所请求的范围', 'SCOPE')
                check(result.get('access_token') and int(result.get('expires_in', 0)) > 60,
                      '授权响应无效', 'REAUTHORIZE')
                return result, identity, email
            except CloudError as exc:
                if exc.code != 'NETWORK' or attempt == 4:
                    raise
                time.sleep(0.5 * (attempt + 1))

    def authorize(self, accounts, cancelled):
        nonce, data = _grant(cancelled)
        result, identity, email = self._exchange(data, nonce)
        check(identity, '缺少 Google 账号身份', 'IDENTITY')
        check(result.get('refresh_token'), '缺少离线授权，请重新授权', 'REAUTHORIZE')
        account = dict(id=identity, scope='full', client=self.client_digest,
                       grant=secrets.token_hex(12))
        if email:
            account['email'] = email
        with self._lock:
            check(not cancelled(), '授权已取消', 'DENIED')
            vault.save(self._key(account), result['refresh_token'])
            self._remember(account, result)
        return account

    def _remember(self, account, result):
        self._access = (account['grant'], result['access_token'],
                        time.monotonic() + int(result['expires_in']) - 60)

    def token(self, account, force=False):
        with self._lock:
            key = self._key(account)
            if (not force and self._access and self._access[0] == account['grant']
                    and self._access[2] > time.monotonic()):
                return self._access[1]
            result, identity, _ = self._exchange(dict(
                grant_type='refresh_token', refresh_token=vault.secret(key)))
            check(not identity or identity == account['id'], '账号不匹配，任务暂停', 'IDENTITY')
            if result.get('refresh_token'):
                vault.save(key, result['refresh_token'])
            self._remember(account, result)
            return self._access[1]

    def discard(self, account):
        vault.forget(self._key(account))

    def revoke(self, account):
        with self._lock:
            self._access = None
            key = self._key(account)
            with http() as session:
                receive(session, 'POST', GOOGLE + 'revoke', data={'token': vault.secret(key)}, binary=True)
            vault.forget(key)
