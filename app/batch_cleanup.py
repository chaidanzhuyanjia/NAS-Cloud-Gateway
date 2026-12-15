"""Batch read-only verification and explicit, reversible host-side isolation.

The web service can only preview. The command line does not refresh tokens,
does not unlink originals, and does not offer permanent deletion.
"""
import argparse
import ctypes
import errno
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import closing, nullcontext
from pathlib import Path
from types import SimpleNamespace
from .host_cleanup import CleanupBlocked, locate_all, open_parent, host_open_handles, file_fp
from .cleanup_tasks import durable_save
from .migration_plan import MEDIA_SUFFIXES
from .native115 import APIError
from .pan_tokens import TokenUnavailable

CLOUD_STOP=(APIError,TokenUnavailable)

ID=re.compile(r'^[a-f0-9]{24}$')
ROOTS=('movies','TV')
MAX_BULK=5000

class SeedProtected(CleanupBlocked):
    pass

def valid_cleanup_path(rel, expanded=False):
    from .gateway import parts
    from .migration_plan import excluded
    seg=parts(rel)
    if not seg or Path(seg[-1]).suffix.lower() not in MEDIA_SUFFIXES:return False
    if not expanded:return len(seg)>=2 and seg[0] in ROOTS
    return not any(x.startswith('.') or excluded(x) or x.casefold()=='strm' for x in seg)

def ensure_aliases_unused(db,ident,aliases,cloud=None):
    # Also protect single-link sources and cloud targets. Called again under
    # the admission gate immediately before local filesystem mutations.
    names=set(aliases)
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True,timeout=10)) as c:
        for local,target,state in c.execute("select local,cloud,state from jobs where id!=? and state in ('queued','hashing','uploading','verifying','missed','blocked','interrupted','verified','seed_protected')",(ident,)):
            unfinished=state not in ('verified','seed_protected')
            if (local in names and (unfinished or len(names)>1)) or (unfinished and cloud is not None and target==cloud):
                raise CleanupBlocked('另有任务引用同一本地文件、硬链接或云端目标，请先处理该任务')


def verified_scope(db):
    # Snapshot only the exact verified job IDs; no filesystem or cloud calls.
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True,timeout=10)) as c:
        rows=c.execute("select id from jobs where state='verified' order by id limit ?",(MAX_BULK+1,)).fetchall()
    if len(rows)>MAX_BULK:raise CleanupBlocked('待释放任务超过5000项，请先处理部分任务')
    ids=[x[0] for x in rows]
    return ids,hashlib.sha256('\n'.join(ids).encode()).hexdigest()

def cleanup_failure(exc):
    # Only controlled messages and error categories; no upstream URLs/secrets.
    from .native115 import DirectoryChanged
    import httpx
    if isinstance(exc,(CleanupBlocked,DirectoryChanged,*CLOUD_STOP)):return str(exc)
    if isinstance(exc,httpx.HTTPStatusError):return '上游服务HTTP '+str(exc.response.status_code)+'；检查QB或115连接'
    if isinstance(exc,httpx.HTTPError):return 'QB或115网络连接失败；源文件保留'
    if isinstance(exc,FileNotFoundError):return '任务关联的本地文件或目录不存在；源文件保留'
    if isinstance(exc,PermissionError):return '本地目录或文件访问权限不足；源文件保留'
    if isinstance(exc,ValueError) and str(exc) in ('115直链主机未授权','115文件提取码未确认','115下载文件身份未确认','115未返回直链','115目标文件不存在','115目标目录不存在，请先创建','选中任务缺少已核验证据','正在进行安全清理，请等待完成','不允许符号链接','路径越界'):
        return str(exc)
    return '清理检查失败（'+type(exc).__name__+'）；请查看清理容器日志'

def select_rows(db,ids,*,allow_missing=False):
    if not ids or len(ids)>50 or len(set(ids))!=len(ids) or any(not ID.fullmatch(x) for x in ids):
        raise ValueError('每批1至50条独立的已核验任务')
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True)) as c:
        c.row_factory=sqlite3.Row
        rows=[]
        for ident in ids:
            row=c.execute("""select j.id,j.local,j.cloud,e.local_fp,e.sha1,e.cloud_path,e.cloud_base
                from jobs j join evidence e on j.id=e.job_id
                where j.id=? and j.state='verified'""",(ident,)).fetchone()
            if row is None:
                if not allow_missing:raise CleanupBlocked('选中任务缺少已核验证据')
                old=c.execute('select local from jobs where id=?',(ident,)).fetchone()
                rows.append({'id':ident,'local':old['local'] if old else '', 'missing_evidence':True})
            else:rows.append(dict(row))
        return rows

