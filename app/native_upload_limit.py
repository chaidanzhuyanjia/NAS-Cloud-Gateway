"""Read the actual OpenList 115 Open upload policy; never modify host networking."""
import httpx
from fastapi import APIRouter, Depends, Request

KEY = 'max_server_upload_speed'
MAX_KIB = 120


def read_policy(ol, prefix, client_factory=httpx.Client):
    result = {'available': False, 'active': False, 'scope': 'openlist-native',
              'rate_kib': None, 'rate_kbps': None, 'driver': None,
              'detail': '无法确认 OpenList 上传限速，普通上传禁止'}
    try:
        if not ol.base or not ol.token:
            return result
        with client_factory(base_url=ol.base, headers={'Authorization': ol.token},
                            timeout=10, follow_redirects=False, trust_env=False) as c:
            def get(path, params):
                r = c.get(path, params=params)
                r.raise_for_status()
                data = r.json()
                if data.get('code') != 200:
                    raise ValueError('OpenList admin API error')
                return data['data']
            setting = get('/api/admin/setting/get', {'key': KEY})
            if setting['key'] != KEY:
                return result
            value = setting['value']
            if not isinstance(value, str) or not value.lstrip('-').isascii() or not value.lstrip('-').isdecimal():
                return result
            rate = int(value)
            rows = get('/api/admin/storage/list', {'page': 1, 'per_page': 100})
            mounts = rows['content']
            if not isinstance(mounts, list) or rows['total'] != len(mounts):
                return result
            root = '/' + prefix.strip('/')
            exact = [x for x in mounts if x['mount_path'].rstrip('/') == root]
            nested = any(x['mount_path'].startswith(root + '/') for x in mounts)
            driver = exact[0]['driver'] if len(exact) == 1 else None
            active = (len(exact) == 1 and driver == '115 Open' and not nested
                      and not exact[0].get('disabled') and 1 <= rate <= MAX_KIB)
            return {**result, 'available': True, 'active': active,
                    'rate_kib': rate, 'rate_kbps': round(rate*8.192, 2) if rate > 0 else None,
                    'driver': driver,
                    'detail': '原生上传限速配置有效；实际速率仍受协议开销影响' if active
                    else '须使用 115 Open 且服务器上传限速为 1–120 KiB/s，无其他嵌套挂载'}
    except (httpx.HTTPError, OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return result


def upload_policy_ready(ol, prefix):
    return read_policy(ol, prefix)['active'] is True


def install(app, auth):
    router = APIRouter(prefix='/api/egress', dependencies=[Depends(auth)])
    @router.get('')
    def status(req: Request):
        g = req.app.state.g
        if getattr(g.ol,'direct',False) is True:
            from .direct115 import rate_bytes
            rate=rate_bytes(g.settings['UPLOAD_RATE_KBPS'])
            return {'available':g.ol.ready(),'active':g.upload_enabled(),'scope':'115-direct','rate_kib':round(rate/1024,2),'rate_kbps':round(rate*8/1000,2),'driver':'115 Open API → OSS','detail':'直连文件载荷限速；实际公网速率须实测'}
        return read_policy(g.ol, g.prefix)
    app.include_router(router)
