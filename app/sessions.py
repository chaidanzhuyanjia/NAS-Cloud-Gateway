"""Persistent revocable gateway sessions, storing only SHA-256 token hashes."""
import hashlib
import json
import re
import secrets
import sqlite3
import time
import threading
import os
from pathlib import Path
from contextlib import closing

COOKIE='nas_gateway_session'
REMEMBER_SECONDS=30*24*3600
SHORT_SECONDS=12*3600
TOKEN=re.compile(r'^[A-Za-z0-9_-]{43}$')

def account_version(account):
    # Bind to the existing account credential version (including bootstrap).
    h=hashlib.sha256(json.dumps(account.values,sort_keys=True).encode())
    if account.bootstrap is not None:h.update(account.bootstrap)
    return h.hexdigest()

def token_hash(token):
    return hashlib.sha256(token.encode('ascii')).hexdigest()

class Sessions:
    def __init__(self,path,clock=time.time):
        self.path=Path(path);self.clock=clock
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW if hasattr(os,'O_NOFOLLOW') else os.O_CREAT|os.O_RDWR,0o600)
        os.close(fd)
        if os.name=='posix':os.chmod(self.path,0o600)
        with closing(self.db()) as c:
            c.execute('create table if not exists sessions(token_hash text primary key, version text not null, expires real not null, created real not null)')
        self.guard=threading.Lock();self.failures=[]
    def db(self):
        return sqlite3.connect(str(self.path),timeout=10,isolation_level=None)
    def login(self,account,username,password,remember,previous=None):
        # Bound account-wide failed attempts; no trusted forwarded IP required.
        with self.guard:
            now=self.clock()
            self.failures=[x for x in self.failures if x>now-60]
            if len(self.failures)>=8:raise PermissionError('登录尝试过多，请一分钟后再试')
            if not account.check(username,password):
                self.failures.append(now);return None
            self.failures.clear()
            token=secrets.token_urlsafe(32)
            age=REMEMBER_SECONDS if remember else SHORT_SECONDS
            with closing(self.db()) as c:
                c.execute('begin immediate')
                try:
                    version=account_version(account)
                    c.execute('delete from sessions where expires<=? or version!=?',(now,version))
                    if isinstance(previous,str) and TOKEN.fullmatch(previous):
                        c.execute('delete from sessions where token_hash=?',(token_hash(previous),))
                    c.execute('insert into sessions values(?,?,?,?)',(token_hash(token),version,now+age,now))
                    c.execute('delete from sessions where token_hash in (select token_hash from sessions order by created desc,rowid desc limit -1 offset 32)')
                    c.commit()
                except BaseException:
                    c.rollback();raise
            return token,age
    def valid(self,token,account):
        if not isinstance(token,str) or not TOKEN.fullmatch(token):return False
        with closing(self.db()) as c:
            return c.execute('select 1 from sessions where token_hash=? and version=? and expires>?',(token_hash(token),account_version(account),self.clock())).fetchone() is not None
    def revoke(self,token):
        if isinstance(token,str) and TOKEN.fullmatch(token):
            with closing(self.db()) as c:c.execute('delete from sessions where token_hash=?',(token_hash(token),))
    def revoke_all(self):
        with closing(self.db()) as c:c.execute('delete from sessions')