def check(g,row,roots,qb,*,full_hash=False):
    from .gateway import safe_local,parts,fingerprint,cloudpath,remote_sha1,sha1_file
    from .cleanup_review import associate
    from .qb_index import references
    seg=parts(row['local'])
    if len(seg)<2 or seg[0] not in roots or Path(seg[-1]).suffix.lower() not in MEDIA_SUFFIXES:
        raise CleanupBlocked('仅支持批准的影音目录及文件')
    target=safe_local(g.root,row['local']);fp=fingerprint(target)
    if list(fp)!=json.loads(row['local_fp']) or not re.fullmatch('[0-9a-f]{40}',row['sha1']):
        raise CleanupBlocked('本地文件或核验证据已变化')
    cp=cloudpath(g.prefix,row['cloud'])
    if row['cloud_path']!=cp or row['cloud_base']!=g.ol.base:
        raise CleanupBlocked('云端账户或路径已变化')
    remote=g.ol.get(cp)
    if remote.get('is_dir') is not False or remote.get('size')!=fp[2] or remote_sha1(remote)!=row['sha1']:
        raise CleanupBlocked('云端SHA-1或大小不符')
    if references(qb,fp[:2],[target]):raise SeedProtected('已迁移·QB引用保护，保留本地做种文件')
    before,aliases=(fp,[target]) if fp[-1]==1 else locate_all([g.root],target)
    if before!=fp:raise CleanupBlocked('本地状态变化')
    if references(qb,fp[:2],aliases):raise SeedProtected('已迁移·QB引用保护，保留全部关联硬链接')
    if any(not valid_cleanup_path(p.relative_to(g.root).as_posix(),True) for p in aliases):
        raise CleanupBlocked('存在非影音或受保护目录硬链接')
    strm=associate(g,row['cloud'],g.settings['STRM_SCAN_DIR'])
    if not strm['complete'] or not strm['matches']:raise CleanupBlocked('未完整确认对应STRM')
    if full_hash and sha1_file(target)!=row['sha1']:raise CleanupBlocked('本地SHA-1变化')
    if fingerprint(target)!=fp:raise CleanupBlocked('本地状态变化')
    return {'id':row['id'],'local':row['local'],'cloud':row['cloud'],'fp':list(fp),
            'paths':[p.relative_to(g.root).as_posix() for p in aliases],
            'strm':strm['matches'],'bytes':fp[2],'state':'candidate',
            'sha1':row['sha1'],'cloud_path':cp,'cloud_base':row['cloud_base']}

def preview(g,ids,db,*,fresh=False,full_hash=False):
    from .qb_index import get
    from .gateway import log_safe_failure
    rows=select_rows(db,ids,allow_missing=True);roots=[x for x in ROOTS if (g.root/x).is_dir()]
    qb=get(g.settings,fresh=fresh)
    results=[];seen=set()
    for row in rows:
        try:
            if row.get('missing_evidence'):raise CleanupBlocked('该任务缺少有效核验证据，请重新核验')
            item=check(g,row,roots,qb,full_hash=full_hash)
            ensure_aliases_unused(db,item['id'],item['paths'],item['cloud'])
            inode=tuple(item['fp'][:2])
            if inode in seen:raise CleanupBlocked('同inode已有候选项，避免重复移动')
            seen.add(inode);results.append(item)
        except CLOUD_STOP:raise
        except SeedProtected as exc:results.append({'id':row['id'],'local':row['local'],'state':'seed_protected','detail':str(exc)})
        except CleanupBlocked as exc:results.append({'id':row['id'],'local':row['local'],'state':'blocked','detail':str(exc)})
        except Exception as exc:
            log_safe_failure('batch-cleanup',exc)
            results.append({'id':row['id'],'local':row['local'],'state':'blocked','detail':cleanup_failure(exc)})
    return results

def rename_no_replace(src,dst):
    # Linux atomic rename, no copy fallback and no replacement of an existing entry.
    fn=ctypes.CDLL(None,use_errno=True).renameat2
    fn.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
    fn.restype=ctypes.c_int
    a=open_parent(src)
    try:
        b=open_parent(dst)
        try:
            if fn(a,os.fsencode(src.name),b,os.fsencode(dst.name),1):
                code=ctypes.get_errno()
                raise OSError(code,os.strerror(code))
            os.fsync(a);os.fsync(b)
        finally:os.close(b)
    finally:os.close(a)

def safe_dir(p):
    p=Path(p)
    if p.resolve(strict=True)!=p or not p.is_dir():raise CleanupBlocked('隔离目录无效')
    return p

