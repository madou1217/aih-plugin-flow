"""Colab v1beta resources and v1 long-running operations. Distinguish offers, allocations and durable ownership evidence."""

import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .transport import HttpError, check, digest, http, identifier, receive

BASE = 'https://colaboratory.googleapis.com/'


def spec(value):
    check(isinstance(value, dict) and set(value) == {'variant', 'accelerator', 'shape'}
          and value['variant'] in ('VARIANT_CPU', 'VARIANT_GPU', 'VARIANT_TPU')
          and value['shape'] in ('SHAPE_STANDARD', 'SHAPE_HIGHMEM')
          and isinstance(value['accelerator'], str)
          and re.fullmatch(r'[A-Za-z0-9._ -]{1,64}', value['accelerator']), '不支持的 Colab 规格')
    return value


def allocation(raw):
    name = raw.get('name', '')
    check(name.startswith('runtimes/'), '实例标识不完整', 'PROTOCOL')
    rid = identifier(name.split('/', 1)[1])
    check(rid != 'local', '实例标识与自管环境冲突', 'PROTOCOL')
    version = raw.get('version', '')
    check(re.fullmatch(r'[a-zA-Z0-9_.-]{0,64}', version), '镜像版本无效', 'PROTOCOL')
    return dict(runtimeId=rid, spec=spec(raw['runtimeSpec']), version=version)


def operation_name(value):
    check(isinstance(value, str) and value.startswith('operations/') and len(value) <= 2048
          and all(part not in ('.', '..') and re.fullmatch(r'[a-zA-Z0-9_.~-]{1,255}', part)
                  for part in value.split('/')[1:]),
          '缺少可核实的操作标识', 'PROTOCOL')
    return value


class Connection:
    """Short-lived, in memory only. Not part of any UI or database DTO."""

    def __init__(self, raw):
        self.runtime = allocation(raw)
        info = raw['connectionInfo']
        parts = urlsplit(info['url'])
        check(parts.scheme == 'https' and parts.hostname and not parts.username
              and not parts.password and not parts.fragment and not parts.query
              and parts.port in (None, 443) and '\\' not in info['url'],
              '无效的 Colab 连接地址', 'PROTOCOL')
        # Only accept connectionInfo directly from the authenticated API response.
        self.url = info['url'].rstrip('/')
        self.identity = digest([self.runtime, self.url])
        self.headers = {'X-Colab-Runtime-Proxy-Token': info['token']}
        stamp = re.sub(r'(\.\d{6})\d+', r'\1', info['expireTime'])
        self.expiry = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        check(info['token'] and not self.expiring(5), '连接凭据已过期', 'EXPIRED')

    def expiring(self, seconds=60):
        return (self.expiry - datetime.now(timezone.utc)).total_seconds() <= seconds


class Colab:
    def __init__(self, oauth, account):
        check(account, '请先在目标设备授权 Colab', 'REAUTHORIZE')
        self.oauth = oauth
        self.account = account

    def _call(self, path, method='GET', **kwargs):
        if path not in ('subscription', 'runtimespecs') or method != 'GET':
            check(self.account['scope'] == 'full', '此操作需要 Colab 管理授权', 'SCOPE')
        with http() as session:
            for attempt in range(2):
                token = self.oauth.token(self.account, force=bool(attempt))
                try:
                    version = 'v1/' if path == 'operations' or path.startswith('operations/') else 'v1beta/'
                    return receive(session, method, BASE + version + path,
                                   headers={'Authorization': 'Bearer ' + token}, **kwargs)
                except HttpError as exc:
                    if method != 'GET' or attempt or exc.status != 401:
                        raise

    def subscription(self):
        tier = self._call('subscription').get('tier', 'SUBSCRIPTION_TIER_UNSPECIFIED')
        check(re.fullmatch(r'SUBSCRIPTION_TIER_[A-Z_]{1,40}', tier), '订阅状态无效', 'PROTOCOL')
        return dict(tier=tier, cuBalance=None, cuRate=None)

    def offers(self):
        return [dict(key=spec(item['key']), eligible=item.get('eligible') is True)
                for item in self._call('runtimespecs').get('runtimeSpecs', [])]

    def runtimes(self):
        return [allocation(raw) for raw in self._call('runtimes').get('runtimes', [])]

    def eligible(self, job):
        check(any(item['key'] == job['spec'] and item['eligible'] for item in self.offers()),
              '规格资格已变更，请刷新后重新选择；资格不保证库存', 'INELIGIBLE')

    def create(self, job):
        return self._call('runtimes', 'POST', json={'runtimeSpec': job['spec']},
                          params={'runtimeId': job['runtimeId'], 'requestId': job['requestId']})

    def find_request(self, request_id):
        # Only a server-provided request binding, never a runtime name or list position.
        params = {'pageSize': 100}
        for _ in range(5):
            result = self._call('operations', params=params)
            for op in result.get('operations', []):
                if op.get('metadata', {}).get('requestId') == request_id:
                    return operation_name(op.get('name'))
            if not result.get('nextPageToken'):
                break
            params['pageToken'] = result['nextPageToken']
        check(False, '无法按原申请核实操作，请在 Colab 手动核实；不会重新申请', 'UNVERIFIED')

    def operation(self, name):
        return self._call(operation_name(name))

    def connect(self, runtime_id, identity=None):
        connection = Connection(self._call('runtimes/' + identifier(runtime_id)))
        check(connection.runtime['runtimeId'] == runtime_id and
              (not identity or identity == connection.identity),
              '实例身份已变化，已暂停；请人工核实', 'IDENTITY')
        return connection

    def released(self, runtime_id):
        try:
            self.connect(runtime_id)
        except HttpError as exc:
            if exc.status == 404:
                return not any(row['runtimeId'] == runtime_id for row in self.runtimes())
            raise
        return False

    def delete(self, runtime_id):
        self._call('runtimes/' + identifier(runtime_id), 'DELETE', params={'allowMissing': 'true'})
