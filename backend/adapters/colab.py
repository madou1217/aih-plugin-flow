"""Google Colab tunnel API (same session backend as google-colab-cli).

Uses colab.research.google.com/tun/m endpoints with the public google-colab-cli
OAuth client. The Public REST API (colaboratory.googleapis.com) rejects this
client with SERVICE_DISABLED/quota-project 403, so the tunnel API is the proven
subscription path for google-colab-cli.
"""

import math
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from .transport import CloudError, HttpError, check, digest, http, identifier, receive

BASE = 'https://colab.research.google.com'
TUN = '/tun/m'

ALLOWED_ACCEL = {
    'NONE': 'VARIANT_CPU',
    'T4': 'VARIANT_GPU', 'L4': 'VARIANT_GPU', 'G4': 'VARIANT_GPU',
    'A100': 'VARIANT_GPU', 'H100': 'VARIANT_GPU',
    'V5E1': 'VARIANT_TPU', 'V6E1': 'VARIANT_TPU',
}
VARIANT_PARAM = {'VARIANT_CPU': 'DEFAULT', 'VARIANT_GPU': 'GPU', 'VARIANT_TPU': 'TPU'}
VARIANT_INT = {0: 'VARIANT_CPU', 1: 'VARIANT_GPU', 2: 'VARIANT_TPU'}
SHAPE_INT = {0: 'SHAPE_STANDARD', 1: 'SHAPE_HIGHMEM'}
HIGH_MEM = {'NONE', 'T4', 'A100'}
GPU_ORDER = ('T4', 'L4', 'G4', 'A100', 'H100')
TPU_ORDER = ('V5E1', 'V6E1')
XSSI = ")]}'\n"

# Reference hardware profiles and community-measured CU/hour estimates. Google does
# not publish fixed Pro/Pro+ CU rates; actual burn rates vary by account/time and
# are shown in Colab's resource panel / ccu-info while a runtime is active.
SPEC_META = {
    ('NONE', 'SHAPE_STANDARD'): dict(ramGb=12.7, deviceGb=None, cuPerHour=0.07),
    ('NONE', 'SHAPE_HIGHMEM'): dict(ramGb=51.0, deviceGb=None, cuPerHour=0.24),
    ('T4', 'SHAPE_STANDARD'): dict(ramGb=12.7, deviceGb=15.0, cuPerHour=1.19),
    ('T4', 'SHAPE_HIGHMEM'): dict(ramGb=51.0, deviceGb=15.0, cuPerHour=1.41),
    ('L4', 'SHAPE_STANDARD'): dict(ramGb=53.0, deviceGb=22.5, cuPerHour=1.71),
    ('G4', 'SHAPE_STANDARD'): dict(ramGb=176.0, deviceGb=96.0, cuPerHour=8.90),
    ('A100', 'SHAPE_STANDARD'): dict(ramGb=83.5, deviceGb=40.0, cuPerHour=5.37),
    ('A100', 'SHAPE_HIGHMEM'): dict(ramGb=167.1, deviceGb=80.0, cuPerHour=7.52),
    ('H100', 'SHAPE_STANDARD'): dict(ramGb=230.0, deviceGb=80.0, cuPerHour=18.05),
    ('V5E1', 'SHAPE_STANDARD'): dict(ramGb=47.0, deviceGb=None, cuPerHour=3.14),
    ('V6E1', 'SHAPE_STANDARD'): dict(ramGb=172.9, deviceGb=None, cuPerHour=3.71),
}


def uuid_to_web_safe_base64(value):
    text = str(value)
    return text.replace('-', '_') + '.' * (44 - len(text))


def notebook_hash():
    return uuid_to_web_safe_base64(uuid.uuid4())


def spec(value):
    check(isinstance(value, dict) and set(value) == {'variant', 'accelerator', 'shape'},
          '不支持的 Colab 规格')
    variant, accelerator, shape = value['variant'], value['accelerator'], value['shape']
    check(isinstance(accelerator, str) and accelerator in ALLOWED_ACCEL,
          '不支持的 Colab 加速器')
    check(variant == ALLOWED_ACCEL[accelerator], 'Colab 规格的变体与加速器不匹配')
    check(shape in ('SHAPE_STANDARD', 'SHAPE_HIGHMEM'), '不支持的 Colab 内存规格')
    check(shape != 'SHAPE_HIGHMEM' or accelerator in HIGH_MEM,
          '该加速器不支持高内存规格')
    return value


