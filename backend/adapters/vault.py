"""Only explicit OS stores. No discovery of alternate/file-based keyring plugins."""

import sys

from .transport import CloudError, check

SERVICE = 'aih-plugin-flow'


def _store():
    if sys.platform == 'darwin':
        from keyring.backends.macOS import Keyring
    elif sys.platform == 'win32':
        from keyring.backends.Windows import WinVaultKeyring as Keyring
    elif sys.platform.startswith('linux'):
        from keyring.backends.SecretService import Keyring
    else:
        raise CloudError('KEYRING', '本设备没有受支持的系统安全存储')
    return Keyring()


def _access(method, key, *args):
    try:
        return getattr(_store(), method)(SERVICE, key, *args)
    except Exception:
        raise CloudError('KEYRING', '系统安全存储不可用，请在目标设备解锁或重新授权') from None


def lookup(key):
    """Return the stored value or None; caller must never expose it."""
    return _access('get_password', key)


def secret(key):
    value = lookup(key)
    check(value, '缺少系统凭据，请在目标设备配置或重新授权', 'CREDENTIAL_REQUIRED')
    return value


def save(key, value):
    _access('set_password', key, value)
    check(secret(key) == value, '系统凭据保存未核实', 'KEYRING')


def forget(key):
    _access('delete_password', key)
