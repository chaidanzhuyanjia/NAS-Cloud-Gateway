"""Bounded read-only torrent inode index. Never change qBittorrent tasks."""
import hashlib
import json
import stat
import threading
import time
from pathlib import PurePosixPath
import httpx

_cache={}
_lock=threading.Lock()

def build(config, transport=None):
    from .gateway import parts,safe_local
    base=config.get('QB_URL','').rstrip('/')
    prefix=PurePosixPath(config.get('QB_PATH_PREFIX',''))
    mount=config.get('QB_MOUNT_PREFIX','')
    if not all((base,prefix.is_absolute(),mount,config.get('QB_USERNAME'),config.get('QB_PASSWORD'))):
        raise ValueError('qBittorrent 或路径映射未配置')
    index=set();ignored=0
    with httpx.Client(transport=transport,timeout=30,follow_redirects=False,trust_env=False) as c:
        r=c.post(base+'/api/v2/auth/login',data={'username':config['QB_USERNAME'],'password':config['QB_PASSWORD']},headers={'Referer':base+'/'})
        r.raise_for_status()
        if r.text.strip()!='Ok.':raise ValueError('QB认证失败')
        r=c.get(base+'/api/v2/torrents/info');r.raise_for_status();rows=r.json()
        if not isinstance(rows,list):raise ValueError('QB列表异常')
        for t in rows:
            save=PurePosixPath(t['save_path']);content=PurePosixPath(t['content_path'])
            if not save.is_absolute() or not content.is_absolute() or '..' in save.parts or '..' in content.parts:
                raise ValueError('QB路径异常')
            # Both paths wholly outside the configured mapping. Isolation must additionally
            # locate every hardlink, so a hidden cross-directory alias cannot be discarded.
            if not any(x.is_relative_to(prefix) or prefix.is_relative_to(x) for x in (save,content)):
                ignored+=1;continue
            r=c.get(base+'/api/v2/torrents/files',params={'hash':t['hash']});r.raise_for_status();files=r.json()
            if not isinstance(files,list) or not files:raise ValueError('QB文件列表异常')
            for f in files:
                rel=parts(f['name'])
                if not rel or f['name'].startswith('/'):raise ValueError('QB相对路径异常')
                raw=save.joinpath(*rel)
                if not raw.is_relative_to(prefix):
                    if content.is_relative_to(prefix):raise ValueError('QB文件映射不完整')
                    continue
                q=safe_local(mount,raw.relative_to(prefix).as_posix())
                st=q.stat()
                if not stat.S_ISREG(st.st_mode):raise ValueError('QB文件类型异常')
                index.add((st.st_dev,st.st_ino))
    return {'inodes':index,'ignored':ignored}

def get(config, *, fresh=False):
    key=hashlib.sha256(json.dumps([config.get(k,'') for k in ('QB_URL','QB_USERNAME','QB_PASSWORD','QB_PATH_PREFIX','QB_MOUNT_PREFIX')]).encode()).hexdigest()
    with _lock:
        now=time.monotonic();hit=_cache.get(key)
        if not fresh and hit and hit[0]>now:return hit[1]
        result=build(config)
        _cache.clear();_cache[key]=(time.monotonic()+300,result)
        return result

def guard(p,config,*,fresh=False):
    from .gateway import fingerprint,log_safe_failure
    try:
        fp=fingerprint(p);data=get(config,fresh=fresh)
        if fp[:2] in data['inodes']:return 'qBittorrent 任务仍引用该文件；禁止清理'
        if fingerprint(p)!=fp:return '文件状态变化；禁止清理'
        return '当前任务列表未发现同 inode；仍需全部硬链接、STRM及执行前实时验证'
    except Exception as exc:
        log_safe_failure('qb-index',exc)
        return 'qBittorrent 检查失败或路径映射不完整；禁止清理'
