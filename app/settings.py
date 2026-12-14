"""Persistent administrator-editable service settings; no deployment or deletion controls."""
import json
import os
import tempfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
import re

DEFAULTS = {
    'CLOUD_BACKEND': '115',
    'CLOUD_PREFIX': '/115', 'CLOUD_HOSTS': '', 'EMBY_URL': '',
    'STRM_URL_PREFIX': '', 'STRM_SCAN_DIR': 'STRM', 'UPLOAD_RATE_KBPS': '1000', 'UPLOAD_LIMIT_ENABLED': 'true', 'UPLOAD_ALLOWED':'inherit', 'QB_URL': '', 'QB_USERNAME': '', 'QB_PASSWORD': '',
    'QB_PATH_PREFIX': '', 'QB_MOUNT_PREFIX': '',
    'EMBY_API_URL': '', 'EMBY_API_KEY': '', 'EMBY_STRM_PATH_PREFIX': '',
    'PAN115_ACCESS_TOKEN': '', 'PAN115_REFRESH_TOKEN': '', 'PAN115_ROOT_CID': '', 'MP_STRM_ENDPOINT': '',
}
SECRET = {'QB_PASSWORD', 'PAN115_ACCESS_TOKEN', 'PAN115_REFRESH_TOKEN', 'EMBY_API_KEY'}


def validate(values):
    from .gateway import parts
    if not isinstance(values, dict) or set(values) != set(DEFAULTS):
        raise ValueError('配置字段不完整')
    for v in values.values():
        if not isinstance(v, str) or len(v) > 16384 or any(ord(c) < 32 for c in v):
            raise ValueError('配置字段格式错误')
    for key in ('EMBY_URL', 'STRM_URL_PREFIX', 'QB_URL', 'MP_STRM_ENDPOINT', 'EMBY_API_URL'):
        v = values[key]
        if not v:
            continue
        try:
            u = urlsplit(v)
            if (u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password
                    or u.fragment or u.query or any(c.isspace() or c == '\\' for c in v)):
                raise ValueError()
            _ = u.port
            if key == 'STRM_URL_PREFIX' and not u.path.endswith('/'):
                raise ValueError()
        except ValueError:
            raise ValueError(key + ' 地址格式不正确') from None
    if values['CLOUD_BACKEND'] != '115':
        raise ValueError('未知115连接方式')
    if (values['PAN115_ACCESS_TOKEN'] or values['PAN115_REFRESH_TOKEN']) and not values['PAN115_ROOT_CID']:
        raise ValueError('115授权需要根目录CID（根目录为0）')
    if not parts(values['CLOUD_PREFIX']):
        raise ValueError('请填写云端挂载路径')
    for host in values['CLOUD_HOSTS'].split(','):
        if host.strip() and not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+', host.strip().lower()):
            raise ValueError('云端主机后缀格式错误')
    cid=values['PAN115_ROOT_CID']
    if cid and not re.fullmatch(r'[0-9]+',cid):
        raise ValueError('115根目录CID必须是数字')
    if values['MP_STRM_ENDPOINT'] and not urlsplit(values['MP_STRM_ENDPOINT']).path.endswith('/redirect_url'):
        raise ValueError('请填写MoviePilot的redirect_url完整接口地址')
    if values['UPLOAD_ALLOWED'] not in ('inherit','true','false'):
        raise ValueError('普通上传开关格式错误')
    if values['UPLOAD_LIMIT_ENABLED'] not in ('true','false'):
        raise ValueError('上传限速开关格式错误')
    rate=values['UPLOAD_RATE_KBPS']
    if not rate.isascii() or not rate.isdecimal() or not 1<=int(rate)<=1000000:
        raise ValueError('请输入有效的网关发送速率（kbps）')
    if not values['STRM_SCAN_DIR'] or values['STRM_SCAN_DIR'].startswith('/') or not parts(values['STRM_SCAN_DIR']):
        raise ValueError('STRM 扫描目录必须是媒体根目录下的相对路径')
    for key in ('QB_PATH_PREFIX', 'QB_MOUNT_PREFIX', 'EMBY_STRM_PATH_PREFIX'):
        v = values[key]
        if v and (not PurePosixPath(v).is_absolute() or not parts(v)):
            raise ValueError(key + ' 需填写绝对目录')
    mount = values['QB_MOUNT_PREFIX']
    if mount and not PurePosixPath(mount).is_relative_to('/media'):
        raise ValueError('QB 网关目录必须位于 /media 内')
    return dict(values)


def load(path):
    defaults = {k: os.environ.get(k, v) for k, v in DEFAULTS.items()}
    path = Path(path)
    if path.exists():
        stored = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(stored,dict): raise ValueError('配置文件格式异常')
        return validate({**defaults, **{k:v for k,v in stored.items() if k in DEFAULTS}, 'CLOUD_BACKEND':'115'})
    # Existing deployments may have legacy settings; retain until explicitly saved.
    return {**defaults,'CLOUD_BACKEND':'115'}


def public(values):
    return {**{k: v for k, v in values.items() if k not in SECRET},
            **{k + '_SET': bool(values[k]) for k in SECRET}}


def merge(old, patch):
    if not isinstance(patch, dict) or set(patch) - set(DEFAULTS):
        raise ValueError('不支持的配置字段')
    result = {**old, **patch}
    for key in SECRET:
        if key in patch and patch[key] == '':
            result[key] = old[key]
    for url, secret in (('QB_URL', 'QB_PASSWORD'), ('EMBY_API_URL', 'EMBY_API_KEY')):
        if result[url].rstrip('/') != old[url].rstrip('/') and old[secret] and not patch.get(secret):
            raise ValueError('更改服务地址时，请重新填写该服务的凭证')
    return validate(result)


def save(path, values):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix='.settings-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(values, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