def private_dir(p):
    p.mkdir(mode=0o700,exist_ok=True)
    safe_dir(p)
    st=p.stat()
    if st.st_uid!=os.geteuid() or st.st_mode & 0o077:raise CleanupBlocked('隔离目录须为当前用户独占0700')

def move_batch(g,ids,db,*,writers_paused,playback_confirmed,batch_id=None,automated=False,authorization_check=None):
    from .gateway import safe_local,fingerprint
    from .qb_index import get,references
    if automated and not callable(authorization_check):raise CleanupBlocked('自动释放必须有实时授权检查')
    if automated:authorization_check()
    if not writers_paused or not (playback_confirmed or automated):
        raise CleanupBlocked('须暂停相关写入并确认云端播放抽检')
    # The CLI must be run with gateway stopped and with no competing writers.
    results=preview(g,ids,db,fresh=True,full_hash=True)
    good=[x for x in results if x['state']=='candidate']
    if len(results)==1 and results[0]['state']=='seed_protected':raise SeedProtected(results[0]['detail'])
    if not good or len(good)!=len(results):
        reasons=list(dict.fromkeys(x.get('detail','未通过') for x in results if x['state']!='candidate'))[:3]
        raise CleanupBlocked('未移动：'+'；'.join(reasons))
    root=safe_dir(g.root)
    if automated:
        from .isolation_release import check_ranges
        for item in good:
            if len(set(item['paths']))!=item['fp'][-1] or item['local'] not in item['paths'] or any(not valid_cleanup_path(rel,True) for rel in item['paths']):raise CleanupBlocked('硬链接清单不完整或包含受保护路径')
            ensure_aliases_unused(db,item['id'],item['paths'],item['cloud'])
            src=safe_local(root,item['local']);remote=g.ol.get(item['cloud_path'])
            check_ranges(g,item,remote,src,item['bytes'])
            if fingerprint(src)!=tuple(item['fp']):raise CleanupBlocked('读取期间本地文件变化')
    qb=get(g.settings,fresh=True)
    guard=getattr(g,'admission_guard',None)
    with guard() if guard else nullcontext():
        for item in good:ensure_aliases_unused(db,item['id'],item['paths'],item['cloud'])
        if automated:authorization_check()
        q=root/'.nas115-isolation'
        private_dir(q)
        ident=batch_id or secrets.token_hex(12)
        if not ID.fullmatch(ident):raise CleanupBlocked('隔离编号无效')
        folder=q/ident
        if folder.exists():raise CleanupBlocked('隔离批次已存在；禁止重复执行')
        private_dir(folder)
        journal=folder/'manifest.json'
        plan={'version':1,'id':ident,'state':'moving','items':good,'moves':[],'expanded_aliases':True}
        for item in good:
            for rel in item['paths']:
                src=safe_local(root,rel)
                dest=folder/'files'/rel
                dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                safe_dir(dest.parent)
                if fingerprint(src)!=tuple(item['fp']) or src.stat().st_dev!=dest.parent.stat().st_dev:
                    raise CleanupBlocked('文件变化或不在同一文件系统')
                plan['moves'].append({'src':rel,'dst':dest.relative_to(folder).as_posix(),'fp':item['fp'],'state':'pending'})
        durable_save(journal,plan)
        try:
            for item in good:
                # Refresh QB before moving, never authorize execution using preview cache.
                if references(qb,item['fp'][:2],[safe_local(root,rel) for rel in item['paths']]) or host_open_handles(tuple(item['fp'])):
                    raise CleanupBlocked('存在QB引用或打开句柄')
            for move in plan['moves']:
                if automated:authorization_check()
                src=safe_local(root,move['src']);dst=folder/move['dst']
                fp=fingerprint(src);expected=tuple(move['fp'])
                # rename changes ctime of all hardlinks, preserve dev/ino/size/mtime/nlink.
                if fp[:4]!=expected[:4] or fp[-1]!=expected[-1]:raise CleanupBlocked('隔离前文件状态变化')
                move['state']='moving';durable_save(journal,plan)
                rename_no_replace(src,dst)
                move['state']='isolated';durable_save(journal,plan)
            plan['state']='isolated';durable_save(journal,plan)
        except BaseException:
            plan['state']='interrupted';durable_save(journal,plan)
            raise
        return {'id':ident,'state':'isolated','files':len(plan['moves']),'released_bytes':0}


