"""Narrow local cleanup service; no shell, Docker socket or network shaping."""
import json
import os
import socketserver
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from .batch_cleanup import preview,move_batch,restore,context,safe_dir,ID
from .cleanup_tasks import durable_save
from .host_cleanup import CleanupBlocked
from .maintenance import maintenance_lock
from .isolation_release import release,load_manifest

class Service:
    def __init__(self,root,db,control):
        self.root=safe_dir(Path(root));self.db=Path(db);self.control=Path(control)
        self.records=self.control/'operations';self.records.mkdir(mode=0o700,exist_ok=True)
        self.lock=threading.RLock();self.pool=ThreadPoolExecutor(max_workers=1);self.active=None
        for p in self.records.glob('*.json'):
            row=json.loads(p.read_text())
            if row['state']=='running':
                row.update(state='interrupted',detail='服务曾中断；请检查隔离记录，不自动重试')
                durable_save(p,row)

    def path(self,ident):
        if not isinstance(ident,str) or not ID.fullmatch(ident):raise ValueError('操作编号无效')
        return self.records/(ident+'.json')

    def save(self,row):
        durable_save(self.path(row['id']),row)

    def read(self,ident):
        return json.loads(self.path(ident).read_text())

    def manifest_rows(self):
        q=self.root/'.nas115-isolation'
        if not q.exists():return []
        safe_dir(q);rows=[]
        for folder in q.iterdir():
            if not ID.fullmatch(folder.name) or not (folder/'manifest.json').exists():continue
            try:
                _,_,p=load_manifest(self.root,folder.name)
                rows.append({'id':p['id'],'state':p['state'],'items':[{'id':x['id'],'local':x['local'],'cloud':x['cloud'],'bytes':x['bytes']} for x in p['items']],
                    'bytes':sum(x['bytes'] for x in p['items']),'observed_free_bytes_delta':p.get('observed_free_bytes_delta'),'updated':(folder/'manifest.json').stat().st_mtime})
            except Exception:rows.append({'id':folder.name,'state':'unknown','items':[],'bytes':0,'updated':0})
        return sorted(rows,key=lambda x:x['updated'],reverse=True)

    def readiness(self):
        from . import settings
        from .gateway import safe_local
        missing=[]
        try:
            cfg=settings.load(self.db.with_name('service-settings.json'))
            if not self.db.is_file():missing.append('迁移数据库未就绪')
            if not all(cfg.get(k) for k in ('QB_URL','QB_USERNAME','QB_PASSWORD','QB_PATH_PREFIX','QB_MOUNT_PREFIX')):
                missing.append('请完善下载器连接与目录映射')
            if not (cfg.get('STRM_URL_PREFIX') or cfg.get('MP_STRM_ENDPOINT')):
                missing.append('请配置影视库播放链接对应关系')
            try:
                if not safe_local(self.root,cfg['STRM_SCAN_DIR']).is_dir():missing.append('未找到影视库STRM目录')
            except (ValueError,OSError):missing.append('影视库STRM目录不可用')
            if not any((self.root/x).is_dir() for x in ('movies','TV')):missing.append('未找到本地影视目录')
            if not cfg.get('CLOUD_HOSTS'):missing.append('永久释放前需要设置可信下载域名')
            if not (cfg.get('PAN115_ACCESS_TOKEN') or cfg.get('PAN115_REFRESH_TOKEN')):missing.append('115尚未授权')
        except Exception:missing.append('清理配置暂不可读取')
        return missing

    def status(self,offset=0):
        with self.lock:
            recent=sorted(self.records.glob('*.json'),key=lambda p:p.stat().st_mtime,reverse=True)[:10]
            rows=[json.loads(p.read_text()) for p in recent]
            for row in rows:
                row.pop('request',None)
                if 'rows' in row:row['rows']=[{k:v for k,v in x.items() if k in ('id','local','cloud','bytes','state','detail')} for x in row['rows']]
            batches=self.manifest_rows()
            states={x['id']:p['state'] for p in reversed(batches) for x in p['items']}
            return {'available':True,'busy':self.active is not None,'operations':rows,'batches':batches[offset:offset+20],
                    'batch_count':len(batches),'offset':offset,'job_states':states,'readiness':self.readiness()}

    def require_idle(self,*,allow_queued=False):
        with closing(sqlite3.connect(self.db.resolve().as_uri()+'?mode=ro',uri=True,timeout=10)) as c:
            states=('hashing','uploading','verifying') if allow_queued else ('queued','hashing','uploading','verifying')
            n=c.execute('select count(*) from jobs where state in ('+','.join('?' for _ in states)+')',states).fetchone()[0]
        if n:raise CleanupBlocked('请先让迁移任务结束，或取消剩余排队任务')

    def check_auto_intents(self,m):
        # Only the gateway's persisted, explicitly opted-in live dispatch can
        # authorize this private socket action; never expose it in the HTTP API.
        with closing(sqlite3.connect(self.db.resolve().as_uri()+'?mode=ro',uri=True,timeout=10)) as c:
            rows=c.execute("select a.job_id from auto_release a join jobs j on j.id=a.job_id where a.operation=? and a.state='sent' and j.state='verified' and j.mode in ('rapid','upload')",(m['id'],)).fetchall()
        if set(x[0] for x in rows)!=set(m['ids']):raise ValueError('自动释放授权与已核验任务不匹配')

    def check_one_auto_intent(self,operation,ident):
        with closing(sqlite3.connect(self.db.resolve().as_uri()+'?mode=ro',uri=True,timeout=10)) as c:
            row=c.execute("""select 1 from auto_release a join jobs j on j.id=a.job_id
                where a.operation=? and a.job_id=? and a.state='sent' and j.state='verified' and j.mode in ('rapid','upload')
                and not exists(select 1 from jobs other where other.local=j.local and other.id!=j.id
                    and other.state in ('queued','hashing','uploading','verifying','missed','blocked','interrupted'))
                and not exists(select 1 from jobs where state in ('hashing','uploading','verifying'))
                """,(operation,ident)).fetchone()
        if not row:raise CleanupBlocked('自动释放授权失效、迁移仍在运行或其他任务仍需本地文件；不继续删除')

    def automatic(self,g,m):
        from .gateway import log_safe_failure
        results=[]
        self.check_auto_intents(m)
        stop=False
        for ident in m['ids']:
            if stop:
                results.append({'id':ident,'state':'blocked','detail':'前一文件释放状态异常，停止后续自动删除'});continue
            # An independent manifest per file allows unaffected files to proceed.
            # The job identifier is stable; existing manifests are never replayed.
            try:
                authorize=lambda:self.check_one_auto_intent(m['id'],ident)
                authorize()
                move_batch(g,[ident],self.db,writers_paused=True,playback_confirmed=False,automated=True,batch_id=ident,authorization_check=authorize)
                authorize()
                release(g,ident,writers_paused=True,playback_confirmed=False,confirmed=True,automated=True,authorization_check=authorize)
                results.append({'id':ident,'state':'released','detail':'自动释放完成；云端保留'})
            except Exception as exc:
                log_safe_failure('automatic-release',exc)
                detail=str(exc) if type(exc) is CleanupBlocked else '自动释放检查或操作失败'
                state='blocked'
                try:
                    _,_,manifest=load_manifest(self.root,ident)
                    current=manifest.get('state')
                    state='released' if current=='released' else 'isolated' if current=='isolated' else 'cleanup_review'
                    if state=='isolated':detail+='；本地文件仍在隔离区，可恢复'
                    if state=='cleanup_review':
                        detail+='；检查隔离记录，不自动续删';stop=True
                except Exception:pass
                results.append({'id':ident,'state':state,'detail':detail})
        return {'rows':results}

    def start(self,m):
        action=m.get('action');ident=m.get('id')
        if action not in ('preview','isolate','restore','release','auto_release') or not isinstance(ident,str) or not ID.fullmatch(ident):raise ValueError('不支持的操作')
        expected={'action','id','ids'} if action in ('preview','auto_release') else {'action','id','ids','writers_paused','playback_confirmed'} if action=='isolate' else {'action','id','batch','writers_paused'} if action=='restore' else {'action','id','batch','writers_paused','playback_confirmed','confirmed'}
        if set(m)!=expected:raise ValueError('操作参数异常')
        if action in ('preview','isolate','auto_release'):
            ids=m['ids']
            if not isinstance(ids,list) or not 1<=len(ids)<=50 or any(not isinstance(x,str) or not ID.fullmatch(x) for x in ids) or len(set(ids))!=len(ids):raise ValueError('请选择1至50个任务')
        elif not isinstance(m['batch'],str) or not ID.fullmatch(m['batch']):raise ValueError('隔离批次编号异常')
        if action not in ('preview','auto_release') and m.get('writers_paused') is not True:raise ValueError('请确认相关写入已暂停')
        if action in ('isolate','release') and m.get('playback_confirmed') is not True:raise ValueError('请确认云端影片可以播放')
        if action=='release' and m.get('confirmed') is not True:raise ValueError('需二次确认永久释放')
        with self.lock:
            if self.path(ident).exists():
                old=self.read(ident)
                if old['action']!=action or old.get('request')!=m:raise ValueError('操作编号已使用')
                return {k:v for k,v in old.items() if k!='request'}
            if action=='auto_release':self.check_auto_intents(m)
            if self.active:raise ValueError('已有清理操作正在运行')
            row={'id':ident,'action':action,'state':'running','created':time.time(),'detail':'正在检查，请勿启动新的下载或整理','request':m.copy()}
            self.save(row);self.active=ident;self.pool.submit(self.run,row,m.copy());return {k:v for k,v in row.items() if k!='request'}

    def run(self,row,m):
        from .gateway import log_safe_failure
        try:
            with maintenance_lock(self.db,exclusive=True):
                action=row['action'];self.require_idle(allow_queued=action=='auto_release')
                if action=='restore':result=restore(self.root,m['batch'],writers_paused=True)
                else:
                    g=context(self.root,self.db)
                    if action=='auto_release':result=self.automatic(g,m)
                    elif action=='preview':result={'rows':preview(g,m['ids'],self.db,fresh=True)}
                    elif action=='isolate':result=move_batch(g,m['ids'],self.db,writers_paused=True,playback_confirmed=True,batch_id=row['id'])
                    else:result=release(g,m['batch'],writers_paused=True,playback_confirmed=True,confirmed=True)
                if action in ('preview','auto_release'):row['rows']=result['rows']
                else:row['batch']=result['id']
                row.update(state='complete',detail='检查完成' if action=='preview' else '操作已完成')
        except Exception as exc:
            log_safe_failure('web-cleanup',exc)
            row.update(state='blocked',detail=str(exc) if type(exc) is CleanupBlocked else '操作未完成；请查看连接及隔离记录，不自动重试')
        finally:
            with self.lock:self.save(row);self.active=None

    def dispatch(self,m):
        if not isinstance(m,dict):raise ValueError('请求格式异常')
        if m.get('action')=='status' and set(m)<= {'action','offset'}:
            offset=m.get('offset',0)
            if type(offset) is not int or not 0<=offset<=1000000:raise ValueError('分页参数异常')
            return self.status(offset)
        if m.get('action')=='operation' and set(m)=={'action','id'}:
            with self.lock:return {k:v for k,v in self.read(m['id']).items() if k!='request'}
        return self.start(m)

