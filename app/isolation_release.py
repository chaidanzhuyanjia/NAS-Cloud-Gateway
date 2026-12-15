"""Irreversible release of explicit, previously isolated files only."""
import json
import os
from pathlib import Path
from collections import Counter
from contextlib import nullcontext
from .batch_cleanup import ID,ROOTS,safe_dir,valid_cleanup_path,ensure_aliases_unused
from .cleanup_tasks import durable_save
from .host_cleanup import CleanupBlocked,open_parent,file_fp,host_open_handles

def load_manifest(root,ident):
    if not isinstance(ident,str) or not ID.fullmatch(ident):raise CleanupBlocked('批次无效')
    folder=Path(root)/'.nas115-isolation'/ident
    for p in (folder.parent,folder):
        safe_dir(p);st=p.stat()
        if st.st_uid!=os.geteuid() or st.st_mode & 0o077:raise CleanupBlocked('隔离目录权限异常')
    path=folder/'manifest.json'
    if path.is_symlink():raise CleanupBlocked('隔离记录无效')
    row=json.loads(path.read_text())
    if row.get('version')!=1 or row.get('id')!=ident:raise CleanupBlocked('隔离记录无效')
    return folder,path,row

def check_ranges(g,item,remote,dest,size):
    import httpx
    url,_=g.ol.link(item['cloud_path'],metadata=remote)
    with dest.open('rb') as local,httpx.Client(timeout=20,trust_env=False,follow_redirects=False) as client:
        for start in sorted({0,max(0,size-4096)}):
            local.seek(start);expected=local.read(min(4096,size-start))
            end=start+len(expected)-1
            with client.stream('GET',url,headers={'Range':f'bytes={start}-{end}','Accept-Encoding':'identity'}) as resp:
                if resp.status_code!=206 or resp.headers.get('Content-Range')!=f'bytes {start}-{end}/{size}':raise CleanupBlocked('云端实际读取未通过')
                received=bytearray()
                for chunk in resp.iter_bytes(chunk_size=4096):
                    received.extend(chunk)
                    if len(received)>len(expected):raise CleanupBlocked('云端读取范围异常')
                if received!=expected:raise CleanupBlocked('云端数据与本地不一致')