def _spec_from_parts(variant, accelerator, shape):
    if isinstance(variant, bool):
        raise CloudError('PROTOCOL', 'Colab 实例变体无效')
    if isinstance(variant, int):
        mapped_variant = VARIANT_INT.get(variant)
    elif isinstance(variant, str):
        mapped_variant = {'DEFAULT': 'VARIANT_CPU', 'GPU': 'VARIANT_GPU', 'TPU': 'VARIANT_TPU',
                          'VARIANT_CPU': 'VARIANT_CPU', 'VARIANT_GPU': 'VARIANT_GPU',
                          'VARIANT_TPU': 'VARIANT_TPU'}.get(variant.upper())
    else:
        mapped_variant = None
    check(mapped_variant, 'Colab 实例变体无效', 'PROTOCOL')
    check(isinstance(accelerator, str), 'Colab 实例加速器无效', 'PROTOCOL')
    mapped_acc = accelerator.upper()
    if isinstance(shape, bool):
        raise CloudError('PROTOCOL', 'Colab 实例内存规格无效')
    if isinstance(shape, int):
        mapped_shape = SHAPE_INT.get(shape)
    elif isinstance(shape, str):
        mapped_shape = {'STANDARD': 'SHAPE_STANDARD', 'HIGH_RAM': 'SHAPE_HIGHMEM',
                        'HIGHMEM': 'SHAPE_HIGHMEM', 'SHAPE_STANDARD': 'SHAPE_STANDARD',
                        'SHAPE_HIGHMEM': 'SHAPE_HIGHMEM'}.get(shape.upper())
    else:
        mapped_shape = None
    check(mapped_shape, 'Colab 实例内存规格无效', 'PROTOCOL')
    result = dict(variant=mapped_variant, accelerator=mapped_acc, shape=mapped_shape)
    try:
        return spec(result)
    except CloudError:
        raise CloudError('PROTOCOL', 'Colab 返回的实例规格无效') from None


def _number(raw, field):
    value = raw.get(field)
    check(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value),
          'Colab 用量响应无效', 'PROTOCOL')
    return value


def _proxy_info(raw):
    check(isinstance(raw, dict), 'Colab 连接信息无效', 'PROTOCOL')
    token = raw.get('token')
    check(isinstance(token, str) and 1 <= len(token) <= 4096
          and all(c.isprintable() and not c.isspace() for c in token),
          'Colab 运行时凭据无效', 'PROTOCOL')
    seconds = raw.get('tokenExpiresInSeconds')
    check(isinstance(seconds, (int, float)) and not isinstance(seconds, bool)
          and math.isfinite(seconds) and 0 < seconds <= 86400 * 7,
          'Colab 运行时凭据有效期无效', 'PROTOCOL')
    url = raw.get('url')
    check(isinstance(url, str) and 1 <= len(url) <= 2048 and '\\' not in url,
          '无效的 Colab 连接地址', 'PROTOCOL')
    parts = urlsplit(url)
    loopback = parts.hostname in ('127.0.0.1', 'localhost') and parts.port is not None
    check(parts.scheme == 'https' or (parts.scheme == 'http' and loopback),
          '无效的 Colab 连接地址', 'PROTOCOL')
    check(parts.hostname and not parts.username and not parts.password
          and not parts.fragment and not parts.query
          and (parts.port in (None, 443) if parts.scheme == 'https' else True),
          '无效的 Colab 连接地址', 'PROTOCOL')
    return dict(token=token, url=url.rstrip('/'),
                expiry=datetime.now(timezone.utc) + timedelta(seconds=float(seconds)))


class Connection:
    """Short-lived runtime proxy connection. Not part of any UI or database DTO."""

    kind = 'colab'

    def __init__(self, endpoint, spec_value, proxy_info):
        self.endpoint = identifier(endpoint)
        self.spec = spec(spec_value)
        self.runtime = dict(runtimeId=self.endpoint, spec=self.spec, version='')
        self.identity = digest([self.endpoint, self.spec])
        self.url = proxy_info['url']
        self.token = proxy_info['token']
        self.headers = {
            'X-Colab-Client-Agent': 'colab-cli',
            'X-Colab-Runtime-Proxy-Token': self.token,
            'Authorization': 'Bearer ' + self.token,
        }
        self.expiry = proxy_info['expiry']

    def expiring(self, seconds=60):
        return (self.expiry - datetime.now(timezone.utc)).total_seconds() <= seconds


