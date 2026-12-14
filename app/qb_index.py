"""Bounded read-only torrent inode index. Never change qBittorrent tasks."""
import hashlib
import json
import stat
import threading
import time
from pathlib import Path, PurePosixPath
import httpx

_cache={}
_lock=threading.Lock()

class QBIndexError(ValueError):
    pass

def build(config, transport=None):
    from .gateway import parts,safe_local
    base=config.get('QB_URL','').rstrip('/')
    prefix=PurePosixPath(config.get('QB_PATH_PREFIX',''))
    mount=config.get('QB_MOUNT_PREFIX','')
    if not all((base,prefix.is_absolute(),mount,config.get('QB_USERNAME'),config.get('QB_PASSWORD'))):
        raise QBIndexError('qBittorrent 或路径映射未配置')
    root=Path(mount)
    if not root.is_absolute() or root.resolve(strict=True)!=root or not root.is_dir():raise QBIndexError('QB映射根目录不可用')
    index=set();paths=set();scopes=set();ignored=missing=0
    with httpx.Client(transport=transport,timeout=30,follow_redirects=False,trust_env=False) as c:
        r=c.post(base+'/api/v2/auth/login',data={'username':config['QB_USERNAME'],'password':config['QB_PASSWORD']},headers={'Referer':base+'/'})
        r.raise_for_status()
        if r.text.strip()!='Ok.':raise QBIndexError('QB认证失败')
        r=c.get(base+'/api/v2/torrents/info');r.raise_for_status();rows=r.json()
        if not isinstance(rows,list):raise QBIndexError('QB列表异常')
        for t in rows:
            save=PurePosixPath(t['save_path']);content=PurePosixPath(t['content_path'])
            if not save.is_absolute() or not content.is_absolute() or '..' in save.parts or '..' in content.parts:
                raise QBIndexError('QB路径异常')
            # Both paths wholly outside the configured mapping. Isolation must additionally
            # locate every hardlink, so a hidden cross-directory alias cannot be discarded.
            if not any(x.is_relative_to(prefix) or prefix.is_relative_to(x) for x in (save,content)):
                ignored+=1;continue
            # Protect the reported content path as well as the file list. A
            # torrent can be renamed or have data in an alternate location.
            # Do not treat a shared save directory itself as a torrent root.
            if content.is_relative_to(prefix) and content!=prefix and content!=save:
                scope=safe_local(root,content.relative_to(prefix).as_posix())
                scopes.add(str(scope))
            r=c.get(base+'/api/v2/torrents/files',params={'hash':t['hash']});r.raise_for_status();files=r.json()
            if not isinstance(files,list) or not files:raise QBIndexError('QB文件列表异常')
            for f in files:
                rel=parts(f['name'])
                if not rel or f['name'].startswith('/'):raise QBIndexError('QB相对路径异常')
                raw=save.joinpath(*rel)
                if not raw.is_relative_to(prefix):
                    if content.is_relative_to(prefix):raise QBIndexError('QB文件映射不完整')
                    continue
                relative=raw.relative_to(prefix).as_posix()
                present=False
                # qBittorrent may append .!qB while downloading. Protect both
                # names even if neither currently exists. A missing expected
                # directory entry has no inode to index, but remains reserved.
                for name in (relative,relative+'.!qB'):
                    q=safe_local(root,name);paths.add(str(q))
                    try:st=q.stat()
                    except FileNotFoundError:continue
                    except PermissionError:raise QBIndexError('QB任务文件读取权限不足') from None
                    if not stat.S_ISREG(st.st_mode):raise QBIndexError('QB文件类型异常')
                    present=True;index.add((st.st_dev,st.st_ino))
                if not present:missing+=1
    return {'inodes':index,'paths':paths,'scopes':scopes,'ignored':ignored,'missing':missing}

def references(index,inode,paths=()):
    # Compare both inode aliases and original names, including names missing
    # during an earlier scan or during isolation. No external network access.
    if tuple(inode) in index['inodes']:return True
    for path in paths:
        p=Path(path)
        if str(p) in index.get('paths',()):return True
        if any(p.is_relative_to(scope) for scope in index.get('scopes',())):return True
    return False

def get(config, *, fresh=False):
    key=hashlib.sha256(json.dumps([config.get(k,'') for k in ('QB_URL','QB_USERNAME','QB_PASSWORD','QB_PATH_PREFIX','QB_MOUNT_PREFIX')]).encode()).hexdigest()
    with _lock:
        now=time.monotonic();hit=_cache.get(key)
        if not fresh and hit and hit[0]>now:return hit[1]
        from .host_cleanup import CleanupBlocked
        from .gateway import log_safe_failure
        try:result=build(config)
        except QBIndexError as exc:raise CleanupBlocked(str(exc)) from None
        except Exception as exc:
            log_safe_failure('qb-index',exc)
            reason=('HTTP '+str(exc.response.status_code)) if isinstance(exc,httpx.HTTPStatusError) else type(exc).__name__
            raise CleanupBlocked('QB安全索引失败（'+reason+'），请检查认证、目录映射及任务路径') from None
        _cache.clear();_cache[key]=(time.monotonic()+300,result)
        return result

def guard(p,config,*,fresh=False):
    from .gateway import fingerprint,log_safe_failure
    try:
        fp=fingerprint(p);data=get(config,fresh=fresh)
        if references(data,fp[:2],[p]):return 'qBittorrent 任务仍引用该文件；禁止清理'
        if fingerprint(p)!=fp:return '文件状态变化；禁止清理'
        return '当前任务列表未发现同 inode；仍需全部硬链接、STRM及执行前实时验证'
    except Exception as exc:
        log_safe_failure('qb-index',exc)
        return 'qBittorrent 检查失败或路径映射不完整；禁止清理'
