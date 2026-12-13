"""Host-only, journaled cleanup of an explicitly selected, verified migration job."""
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from .host_cleanup import CleanupBlocked, locate_all, execute_cleanup, host_open_handles, file_fp
from .settings import save

JOB_ID = re.compile(r'[a-f0-9]{24}')


def durable_save(path, value):
    save(path, value)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


class CleanupTasks:
    def __init__(self, config, directory, *, handles_check=host_open_handles):
        self.config = config
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self.handles_check = handles_check
        self.lock = threading.RLock()
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.roots = {}
        for name, path in config['media_roots'].items():
            from .gateway import parts
            if parts(name) != [name]: raise CleanupBlocked('媒体目录映射无效')
            p = Path(path)
            if not p.is_absolute() or p.resolve(strict=True)!=p or not p.is_dir() or any('immich' in x.casefold() for x in p.parts):
                raise CleanupBlocked('媒体根目录必须是指定的真实目录，不接入Immich')
            self.roots[name] = p
        if not self.roots: raise CleanupBlocked('未设置可清理媒体目录')
        for p in self.directory.glob('*.json'):
            row = json.loads(p.read_text())
            if row['state'] in ('preparing','executing'):
                self.write({**row,'state':'interrupted','detail':'宿主机重启或中断，禁止自动续删；请核查实际文件及记录'})

    def write(self, row):
        with self.lock:
            durable_save(self.directory/(row['id']+'.json'),row)

    def get(self, ident):
        if not JOB_ID.fullmatch(ident): raise CleanupBlocked('清理任务编号无效')
        try: return json.loads((self.directory/(ident+'.json')).read_text())
        except FileNotFoundError: raise CleanupBlocked('清理任务不存在') from None

    def recent(self):
        rows=[json.loads(p.read_text()) for p in self.directory.glob('*.json')]
        for row in rows:
            if row['state'] not in ('interrupted','partial'): continue
            observed=[]
            for path in row.get('paths',[]):
                try:
                    fp=file_fp(Path(path).lstat()); state='original_present' if list(fp[:2])==row['fp'][:2] else 'replaced'
                except FileNotFoundError: state='missing'
                except (OSError,ValueError): state='unknown'
                observed.append({'path':path,'state':state})
            row['observed_paths']=observed
        return sorted(rows,key=lambda x:x['created'],reverse=True)[:100]

    def target(self, local):
        from .gateway import parts, safe_local
        seg=parts(local)
        if len(seg)<2 or seg[0] not in self.roots: raise CleanupBlocked('本地文件不在宿主机批准的媒体范围内')
        if Path(seg[-1]).suffix.lower() not in ('.mkv','.mp4','.m4v','.avi','.mov','.ts','.m2ts','.wmv','.mpg','.mpeg','.flv','.webm','.iso','.mp3','.flac','.m4a','.aac','.wav','.alac','.dsf','.dff','.ape','.ogg','.opus'):
            raise CleanupBlocked('清理执行仅处理媒体文件')
        return safe_local(self.roots[seg[0]],'/'.join(seg[1:]))

    def verified(self, job):
        from .gateway import cloudpath
        if not JOB_ID.fullmatch(job): raise CleanupBlocked('迁移任务编号无效')
        db=Path(self.config['gateway_db']).resolve(strict=True)
        with closing(sqlite3.connect('file:'+quote(str(db),safe='/')+'?mode=ro',uri=True,timeout=10)) as c:
            c.row_factory=sqlite3.Row
            active=c.execute("select count(*) from jobs where state in ('queued','hashing','uploading','verifying')").fetchone()[0]
            if active: raise CleanupBlocked('存在活动迁移任务，暂不清理')
            row=c.execute('select j.local,j.cloud,e.local_fp,e.sha1,e.cloud_path,e.cloud_base from jobs j join evidence e on j.id=e.job_id where j.id=? and j.state=\'verified\'',(job,)).fetchone()
        if row is None: raise CleanupBlocked('没有已核验的迁移证据')
        row=dict(row); cfg=self.config['services']; cp=cloudpath(cfg['CLOUD_PREFIX'],row['cloud'])
        base=self.context().ol.base if cfg.get('CLOUD_BACKEND')=='115' else cfg['OPENLIST_URL'].rstrip('/')
        if row['cloud_path']!=cp or row['cloud_base']!=base or not re.fullmatch('[0-9a-f]{40}',row['sha1']):
            raise CleanupBlocked('迁移证据与宿主机配置不一致')
        return row

    def context(self):
        from .gateway import make_cloud
        cfg=dict(self.config['services'])
        cache=self.config.get('pan_token_cache')
        if cache:
            from .pan_tokens import Tokens
            state=Tokens(cache).state(cfg.get('PAN115_ACCESS_TOKEN',''),cfg.get('PAN115_REFRESH_TOKEN',''))
            if not state['pending'] and state['access'] and (not state['expires'] or state['expires']>time.time()):
                cfg['PAN115_ACCESS_TOKEN']=state['access']
        # Never rotate the gateway's refresh token from the privileged host.
        cfg.pop('PAN115_REFRESH_TOKEN',None)
        strm=Path(self.config['strm_root'])
        if not strm.is_absolute() or strm.resolve(strict=True)!=strm or any('immich' in x.casefold() for x in strm.parts): raise CleanupBlocked('STRM根目录不安全')
        cfg['STRM_SCAN_DIR']=strm.name
        # Use the same existing QB credentials with an explicit host path mapping.
        cfg['QB_MOUNT_PREFIX']=self.config['qb_host_root']
        # The root-owned layout may name the host transport for the same OpenList service.
        if self.config.get('openlist_host_url'):cfg['OPENLIST_URL']=self.config['openlist_host_url']
        return SimpleNamespace(root=strm.parent, prefix=cfg['CLOUD_PREFIX'], ol=make_cloud(cfg), settings=cfg)

    def check_cloud(self, g, row, target, fp):
        from .gateway import sha1_file, remote_sha1, cloudpath
        if sha1_file(target)!=row['sha1'] or file_fp(target.lstat())!=fp: return False
        data=g.ol.get(cloudpath(g.prefix,row['cloud']))
        if not (data.get('is_dir') is False and data.get('size')==fp[2] and remote_sha1(data)==row['sha1']): return False
        # Verify bounded ranges against the local bytes, not merely HTTP status.
        from tools.probe_route import probe, origin
        import httpx
        url,_=g.ol.link(cloudpath(g.prefix,row['cloud']),metadata=data)
        intermediates=(origin(g.ol.public),) if g.ol.public else ()
        size=fp[2]
        if size<=0:return False
        with target.open('rb') as local, httpx.Client(timeout=15,trust_env=False,follow_redirects=False) as client:
            for start in sorted({0,max(0,size-4096)}):
                local.seek(start);expected=local.read(min(4096,size-start))
                result=probe(client,url,None,intermediates,g.ol.hosts,start,start+len(expected)-1,expected_bytes=expected)
                if result['total']!=size:return False
        return file_fp(target.lstat())==fp

    def check_playback(self, g, cloud):
        from .playback import observe
        return observe(g,cloud)['state']=='progress_observed'

    def check_qb(self, g, target):
        from .gateway import qb_guard
        return qb_guard(target,g.settings).startswith('当前任务列表未发现同 inode；')

    def prepare(self, job):
        if not JOB_ID.fullmatch(job): raise CleanupBlocked('迁移任务编号无效')
        with self.lock:
            if any(r['state'] in ('preparing','executing') for r in self.recent()): raise CleanupBlocked('已有清理任务正在运行')
            row={'id':secrets.token_hex(12),'job':job,'state':'preparing','created':time.time(),'detail':'检查核验证据及完整硬链接'}
            self.write(row); self.worker.submit(self._prepare,row); return row

    def _prepare(self, record):
        try:
            row=self.verified(record['job']);target=self.target(row['local']);fp,paths=locate_all(self.roots.values(),target)
            if list(fp)!=json.loads(row['local_fp']): raise CleanupBlocked('本地文件已变化，请重新核验')
            # Never allow deleting an alias outside a host-approved media root or a non-media link.
            for p in paths:
                root=next((k for k,v in self.roots.items() if p.is_relative_to(v)),None)
                if root is None or self.target(root+'/'+str(p.relative_to(self.roots[root])))!=p: raise CleanupBlocked('存在未批准清理的路径')
            self.write({**record,'state':'ready','local':row['local'],'cloud':row['cloud'],'sha1':row['sha1'],'fp':fp,'paths':list(map(str,paths)), 'logical_bytes':fp[2],'detail':'完整硬链接已定位；执行前将重新核验云端、Emby播放及做种'})
        except Exception:
            self.write({**record,'state':'blocked','detail':'清理预览未通过；请检查迁移记录、宿主机目录映射及文件状态'})

    def execute(self, ident, *, confirmed, playback_confirmed, writers_paused):
        raise CleanupBlocked('永久删除入口已退役；请使用批量隔离与人工清理')
        # Historical implementation retained for compatibility review only.
        if self.config.get('cleanup_enabled') is not True: raise CleanupBlocked('宿主机尚未启用生产清理')
        with self.lock:
            record=self.get(ident)
            if record['state']!='ready': raise CleanupBlocked('清理计划不可重复执行，请重新预览')
            if any(r['state'] in ('preparing','executing') for r in self.recent()): raise CleanupBlocked('已有清理任务正在运行')
            record={**record,'state':'executing','detail':'执行实时检查；未开始删除','removed':[]}
            self.write(record);self.worker.submit(self._execute,record);return record

    def _execute(self, record):
        try:
            row=self.verified(record['job']); target=self.target(row['local']); g=self.context(); fp=tuple(record['fp'])
            if row['local']!=record['local'] or row['cloud']!=record['cloud'] or row['sha1']!=record['sha1'] or json.loads(row['local_fp'])!=list(fp):
                raise CleanupBlocked('迁移证据已变化')
            def journal(path, removed):
                record['removed']=list(removed);record['detail']='清理执行中';record['pending_path']=path
                self.write(record)
            result=execute_cleanup(self.roots.values(),target,fp,record['paths'],confirm=True,maintenance=True,
                cloud_check=lambda:self.check_cloud(g,row,target,fp),playback_check=lambda:self.check_playback(g,row['cloud']),
                qb_check=lambda _:self.check_qb(g,target),handles_check=self.handles_check,journal=journal)
            self.write({**record,**result,'pending_path':None,'state':'complete' if result['complete'] else 'partial','detail':result['note'] if result['complete'] else result['error']})
        except Exception:
            self.write({**record,'state':'interrupted' if record.get('pending_path') or record.get('removed') else 'blocked','detail':'清理未完整完成；禁止自动重试，检查实际路径及删除记录'})

    def dispatch(self,message):
        if not isinstance(message,dict): raise CleanupBlocked('请求格式错误')
        action=message.get('action'); keys=set(message)
        if action=='status' and keys=={'action'}: return {'available':True,'enabled':self.config.get('cleanup_enabled') is True,'records':self.recent()}
        if action=='prepare' and keys=={'action','job'} and isinstance(message['job'],str): return self.prepare(message['job'])
        if action=='execute' and keys=={'action','id','confirmed','playback_confirmed','writers_paused'} and isinstance(message['id'],str):
            return self.execute(message['id'],confirmed=message['confirmed'] is True,playback_confirmed=message['playback_confirmed'] is True,writers_paused=message['writers_paused'] is True)
        raise CleanupBlocked('不支持的清理操作')
