"""Local configuration; credentials stay separately protected for the current Windows user."""
from __future__ import annotations

import ipaddress
import re
import threading
from urllib.parse import urlsplit

from pydantic import Field, SecretStr

import appconfig
from ai_drafts import Strict

_PROVIDER_CREDENTIAL = 'AutoTool/AI/model'
_MCP_CREDENTIAL = 'AutoTool/AI/mcp'
_settings_lock = threading.RLock()


class SettingsError(ValueError):
    pass


class ModelSettings(Strict):
    base_url: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=160)
    api_key: SecretStr | None = None  # None keeps the previously stored value.
    tools: bool = True


def base_url(value: str) -> str:
    value = value.strip().rstrip('/')
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ''
        port = parsed.port
    except ValueError:
        raise SettingsError('API 地址格式无效') from None
    if (parsed.scheme not in ('http', 'https') or not host or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment
            or re.search(r'[\s\\\x00-\x1f]', value) or port == 0):
        raise SettingsError('请输入不含账号、密码和查询参数的 API 地址')
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host.lower() == 'localhost'
    if parsed.scheme == 'http' and not local:
        raise SettingsError('仅本机模型地址可使用 HTTP；外部服务需使用 HTTPS')
    if parsed.path.endswith('/chat/completions'):
        raise SettingsError('请输入 API 基础地址（通常以 /v1 结尾），无需包含 /chat/completions')
    # Do not allow the assistant's own control service as a model endpoint.
    if local and port == 8765:
        raise SettingsError('模型 API 地址不能指向 AutoTool 自身')
    return value


def _read_credential(name: str) -> str:
    import pywintypes
    import win32cred

    try:
        data = win32cred.CredRead(name, win32cred.CRED_TYPE_GENERIC)
        value = data['CredentialBlob']
        return value.decode('utf-16-le') if isinstance(value, bytes) else str(value)
    except pywintypes.error as exc:
        if exc.winerror == 1168:
            return ''
        raise SettingsError('无法读取 Windows 凭据') from None


def _write_credential(name: str, value: str) -> None:
    import pywintypes
    import win32cred

    try:
        if value:
            win32cred.CredWrite({'Type':win32cred.CRED_TYPE_GENERIC, 'TargetName':name,
                                'CredentialBlob':value,
                                'Persist':win32cred.CRED_PERSIST_LOCAL_MACHINE, 'UserName':'AutoTool'}, 0)
        else:
            win32cred.CredDelete(name, win32cred.CRED_TYPE_GENERIC)
    except pywintypes.error as exc:
        if value or exc.winerror != 1168:
            raise SettingsError('无法保存 Windows 凭据') from None


def model_config() -> dict:
    data = appconfig.get('ai_model', {})
    return data if isinstance(data, dict) else {}


def public_settings() -> dict:
    with _settings_lock:
        config = model_config()
        return {'base_url': config.get('base_url', ''), 'model': config.get('model', ''),
                'tools': config.get('tools', True) is True,
                'has_key': bool(_read_credential(_PROVIDER_CREDENTIAL)),
                'mcp_enabled': appconfig.get('ai_mcp_enabled', False) is True,
                'mcp_url':'http://127.0.0.1:8765/mcp'}


def configured_model(settings: ModelSettings | None = None):
    with _settings_lock:
        return _configured_model(settings)


def _configured_model(settings: ModelSettings | None = None):
    old = model_config()
    url = base_url(settings.base_url if settings else str(old.get('base_url') or ''))
    model = (settings.model if settings else str(old.get('model') or '')).strip()
    if not model:
        raise SettingsError('请先填写模型名称')
    if settings is not None and settings.api_key is not None:
        key = settings.api_key.get_secret_value().strip()
    elif settings is not None and url != old.get('base_url'):
        # A secret for one URL must never be implicitly sent to a different one.
        key = ''
    else:
        key = _read_credential(_PROVIDER_CREDENTIAL)
    if len(key) > 1024 or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise SettingsError('API 密钥格式无效')
    return url, model, key


def generation_profile():
    with _settings_lock:
        return _configured_model(), model_config().get('tools', True) is True


def save_model(settings: ModelSettings) -> dict:
    with _settings_lock:
        url, model, key = _configured_model(settings)
        if settings.api_key is not None or model_config().get('base_url') != url:
            _write_credential(_PROVIDER_CREDENTIAL, key)
        appconfig.update(ai_model={'base_url':url, 'model':model, 'tools':settings.tools})
        return public_settings()


def mcp_token() -> str:
    return _read_credential(_MCP_CREDENTIAL)


def configure_mcp(enabled: bool, rotate: bool = False) -> dict:
    from secrets import token_urlsafe

    with _settings_lock:
        if enabled and (rotate or not mcp_token()):
            _write_credential(_MCP_CREDENTIAL, token_urlsafe(32))
        appconfig.update(ai_mcp_enabled=enabled)
        return public_settings()
