"""Flow v1 documents, deterministic DAG planning and non-executable conditions."""
from collections import deque
import hashlib
import json
import math
import re


class FlowError(Exception):
    """Only messages intended for the workbench cross the process boundary."""

    def __init__(self, code, message):
        self.code = 'flow_' + code
        super().__init__(message)


def check(ok, message, code='invalid'):
    if not ok:
        raise FlowError(code, message)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def size(value):
    # Include characters escaped by Go's JSON transport in the wire budget.
    data = encode(value).encode()
    return (len(data) + 5 * sum(data.count(c) for c in (b'<', b'>', b'&'))
            + 3 * (data.count(b'\xe2\x80\xa8') + data.count(b'\xe2\x80\xa9')))


def fields(obj, required, optional=()):
    check(isinstance(obj, dict) and set(required) <= obj.keys() <= set(required).union(optional),
          '参数字段缺失或超出协议范围')


def number(value, minimum=0, maximum=2**53 - 1):
    check(type(value) is int and minimum <= value <= maximum,
          f'需要 {minimum} 至 {maximum} 的整数')
    return value


def text(value, limit=128):
    check(isinstance(value, str) and value.strip() and len(value) <= limit
          and all(c.isprintable() for c in value), f'需要非空文本，最多 {limit} 字符')
    return value


def identifier(value):
    check(isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,63}', value),
          '标识符无效')
    return value


SECRET_KEY = re.compile(r'password|passwd|secret|token|(?:api|private|access)[_-]?key|credential|authorization|cookie', re.I)
SECRET_VALUE = re.compile(
    r'(?i)-----BEGIN [^\n]*PRIVATE KEY|\bbearer\s+\S+|\b(?:sk-|gh[pousr]_|github_pat_|AKIA)[a-z0-9_-]{12,}'
    r'|://[^/\s:@]+:[^/\s@]+@|\b(?:[a-z0-9]+[_-]){0,5}'
    r"""(?:password|passwd|pwd|secret|token|(?:access|private|api)[_-]?key|authorization|cookie)['\"]?\s*[=:]\s*\S+"""
)


def parameters(values):
    check(isinstance(values, dict) and len(values) <= 32 and size(values) <= 8192,
          '每个工作流最多 32 个字符串参数，共 8 KiB')
    seen = set()
    for key, value in values.items():
        check(re.fullmatch('[A-Za-z_][A-Za-z0-9_]{0,63}', key) and key.upper() not in seen,
              '参数名须为环境变量标识符，且不能仅大小写不同')
        check(isinstance(value, str) and '\x00' not in value and len(value) <= 2048,
              '参数须为不含 NUL 的字符串，最多 2048 字符')
        check(not SECRET_KEY.search(key) and not SECRET_VALUE.search(value),
              '本地工作流仅接受非敏感参数，不支持明文凭据')
        seen.add(key.upper())
    return values


def document(obj, required):
    fields(obj, ('id', 'revision', 'name', *required))
    text(obj['name'], 80)
    if obj['id'] == '':
        number(obj['revision'], 0, 0)
    else:
        identifier(obj['id'])
        number(obj['revision'], 1)


def snippet(obj):
    document(obj, ('language', 'code', 'tags'))
    check(obj['language'] in ('python', 'shell', 'powershell'), '不支持的脚本语言')
    code = obj['code']
    check(isinstance(code, str) and code.strip() and '\x00' not in code and len(code.encode()) <= 32768,
          '代码不能为空或超过 32 KiB')
    check(not SECRET_VALUE.search(code), '代码疑似包含明文凭据，不能保存')
    check(isinstance(obj['tags'], list) and len(obj['tags']) <= 32, '最多 32 个标签')
    for tag in obj['tags']:
        text(tag, 40)


# Parse one predicate. Never evaluate source or traverse arbitrary objects.
PREDICATE = re.compile(
    r'''params\.([A-Za-z_][A-Za-z0-9_]*)\s*(==|!=)\s*(?:"([^"\\]*)"|'([^'\\]*)')'''
)


def eligible(step, params, statuses):
    raw = step.get('condition', '')
    check(isinstance(raw, str) and len(raw) <= 256 and raw.isprintable(), '步骤条件无效')
    expr = raw.strip()
    success = all(s == 'succeeded' for s in statuses)
    if expr in ('', 'success', 'success()', 'succeeded', 'true'):
        return success
    if expr in ('always', 'always()'):
        return True
    if expr in ('failure', 'failure()', 'failed'):
        return 'failed' in statuses
    if expr == 'false':
        return False
    match = PREDICATE.fullmatch(expr)
    check(match and match[1] in params, f"步骤 {step['id']} 条件无效或引用了未声明参数")
    value = match[3] if match[3] is not None else match[4]
    return success and ((params[match[1]] == value) == (match[2] == '=='))


def edges(steps):
    children = {s['id']: [] for s in steps}
    pending = {}
    for step in steps:
        key = step['id']
        pending[key] = len(step['needs'])
        for dep in step['needs']:
            check(dep in children, f'步骤 {key} 引用了不存在的依赖')
            children[dep].append(key)
    return children, pending, deque(key for key in pending if pending[key] == 0)


def workflow(obj):
    document(obj, ('steps', 'params', 'concurrency'))
    number(obj['concurrency'], 1, 8)
    params = parameters(obj['params'])
    steps = obj['steps']
    check(isinstance(steps, list) and 1 <= len(steps) <= 64, '工作流须包含 1 至 64 个步骤')
    ids = set()
    for step in steps:
        fields(step, ('id', 'name', 'needs', 'snippetId', 'x', 'y', 'timeout', 'retries'),
               ('snippetRevision', 'condition'))
        key = identifier(step['id'])
        check(key not in ids, f'步骤 {key} 重复')
        ids.add(key)
        text(step['name'], 80)
        identifier(step['snippetId'])
        if 'snippetRevision' in step:
            number(step['snippetRevision'], 1)
        for field in ('x', 'y'):
            v = step[field]
            check(type(v) in (int, float) and abs(v) <= 1e7 and math.isfinite(v), '画布坐标无效')
        number(step['timeout'], 1, 86400)
        number(step['retries'], 0, 5)
        needs = step['needs']
        check(isinstance(needs, list) and len(needs) <= 63, f'步骤 {key} 依赖无效')
        check(len({identifier(d) for d in needs}) == len(needs), f'步骤 {key} 依赖重复')
        eligible(step, params, [])
    children, pending, ready = edges(steps)
    order = []
    while ready:
        key = ready.popleft()
        order.append(key)
        for child in children[key]:
            pending[child] -= 1
            if pending[child] == 0:
                ready.append(child)
    check(len(order) == len(steps), '工作流存在循环依赖')
    return order