def release(g,ident,*,writers_paused,playback_confirmed,confirmed,automated=False,authorization_check=None):
    from .gateway import safe_local,parts,fingerprint,remote_sha1,sha1_file,cloudpath
    from .cleanup_review import associate
    from .qb_index import get,references
    if automated and not callable(authorization_check):raise CleanupBlocked('自动释放必须有实时授权检查')
    if automated:authorization_check()
    if not (writers_paused and (playback_confirmed or automated) and confirmed):raise CleanupBlocked('请完成释放空间的二次确认')
    root=safe_dir(g.root);folder,journal,plan=load_manifest(root,ident)
    if plan.get('state')!='isolated':raise CleanupBlocked('仅允许释放完整隔离的批次，不自动续删')
    items=plan['items'];moves=plan['moves']
    if not items or not moves:raise CleanupBlocked('隔离记录为空')
    if automated and (len(items)!=1 or len(moves)!=items[0]['fp'][-1] or (len(moves)>1 and plan.get('expanded_aliases') is not True)):raise CleanupBlocked('自动释放硬链接清单不完整')
    qb=get(g.settings,fresh=True);groups={}
    for m in moves:
        rel=m['src'];seg=parts(rel)
        if not valid_cleanup_path(rel,plan.get('expanded_aliases') is True) or m['dst']!='files/'+rel or m.get('state')!='isolated':raise CleanupBlocked('隔离路径或状态异常')
        original=safe_local(root,rel);dest=safe_local(folder,m['dst'])
        if original.exists() or original.is_symlink():raise CleanupBlocked('原位置已有文件，停止释放')
        fp=fingerprint(dest);exp=tuple(m['fp'])
        if fp[:4]!=exp[:4] or fp[-1]!=exp[-1]:raise CleanupBlocked('隔离文件变化或存在新硬链接')
        groups.setdefault(fp[:2],[]).append((dest,m,fp))
    if len({str(d) for v in groups.values() for d,_,_ in v})!=len(moves):raise CleanupBlocked('隔离路径重复')
    seen=set()
    for item in items:
        exp=tuple(item['fp']);inode=exp[:2]
        if inode in seen or inode not in groups:raise CleanupBlocked('隔离文件身份异常')
        seen.add(inode);entries=groups[inode]
        if getattr(g,'db',None) is not None:ensure_aliases_unused(g.db,item['id'],[m['src'] for _,m,_ in entries],item['cloud'])
        if len(entries)!=exp[-1] or references(qb,inode,[safe_local(root,m['src']) for _,m,_ in entries]) or host_open_handles(exp):raise CleanupBlocked('文件存在未识别链接、做种引用或正在使用')
        if item.get('cloud_base')!=g.ol.base or item.get('cloud_path')!=cloudpath(g.prefix,item['cloud']):raise CleanupBlocked('115账户或目标位置变化')
        remote=g.ol.get(item['cloud_path'])
        if remote.get('is_dir') is not False or remote.get('size')!=exp[2] or remote_sha1(remote)!=item.get('sha1'):raise CleanupBlocked('云端文件未通过完整性核验')
        dest,_,fp=entries[0]
        if sha1_file(dest)!=item['sha1'] or fingerprint(dest)!=fp:raise CleanupBlocked('隔离文件内容变化')
        strm=associate(g,item['cloud'],g.settings['STRM_SCAN_DIR'])
        if not strm['complete'] or not strm['matches']:raise CleanupBlocked('未找到影视库对应关系')
        check_ranges(g,item,remote,dest,exp[2])
    if seen!=set(groups):raise CleanupBlocked('隔离记录与文件不一致')
    qb=get(g.settings,fresh=True)
    guard=getattr(g,'admission_guard',None)
    with guard() if guard else nullcontext():
        if getattr(g,'db',None) is not None:
            for item in items:
                entries=groups[tuple(item['fp'][:2])]
                ensure_aliases_unused(g.db,item['id'],[m['src'] for _,m,_ in entries],item['cloud'])
        for inode,entries in groups.items():
            if references(qb,inode,[safe_local(root,m['src']) for _,m,_ in entries]) or host_open_handles(entries[0][2]):raise CleanupBlocked('文件正在使用')
            for dest,m,fp in entries:
                if fingerprint(dest)!=fp or safe_local(root,m['src']).exists():raise CleanupBlocked('隔离文件或原位置变化')
        if automated:authorization_check()
        before=os.statvfs(folder);free=before.f_bavail*before.f_frsize
        removed=Counter();plan['state']='releasing';durable_save(journal,plan)
        try:
            for inode,entries in groups.items():
                for dest,m,fp in entries:
                    fd=open_parent(dest)
                    try:
                        current=file_fp(os.stat(dest.name,dir_fd=fd,follow_symlinks=False))
                        if current[:4]!=fp[:4] or current[-1]!=fp[-1]-removed[inode] or (not removed[inode] and current!=fp):raise CleanupBlocked('释放过程中发现文件变化')
                        if host_open_handles(current):raise CleanupBlocked('隔离文件正在使用')
                        if automated:authorization_check()
                        m['state']='releasing';durable_save(journal,plan)
                        os.unlink(dest.name,dir_fd=fd);os.fsync(fd);removed[inode]+=1
                        m['state']='released';durable_save(journal,plan)
                    finally:os.close(fd)
            after=os.statvfs(folder)
            plan['observed_free_bytes_delta']=after.f_bavail*after.f_frsize-free
            plan['state']='released';durable_save(journal,plan)
        except BaseException:
            plan['state']='release_interrupted';durable_save(journal,plan)
            raise
        return {'id':ident,'state':'released','logical_bytes':sum(x['bytes'] for x in items),'observed_free_bytes_delta':plan['observed_free_bytes_delta']}