def _spec_entry(variant, accelerator, shape):
    key = dict(variant=variant, accelerator=accelerator, shape=shape)
    spec(key)
    meta = SPEC_META[(accelerator, shape)]
    return dict(key=key, eligible=True,
                memory=dict(ramGb=meta['ramGb'], deviceGb=meta['deviceGb']),
                price=dict(cuPerHour=meta['cuPerHour'], estimated=True))


def specs_from_usage(usage):
    """Build the selectable catalog from /tun/m/ccu-info eligibility lists."""
    gpus = usage.get('gpus')
    tpus = usage.get('tpus')
    if gpus is None:
        gpus = list(GPU_ORDER)
    if tpus is None:
        tpus = list(TPU_ORDER)
    specs = [_spec_entry('VARIANT_CPU', 'NONE', 'SHAPE_STANDARD'),
             _spec_entry('VARIANT_CPU', 'NONE', 'SHAPE_HIGHMEM')]
    for acc in GPU_ORDER:
        if acc in gpus:
            specs.append(_spec_entry('VARIANT_GPU', acc, 'SHAPE_STANDARD'))
            if acc in HIGH_MEM:
                specs.append(_spec_entry('VARIANT_GPU', acc, 'SHAPE_HIGHMEM'))
    for acc in TPU_ORDER:
        if acc in tpus:
            specs.append(_spec_entry('VARIANT_TPU', acc, 'SHAPE_STANDARD'))
    return specs


def _assign_timeout():
    raw = os.environ.get('COLAB_CLI_REQUEST_TIMEOUT', '')
    try:
        value = float(raw) if raw else 120.0
    except ValueError:
        value = 120.0
    return (5, max(5.0, min(300.0, value)))


