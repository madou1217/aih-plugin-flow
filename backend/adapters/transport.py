"""Backend-only transports. Never return upstream errors, headers or URLs to the view."""

import hashlib
import json
import re
import time
from contextlib import contextmanager
from importlib.util import find_spec


class CloudError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class HttpError(CloudError):
    def __init__(self, status):
        self.status = status
        hint = {401: '请重新授权', 403: '请核对权限与配额', 404: '目标不存在，请核实',
                429: '已限流，请稍后核实'}.get(status, '请核实远端状态')
        super().__init__(f'HTTP_{status}', f'目标返回 HTTP {status}，{hint}')


def check(condition, message, code='INVALID_ARGUMENT'):
    if not condition:
        raise CloudError(code, message)


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def identifier(value):
    check(isinstance(value, str) and len(value) <= 256 and '..' not in value
          and re.fullmatch(r'[A-Za-z0-9_.~-]{1,256}', value), '标识无效')
    return value


def installed(name):
    try:
        return find_spec(name) is not None
    except (ImportError, ValueError):
        return False


@contextmanager
def http():
    try:
        import requests
    except ImportError:
        raise CloudError('DEPENDENCY', '请在目标设备安装 adapters/requirements.txt') from None
    with requests.Session() as session:
        # No netrc, ambient proxies, cookies from the browser or implicit retries.
        session.trust_env = False
        try:
            yield session
        except requests.RequestException:
            raise CloudError('NETWORK', '目标不可达或连接中断，请对账后处理') from None


def receive(session, method, url, *, limit=4 << 20, binary=False, timeout=(4, 12), xssi=False,
            retries=None, **kwargs):
    if retries is None:
        attempts = 5 if str(method).upper() in ('GET', 'HEAD', 'PUT', 'DELETE') else 1
    else:
        attempts = max(1, int(retries))
    result = None
    for attempt in range(attempts):
        try:
            with session.request(method, url, allow_redirects=False, timeout=timeout,
                                 stream=True, **kwargs) as response:
                if not 200 <= response.status_code < 300:
                    raise HttpError(response.status_code)
                data = bytearray()
                for chunk in response.iter_content(65536):
                    check(len(data) + len(chunk) <= limit, '响应超过上限', 'RESPONSE_SIZE')
                    data.extend(chunk)
        except CloudError:
            raise
        except Exception:
            if attempt + 1 >= attempts:
                raise
            time.sleep(0.5 * (attempt + 1))
            continue
        if binary:
            return bytes(data)
        try:
            text = data.decode('utf-8')
            if xssi and text.startswith(")]}'\n"):
                text = text[5:]
            result = json.loads(text) if text.strip() else {}
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise CloudError('PROTOCOL', '目标未返回有效的 JSON') from None
        check(isinstance(result, (dict, list)), '目标响应格式错误', 'PROTOCOL')
        return result
    raise CloudError('NETWORK', '目标不可达或连接中断，请对账后处理')
