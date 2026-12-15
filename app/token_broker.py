"""Private gateway-owned refresh broker; cleanup only reads token state.

No TCP listener, no token values in the protocol, and no writable /data
mount in the cleanup container. Refreshes remain serialized by Tokens.
"""
import hashlib
import json
import os
import re
import socket
import socketserver
import stat
import threading
import time
from pathlib import Path
from .pan_tokens import Tokens, TokenUnavailable


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def socket_path(path):
    return Path(path).with_name('pan115-refresh.sock')


class ReadOnlyTokens(Tokens):
    def access(self, access, refresh, *, rejected=None, transport=None):
        # Read the latest atomic state on every API call, not a batch snapshot.
        row=self.state(access,refresh)
        expired=row['expires'] and row['expires']<=time.time()+60
        if not row['pending'] and row['access'] and not expired and rejected!=row['access']:
            return row['access']
        if not refresh and not row['refresh']:
            raise TokenUnavailable('115授权已失效且无续期令牌，请更新授权')
        request={'seed':row['seed'],'rejected':digest(rejected) if rejected else ''}
        try:
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
                s.settimeout(45);s.connect(str(socket_path(self.path)))
                s.sendall(json.dumps(request).encode()+b'\n')
                with s.makefile('rb') as f:raw=f.readline(512)
            response=json.loads(raw)
            if response.get('ok') is not True:
                raise TokenUnavailable('115授权续期未成功，请在设置中检查授权')
        except (OSError,ValueError,AttributeError) as exc:
            if isinstance(exc,TokenUnavailable):raise
            raise TokenUnavailable('115续期服务未确认结果；本地资源保留') from None
        row=self.state(access,refresh)
        if row['pending'] or not row['access'] or (row['expires'] and row['expires']<=time.time()+60) or row['access']==rejected:
            raise TokenUnavailable('115续期后仍无有效新令牌，请检查授权')
        return row['access']


class RefreshBroker:
    def __init__(self,path,refresh):
        self.path=socket_path(path)
        if self.path.exists() or self.path.is_symlink():
            st=self.path.lstat()
            if not stat.S_ISSOCK(st.st_mode) or st.st_uid!=os.geteuid():
                raise RuntimeError('unexpected refresh socket')
            # Never unlink a running server.
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as probe:
                probe.settimeout(1)
                try:probe.connect(str(self.path))
                except ConnectionRefusedError:pass
                else:raise RuntimeError('refresh broker already running')
            self.path.unlink()
        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.request.settimeout(3)
                try:
                    raw=self.rfile.readline(512)
                    m=json.loads(raw)
                    if set(m)!= {'seed','rejected'} or not isinstance(m['seed'],str) or not re.fullmatch('[0-9a-f]{64}',m['seed']) or not isinstance(m['rejected'],str) or (m['rejected'] and not re.fullmatch('[0-9a-f]{64}',m['rejected'])):
                        raise ValueError('invalid request')
                    refresh(m['seed'],m['rejected'])
                    result={'ok':True}
                except Exception:
                    result={'ok':False}
                try:self.wfile.write(json.dumps(result).encode()+b'\n')
                except OSError:pass
        self.server=socketserver.UnixStreamServer(str(self.path),Handler,bind_and_activate=False)
        try:
            self.server.server_bind();os.chmod(self.path,0o600);self.server.server_activate()
        except BaseException:
            self.server.server_close()
            raise
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
        self.path.unlink(missing_ok=True)


def refresh_current(manager, values, seed, rejected, *, transport=None):
    a,b=values['PAN115_ACCESS_TOKEN'],values['PAN115_REFRESH_TOKEN']
    row=manager.state(a,b)
    if row['seed']!=seed:
        raise TokenUnavailable('115授权配置已变化，请重新提交清理')
    # A concurrent refresh may already have replaced the rejected token.
    old=row['access'] if rejected and digest(row['access'])==rejected else None
    return manager.access(a,b,rejected=old,transport=transport)