class Colab:
    def __init__(self, oauth, account):
        check(account, '请先授权 Google 账号', 'REAUTHORIZE')
        self.oauth = oauth
        self.account = account

    def _request(self, method, path, *, params=None, headers=None, timeout=None, **kwargs):
        url = BASE + '/' + path.lstrip('/')
        query = dict(params or {})
        query.setdefault('authuser', '0')
        with http() as session:
            for attempt in range(2):
                token = self.oauth.token(self.account, force=bool(attempt))
                request_headers = {
                    'Accept': 'application/json',
                    'X-Colab-Client-Agent': 'colab-cli',
                    'Authorization': 'Bearer ' + token,
                }
                if headers:
                    request_headers.update(headers)
                try:
                    return receive(session, method, url, headers=request_headers,
                                   params=query, timeout=timeout or (5, 20), xssi=True, **kwargs)
                except HttpError as exc:
                    if exc.status == 401 and not attempt:
                        continue
                    raise

    def usage(self):
        raw = self._request('GET', TUN + '/ccu-info')
        check(isinstance(raw, dict), 'Colab 用量响应无效', 'PROTOCOL')
        balance = float(_number(raw, 'currentBalance'))
        rate = float(_number(raw, 'consumptionRateHourly'))
        count = _number(raw, 'assignmentsCount')
        check(count >= 0 and float(count).is_integer(), 'Colab 用量响应无效', 'PROTOCOL')
        def named(field, allowed):
            values = raw.get(field)
            if values is None:
                return None
            check(isinstance(values, list) and len(values) <= 32, 'Colab 资格清单无效', 'PROTOCOL')
            result = []
            for item in values:
                check(isinstance(item, str) and item.upper() in allowed,
                      'Colab 资格清单无效', 'PROTOCOL')
                name = item.upper()
                if name not in result:
                    result.append(name)
            return result
        gpus = named('eligibleGpus', set(GPU_ORDER))
        tpus = named('eligibleTpus', set(TPU_ORDER))
        return dict(cuBalance=balance, cuRate=rate, assignmentsCount=int(count), gpus=gpus, tpus=tpus)

    def assignments(self):
        raw = self._request('GET', TUN + '/assignments')
        check(isinstance(raw, dict), 'Colab 分配清单响应无效', 'PROTOCOL')
        rows = raw.get('assignments', [])
        check(isinstance(rows, list) and len(rows) <= 128, 'Colab 分配清单响应无效', 'PROTOCOL')
        result = []
        for item in rows:
            check(isinstance(item, dict), 'Colab 分配清单响应无效', 'PROTOCOL')
            endpoint = identifier(item.get('endpoint'))
            spec_value = _spec_from_parts(item.get('variant'), item.get('accelerator'),
                                          item.get('machineShape'))
            proxy = _proxy_info(item.get('runtimeProxyInfo'))
            result.append(dict(runtimeId=endpoint, endpoint=endpoint, spec=spec_value, version='',
                               connection=Connection(endpoint, spec_value, proxy)))
        return result

    def connection_for(self, endpoint, identity=None):
        endpoint = identifier(endpoint)
        for item in self.assignments():
            if item['runtimeId'] == endpoint:
                conn = item['connection']
                check(not identity or identity == conn.identity,
                      '实例身份已变化，已暂停；请人工核实', 'IDENTITY')
                return conn
        raise CloudError('NOT_FOUND', '实例未在 Colab 分配清单中找到，请刷新核实')

    def _assign_params(self, nbh, spec_value):
        params = dict(nbh=nbh, variant=VARIANT_PARAM[spec_value['variant']],
                      accelerator=spec_value['accelerator'])
        if spec_value['shape'] == 'SHAPE_HIGHMEM':
            params['shape'] = 'hm'
        return params

    def begin_assign(self, nbh, spec_value):
        spec_value = spec(spec_value)
        check(isinstance(nbh, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', nbh),
              '实例申请标识无效')
        raw = self._request('GET', TUN + '/assign', params=self._assign_params(nbh, spec_value),
                            timeout=_assign_timeout(), retries=1)
        check(isinstance(raw, dict), 'Colab 分配响应无效', 'PROTOCOL')
        if 'endpoint' in raw or 'runtimeProxyInfo' in raw:
            endpoint = identifier(raw.get('endpoint'))
            proxy = _proxy_info(raw.get('runtimeProxyInfo'))
            return 'allocated', dict(runtimeId=endpoint, endpoint=endpoint, spec=spec_value,
                                     version='', connection=Connection(endpoint, spec_value, proxy))
        token = raw.get('token')
        check(isinstance(token, str) and 1 <= len(token) <= 4096, 'Colab 分配响应无效', 'PROTOCOL')
        return 'pending', token

    def post_assign(self, nbh, spec_value, xsrf):
        spec_value = spec(spec_value)
        check(isinstance(xsrf, str) and 1 <= len(xsrf) <= 4096, 'Colab 分配令牌无效', 'PROTOCOL')
        raw = self._request('POST', TUN + '/assign', params=self._assign_params(nbh, spec_value),
                            data=b'{}', headers={'X-Goog-Colab-Token': xsrf},
                            timeout=_assign_timeout())
        check(isinstance(raw, dict), 'Colab 分配响应无效', 'PROTOCOL')
        endpoint = identifier(raw.get('endpoint'))
        proxy = _proxy_info(raw.get('runtimeProxyInfo'))
        accelerator = raw.get('accelerator')
        variant = raw.get('variant')
        check(isinstance(accelerator, str) and accelerator.upper() == spec_value['accelerator'],
              'Colab 返回的加速器与申请不符，请人工核实', 'IDENTITY')
        check((isinstance(variant, int) and not isinstance(variant, bool)
               and VARIANT_INT.get(variant) == spec_value['variant']),
              'Colab 返回的实例变体与申请不符，请人工核实', 'IDENTITY')
        return dict(runtimeId=endpoint, endpoint=endpoint, spec=spec_value, version='',
                    connection=Connection(endpoint, spec_value, proxy))

    def unassign(self, endpoint):
        endpoint = identifier(endpoint)
        path = TUN + '/unassign/' + quote(endpoint, safe='')
        raw = self._request('GET', path, timeout=(5, 30))
        check(isinstance(raw, dict), 'Colab 释放响应无效', 'PROTOCOL')
        xsrf = raw.get('token')
        check(isinstance(xsrf, str) and 1 <= len(xsrf) <= 4096, 'Colab 释放令牌无效', 'PROTOCOL')
        self._request('POST', path, data=b'{}', headers={'X-Goog-Colab-Token': xsrf},
                      timeout=(5, 30))

    def released(self, endpoint):
        endpoint = identifier(endpoint)
        return not any(item['runtimeId'] == endpoint for item in self.assignments())
