"""Single gateway account; existing environment credentials bootstrap only."""
import base64
import binascii
import hashlib
import json
import secrets
from pathlib import Path
from .settings import save

ROUNDS = 600_000


def basic_credentials(header):
    try:
        scheme, token = header.split(None, 1)
        if scheme.lower() != 'basic':
            return '', ''
        raw = base64.b64decode(token, validate=True).decode('utf-8')
        username, sep, password = raw.partition(':')
        return (username, password) if sep else ('', '')
    except (ValueError, UnicodeError, binascii.Error):
        return '', ''


def digest(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, ROUNDS)


class Account:
    def __init__(self, path, username, password):
        self.path = Path(path)
        if self.path.exists():
            self.values = self.load()
            self.bootstrap = None
        else:
            if not username or not password:
                raise RuntimeError('请设置网关登录账号和密码')
            self.values = {'username': username}
            self.bootstrap = password.encode('utf-8')

    def load(self):
        value = json.loads(self.path.read_text(encoding='utf-8'))
        if (set(value) != {'username','salt','digest'} or not value['username']
                or len(bytes.fromhex(value['salt'])) != 16 or len(bytes.fromhex(value['digest'])) != 32):
            raise RuntimeError('账号配置损坏')
        return value

    def check(self, username, password):
        values = self.values
        user_ok = secrets.compare_digest(username.encode('utf-8'), values['username'].encode('utf-8'))
        if not user_ok or not password:
            return False
        if 'digest' not in values:
            boot = self.bootstrap
            return boot is not None and secrets.compare_digest(password.encode('utf-8'), boot)
        return secrets.compare_digest(digest(password,bytes.fromhex(values['salt'])),bytes.fromhex(values['digest']))

    def update(self, username, password):
        if not username or ':' in username or any(ord(c)<32 or ord(c)==127 for c in username):
            raise ValueError('用户名不能为空，且不能包含冒号或控制字符')
        if not password:
            raise ValueError('请输入自定义密码')
        salt = secrets.token_bytes(16)
        new = {'username':username,'salt':salt.hex(),'digest':digest(password,salt).hex()}
        save(self.path,new)
        self.values = new
        self.bootstrap = None