class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        try:
            raw=self.rfile.readline(16385)
            if len(raw)>16384 or not raw.endswith(b'\n'):raise ValueError('请求过大')
            reply={'ok':True,'result':self.server.service.dispatch(json.loads(raw))}
        except ValueError as exc:reply={'ok':False,'detail':str(exc)}
        except Exception:reply={'ok':False,'detail':'清理服务暂不可用'}
        self.wfile.write(json.dumps(reply,ensure_ascii=False).encode()+b'\n')

def main():
    control=Path('/control')
    if os.geteuid()!=0:raise SystemExit('清理服务需要指定的本地维护权限')
    safe_dir(control);os.chown(control,0,10001);os.chmod(control,0o750)
    sock=control/'cleanup-v2.sock'
    if sock.exists() or sock.is_symlink():
        import stat
        if not stat.S_ISSOCK(sock.lstat().st_mode):raise SystemExit('清理连接路径异常')
        sock.unlink()
    service=Service('/work',os.environ.get('DB_PATH','/data/jobs.sqlite'),control)
    with socketserver.UnixStreamServer(str(sock),Handler) as server:
        server.service=service;os.chown(sock,0,10001);os.chmod(sock,0o660)
        try:server.serve_forever()
        finally:sock.unlink(missing_ok=True)
if __name__=='__main__':main()
