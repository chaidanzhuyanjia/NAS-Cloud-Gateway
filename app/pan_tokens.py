"""Rotate the exclusively owned 115 authorization; persist uncertain refreshes."""
import hashlib
import json
import threading
import time
from pathlib import Path
import httpx
from .settings import save

REFRESH_URL = 'https://passportapi.115.com/open/refreshToken'


class TokenUnavailable(ValueError):
    """Authorization cannot safely be used or refreshed."""


class Tokens:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()

    def state(self, access, refresh):
        seed = hashlib.sha256(json.dumps([access, refresh]).encode()).hexdigest()
        if self.path.exists():
            row = json.loads(self.path.read_text(encoding='utf-8'))
            if row.get('seed') == seed:
                return row
        return {'seed': seed, 'access': access, 'refresh': refresh, 'expires': 0, 'pending': False}

    def access(self, access, refresh, *, rejected=None, transport=None):
        with self.lock:
            row = self.state(access, refresh)
            if row['pending']:
                raise TokenUnavailable('115刷新结果不明确，请重新授权并保存新的令牌')
            expired = row['expires'] and row['expires'] <= time.time()+60
            if row['access'] and not expired and (rejected is None or rejected != row['access']):
                return row['access']
            if not row['refresh']:
                raise TokenUnavailable('115授权已失效，请更新令牌')
            # Persist uncertainty before consuming a potentially single-use token.
            save(self.path, {**row, 'pending': True})
            try:
                with httpx.Client(transport=transport, timeout=30, follow_redirects=False, trust_env=False) as client:
                    r = client.post(REFRESH_URL, data={'refresh_token': row['refresh']})
                    r.raise_for_status(); body = r.json()
                d = body.get('data')
                if body.get('code') != 0 or body.get('error') or not isinstance(d, dict):
                    raise ValueError('刷新未成功')
                a, b, seconds = d.get('access_token'), d.get('refresh_token'), d.get('expires_in')
                if not all(isinstance(x, str) and x and not any(ord(c)<33 for c in x) for x in (a,b)) or type(seconds) is not int or seconds <= 0:
                    raise ValueError('刷新响应不完整')
                save(self.path, {'seed':row['seed'],'access':a,'refresh':b,'expires':time.time()+seconds,'pending':False})
                return a
            except (httpx.ConnectTimeout,httpx.ConnectError,httpx.PoolTimeout):
                # No established HTTP request: preserve the original seed for a later explicit request.
                save(self.path,{**row,'pending':False})
                raise TokenUnavailable('115刷新连接失败，未确认发送请求；可重新检查连接') from None
            except (OSError, ValueError, httpx.HTTPError, AttributeError, TypeError):
                raise TokenUnavailable('115刷新未确认，请重新授权；未自动重复刷新') from None