def restore(root,ident,*,writers_paused):
    from .gateway import safe_local,fingerprint,parts
    if not writers_paused or not ID.fullmatch(ident):raise CleanupBlocked('恢复须暂停相关写入并指定批次编号')
    root=safe_dir(root);folder=root/'.nas115-isolation'/ident
    for p in (folder.parent,folder):
        safe_dir(p);st=p.stat()
        if st.st_uid!=os.geteuid() or st.st_mode & 0o077:raise CleanupBlocked('隔离记录目录权限异常')
    path=folder/'manifest.json'
    if path.is_symlink():raise CleanupBlocked('隔离记录异常')
    plan=json.loads(path.read_text())
    if plan.get('version')!=1 or plan.get('id')!=ident:raise CleanupBlocked('隔离记录异常')
    if plan.get('state') not in ('isolated','interrupted','restoring','restored','moving'):raise CleanupBlocked('该批次已进入释放流程，不能完整恢复')
    plan['state']='restoring';durable_save(path,plan)
    for move in reversed(plan['moves']):
        rel=move['src'];seg=parts(rel)
        if not valid_cleanup_path(rel,plan.get('expanded_aliases') is True) or move['dst']!='files/'+rel:raise CleanupBlocked('隔离路径异常')
        src=safe_local(root,rel);dst=safe_local(folder,move['dst'])
        expected=tuple(move['fp'])
        if src.exists() and not dst.exists() and fingerprint(src)[:4]==expected[:4]:
            move['state']='restored';durable_save(path,plan);continue
        if src.exists() or src.is_symlink() or not dst.exists() or fingerprint(dst)[:4]!=expected[:4] or fingerprint(dst)[-1]!=expected[-1]:
            raise CleanupBlocked('原位置已占用、隔离文件变化或中断状态不明；禁止覆盖')
        safe_dir(src.parent)
        move['state']='restoring';durable_save(path,plan)
        rename_no_replace(dst,src)
        move['state']='restored';durable_save(path,plan)
    plan['state']='restored';durable_save(path,plan)
    return {'id':ident,'state':'restored'}

def context(root,db,*,live_tokens=False):
    from . import settings
    from .pan_tokens import Tokens
    from .direct115 import NativeCloud
    p=Path(db);cfg=settings.load(p.with_name('service-settings.json'))
    tokens=None
    if live_tokens:
        from .token_broker import ReadOnlyTokens
        tokens=ReadOnlyTokens(p.with_name('pan115-tokens.json'))
    else:
        state=Tokens(p.with_name('pan115-tokens.json')).state(cfg['PAN115_ACCESS_TOKEN'],cfg['PAN115_REFRESH_TOKEN'])
        if state['pending'] or not state['access'] or (state['expires'] and state['expires']<=time.time()+60):
            raise CleanupBlocked('授权不可用；须先用原网关恢复授权，隔离工具不会刷新')
        cfg={**cfg,'PAN115_ACCESS_TOKEN':state['access'],'PAN115_REFRESH_TOKEN':''}
    mapped=Path(cfg['QB_MOUNT_PREFIX'])
    if cfg['QB_MOUNT_PREFIX'] and mapped.is_relative_to('/media'):
        cfg['QB_MOUNT_PREFIX']=str(root/mapped.relative_to('/media'))
    return SimpleNamespace(root=root,prefix=cfg['CLOUD_PREFIX'],ol=NativeCloud(cfg,tokens=tokens),settings=cfg,db=p)

def main():
    p=argparse.ArgumentParser(description='批量核验与可恢复隔离；不会永久删除')
    p.add_argument('action',choices=['preview','isolate','restore'])
    p.add_argument('ids',nargs='+')
    p.add_argument('--root',type=Path,default=Path('/work'))
    p.add_argument('--db',type=Path,default=Path('/data/jobs.sqlite'))
    p.add_argument('--writers-paused',action='store_true')
    p.add_argument('--playback-confirmed',action='store_true')
    a=p.parse_args()
    try:
        if a.action=='restore':
            if len(a.ids)!=1:raise ValueError('恢复须指定一个隔离批次')
            result=restore(a.root,a.ids[0],writers_paused=a.writers_paused)
        else:
            g=context(safe_dir(a.root),a.db)
            if a.action=='preview':result=preview(g,a.ids,a.db,fresh=True)
            else:result=move_batch(g,a.ids,a.db,writers_paused=a.writers_paused,playback_confirmed=a.playback_confirmed)
        print(json.dumps(result,ensure_ascii=False,indent=2))
    except (CleanupBlocked,ValueError,OSError) as exc:
        from .gateway import log_safe_failure
        log_safe_failure('isolation-cli',exc)
        raise SystemExit(str(exc) if type(exc) is CleanupBlocked else '隔离操作未完成；保留记录及文件，勿盲目重试') from None

if __name__=='__main__':main()
