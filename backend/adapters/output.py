"""Small memory-only text extracts. No raw events, HTML, exception values or traceback."""

import re
import unicodedata

from .transport import check

SENSITIVE = re.compile(
    r'(?i)bearer\b|authorization\b|(?:proxy|client)[_. -]?(?:token|secret)|\btoken\b|'
    r'password|passwd|cookie|(?:access|refresh|id)[_. -]?token|(?:private|api)[_. -]?key|'
    r'secret|credential|密钥|口令|密码|令牌|https?://|wss?://|-----BEGIN |'
    r'ya29\.|AIza[\w-]{12}|sk-[\w-]{10}|1//[\w-]+|[A-Za-z0-9_+./=-]{28,}')
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


def clean(text):
    return ''.join(c for c in ANSI.sub('', text) if c in '\n\t' or unicodedata.category(c)[0] != 'C')


def reviewable(code):
    check(isinstance(code, str) and code.strip() and len(code.encode()) <= 16384
          and clean(code.replace('\r\n', '\n')) == code.replace('\r\n', '\n'), '请输入可审阅的 Python 代码，最多 16 KiB')
    check(not SENSITIVE.search(code), '代码中含疑似凭据、地址或不可审阅的长串，请移除后再执行')


class TextOutput:
    def __init__(self):
        self.text = ''

    def collect(self, kind, content):
        if len(self.text) >= 4096:
            return
        if kind == 'stream':
            value = content.get('text')
        elif kind in ('display_data', 'execute_result'):
            value = content.get('data', {}).get('text/plain')
        elif kind == 'error':
            value = content.get('ename')
        else:
            return
        if isinstance(value, str):
            self.text += value[:4096 - len(self.text)]

    def result(self):
        text = clean(self.text)
        if SENSITIVE.search(text) or SENSITIVE.search(''.join(text.split())):
            return '[输出含疑似敏感信息，已隐藏]'
        return text[:2048] + ('…' if len(text) > 2048 else '')
