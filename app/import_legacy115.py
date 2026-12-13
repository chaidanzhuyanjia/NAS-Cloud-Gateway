"""One-time local transfer of the user's stopped legacy 115 Open authorization."""
import argparse
import json
import os
import re
import sqlite3
from pathlib import Path
from contextlib import closing
from . import settings
from .pan_tokens import Tokens
from .direct115 import NativeCloud

def extract(db, mount):
    rows=[]
    with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True)) as conn:
        conn.row_factory=sqlite3.Row
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            if not re.fullmatch(r'[A-Za-z0-9_]+',table):continue
            cols={r[1] for r in conn.execute('PRAGMA table_info("'+table+'")')}
            if not {'driver','mount_path','addition'}<=cols:continue
            for row in conn.execute('SELECT * FROM "'+table+'"'):
                if row['driver']!='115 Open' or row['mount_path'].rstrip('/')!=mount.rstrip('/'):continue
                if 'disabled' in cols and row['disabled']:continue
                rows.append(json.loads(row['addition']))
    if len(rows)!=1:raise ValueError('未找到唯一启用的115 Open挂载，请核对旧数据库及逻辑路径')
    a=rows[0]
    access,refresh,cid=a.get('access_token',''),a.get('refresh_token',''),str(a.get('root_folder_id','0'))
    if not isinstance(access,str) or not isinstance(refresh,str) or not refresh or not cid.isdecimal():
        raise ValueError('旧115授权或CID不完整')
    return access,refresh,cid

def run(database, mount=None):
    path=Path(os.environ.get('DB_PATH','/data/jobs.sqlite')).with_name('service-settings.json')
    cfg=settings.load(path)
    tokens=Tokens(path.with_name('pan115-tokens.json'))
    mount=mount or cfg['CLOUD_PREFIX']
    access,refresh,cid=extract(database,mount)
    cfg=settings.validate({**cfg,'CLOUD_BACKEND':'115','PAN115_ACCESS_TOKEN':access,'PAN115_REFRESH_TOKEN':refresh,'PAN115_ROOT_CID':cid})
    # Persist the original seed before any request that may rotate it.
    settings.save(path,cfg)
    if os.geteuid()==0:os.chown(path,10001,10001)
    try:
        cloud=NativeCloud(cfg,tokens=tokens)
        cloud.listing(cfg['CLOUD_PREFIX'],1)
        # Verify refresh ownership once, unless this seed has already rotated.
        row=tokens.state(access,refresh)
        if not row['expires']:
            tokens.access(access,refresh,rejected=row['access'])
            cloud.listing(cfg['CLOUD_PREFIX'],1)
        print('115授权已接管，账户、令牌刷新及目录读取成功；旧服务不得重启。')
    finally:
        if tokens.path.exists() and os.geteuid()==0:os.chown(tokens.path,10001,10001)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--database',type=Path,default=Path('/legacy/data.db'))
    p.add_argument('--mount',default=None)
    args=p.parse_args()
    try:run(args.database,args.mount)
    except Exception:
        raise SystemExit('导入或115只读核验失败：请检查旧数据库、挂载前缀和授权状态；勿重启旧服务、勿删除数据。')

if __name__=='__main__':main()
