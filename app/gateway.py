"""Personal NAS migration: read-only local mounts, verified 115 transfer and safe cleanup."""
import os, re, time, json, sqlite3, hashlib, secrets, stat, threading, posixpath, logging
from pathlib import Path, PurePosixPath
from copy import copy
from . import settings as service_settings
from .job_store import JobStore, MAX_BATCH
from .maintenance import maintenance_lock, admission_lock
from .batch_scheduler import BatchScheduler
from .batch_scheduler import FIXED_WORKERS
from .recovery import recovery_target
from .evidence import Evidence
from .account import Account, basic_credentials
from .sessions import Sessions,COOKIE
from .native115 import run_rapid, client_from, RapidMiss, DirectoryChanged, APIError
from .pan_tokens import Tokens, TokenUnavailable
from urllib.parse import urlsplit, urlunsplit, quote
from contextlib import asynccontextmanager, closing
from concurrent.futures import ThreadPoolExecutor
import httpx
from fastapi import FastAPI, HTTPException, Depends, Header, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, StrictBool

log=logging.getLogger('gateway')

def log_safe_failure(stage,exc):
    # Never log raw exception messages, request URLs, headers, bodies or locals.
    import traceback
    status=exc.response.status_code if isinstance(exc,httpx.HTTPStatusError) else None
    frames=' > '.join(f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in traceback.extract_tb(exc.__traceback__))
    log.warning('stage=%s error=%s http=%s errno=%s stack=%s',stage,type(exc).__name__,status,getattr(exc,'errno',None),frames)

def env(k, default=''): return os.environ.get(k,default)
def flag(k): return env(k).lower()=='true'
def parts(s):
    if not isinstance(s,str) or '\\' in s or '\x00' in s or any(ord(c)<32 for c in s): raise ValueError('非法路径')
    p=s.strip('/').split('/') if s.strip('/') else []
    if any(x in ('','.','..') or x.casefold()=='.nas115-isolation' or 'immich' in x.casefold() for x in p): raise ValueError('禁止访问的路径')
    return p

def safe_local(root,s):
    root=Path(root).resolve(strict=True); p=root
    for x in parts(s):
        p=p/x
        if p.is_symlink(): raise ValueError('不允许符号链接')
    if not p.resolve().is_relative_to(root): raise ValueError('路径越界')
    return p

def cloudpath(prefix,s): return '/'+ '/'.join(parts(prefix)+parts(s))
def fingerprint(p):
    st=p.stat()
    if not stat.S_ISREG(st.st_mode): raise ValueError('仅支持普通文件')
    return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_nlink)

def sha1_file(p,progress=lambda n:None):
    h=hashlib.sha1(); n=0
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):
            h.update(b); n+=len(b); progress(n)
    return h.hexdigest()

def remote_sha1(d):
    # Only explicitly named SHA-1, never generic content_hash or ETag.
    for x in (d.get('hash_info'),d.get('hashinfo'),d):
        if isinstance(x,str):
            try: x=json.loads(x)
            except ValueError: continue
        if isinstance(x,dict):
            for k,v in x.items():
                if k.lower().replace('-','')=='sha1' and isinstance(v,str) and re.fullmatch('[0-9a-fA-F]{40}',v): return v.lower()
    return None

class Job(BaseModel):
    local: str = Field(max_length=2048)
    cloud: str = Field(max_length=2048)
    mode: str='verify'
    prompt_duplicate: StrictBool=False

class Batch(BaseModel):
    jobs: list[Job] = Field(min_length=1,max_length=MAX_BATCH)

class Gateway:
    def __init__(self,root,cloudprefix,ol,store,allow_upload=False,*,workers=FIXED_WORKERS):
        if workers!=FIXED_WORKERS:raise ValueError('迁移并发固定为2路')
        self.root=Path(root);
        if not parts(cloudprefix): raise ValueError('云端范围不能为空')
        self.prefix=cloudprefix; self.ol=ol; self.store=store; self.allow_upload=allow_upload; self.pool=ThreadPoolExecutor(max_workers=FIXED_WORKERS); self.lock=threading.Lock(); self.evidence=Evidence(store.path); self.pan_tokens=Tokens(Path(store.path).with_name('pan115-tokens.json'))
        self.egress_check=None; self.queue_condition=threading.Condition(); self.stopping=False; self.auto_session=secrets.token_hex(12)
        self.scheduler=BatchScheduler(self.pool,workers,self.store.paused,self.store.is_queued)
        self.auto_pool=ThreadPoolExecutor(max_workers=1)
        self.auto_lock=threading.Lock();self.auto_dispatch={'running':False,'requested':False}
        self.attach_hash_cache()
    def attach_hash_cache(self):
        native=getattr(self.ol,'native',None)
        if native is not None:native.preid_for=self.cached_preid

    def cached_preid(self,p,fp):
        key=json.dumps([str(p),*fp],ensure_ascii=False)
        digest=self.store.preid_lookup(key)
        if not digest or not re.fullmatch('[0-9a-f]{40}',digest):
            with p.open('rb') as f:digest=hashlib.sha1(f.read(128*1024)).hexdigest()
            if fingerprint(p)!=fp:raise ValueError('本地文件已变化')
            self.store.preid_save(key,digest)
        if fingerprint(p)!=fp:raise ValueError('本地文件已变化')
        return digest.upper()

    def set_queue_paused(self,paused):
        with self.queue_condition:
            self.store.set_paused(paused)
            self.queue_condition.notify_all()
        if not paused:
            self.scheduler.resume()
            self.schedule_auto_release()

    def close(self):
        with self.queue_condition:
            self.stopping=True
            self.queue_condition.notify_all()
        self.scheduler.close()
        self.pool.shutdown(wait=False,cancel_futures=True)
        self.auto_pool.shutdown(wait=False,cancel_futures=True)

    def upload_enabled(self):
        return self.allow_upload and (self.egress_check is None or self.egress_check())
    def require_upload(self):
        if not self.upload_enabled(): raise ValueError('普通上传未启用：请核实当前115连接及限速配置')
    def submit(self,jobs,*,replaces=(),auto_release=False,auto_duplicate=False,bulk=False):
        with maintenance_lock(self.store.path,create=True):
            return self._submit(jobs,replaces=replaces,auto_release=auto_release,auto_duplicate=auto_duplicate,bulk=bulk)
    def _submit(self,jobs,*,replaces=(),auto_release=False,auto_duplicate=False,bulk=False):
        if auto_release or auto_duplicate:
            from .web_cleanup import call
            if auto_duplicate and any(j.prompt_duplicate for j in jobs):raise ValueError('不能同时使用旧版重复提示与自动清理')
            if any(j.mode not in ('rapid','upload') for j in jobs):raise ValueError('仅核验不能自动删除本地文件')
            try:s=call({'action':'status'})
            except (OSError,ValueError):raise ValueError('清理服务未连接，不能开启自动释放') from None
            if not s.get('available') or s.get('readiness'):raise ValueError('清理服务未就绪：'+('；'.join(s.get('readiness',[])) or '未连接'))
        if any(j.mode=='upload' for j in jobs): self.require_upload()
        for j in jobs:
            if j.mode not in ('verify','upload','rapid'): raise ValueError('未知任务')
            if j.mode=='rapid': client_from(self)
            if not parts(j.cloud): raise ValueError('云端文件路径不能为空')
            cloudpath(self.prefix,j.cloud)
        normalized=[Job(local='/'.join(parts(j.local)),cloud='/'.join(parts(j.cloud)),mode=j.mode,prompt_duplicate=j.prompt_duplicate) for j in jobs]
        # No cloud calls under admission lock. Cleanup can atomically check
        # queued source/target references before the final local mutation.
        with admission_lock(self.store.path,create=True,wait=True):
            for j in normalized:fingerprint(safe_local(self.root,j.local))
            with self.lock:
                kwargs={}
                if bulk:kwargs['bulk']=True
                if replaces:kwargs['replaces']=replaces
                if auto_release or auto_duplicate:kwargs['auto_session']=self.auto_session
                if auto_duplicate and not auto_release:kwargs['duplicate_only']=True
                ids=self.store.add_many(((j.local,j.cloud,j.mode) for j in normalized),**kwargs)
                self.scheduler.submit_batch(self.run_scheduled,zip(ids,normalized))
        return ids

    def run_scheduled(self,i,j):
        try:
            with maintenance_lock(self.store.path,create=True,wait=True):
                self.run(i,j)
        finally:
            # A worker can exit even when its final SQLite write failed.
            # Never leave an uncertain result eligible for cleanup.
            try:self.store.interrupt_unfinished(i)
            except Exception as exc:log_safe_failure('finalize-job',exc)
            if not self.stopping:
                try:self.schedule_auto_release()
                except Exception as exc:log_safe_failure('schedule-auto-release',exc)

    def schedule_auto_release(self):
        if self.stopping or self.store.paused() or not self.store.auto_summary(self.auto_session).get('pending'):return
        with self.auto_lock:
            if self.stopping:return
            self.auto_dispatch['requested']=True
            if self.auto_dispatch['running']:return
            self.auto_dispatch['running']=True
            try:self.auto_pool.submit(self._auto_loop)
            except RuntimeError:
                self.auto_dispatch['running']=False
                if not self.stopping:raise

    def _auto_loop(self):
        # Coalesce completion notifications from both migration workers.
        # Cleanup polling never occupies a file-processing slot.
        while True:
            with self.auto_lock:self.auto_dispatch['requested']=False
            try:
                if not self.stopping:self.drain_auto_release()
            except Exception as exc:
                log_safe_failure('auto-dispatch',exc)
                self.store.cancel_auto_release(self.auto_session)
            with self.auto_lock:
                if self.stopping or not self.auto_dispatch['requested']:
                    self.auto_dispatch['running']=False
                    return

    def drain_auto_release(self,*,incremental=False):
        from .web_cleanup import call
        waited=False
        while not self.stopping and not self.store.paused():
            if not self.store.auto_summary(self.auto_session).get('pending'):return
            try:
                availability=call({'action':'availability'})
                if availability.get('busy'):
                    waited=True;time.sleep(1.5);continue
                if waited:
                    status=call({'action':'status'})
                    if status.get('busy'):continue
                    self.store.reconcile_cleanup(status.get('job_states',{}))
                    waited=False
            except Exception as exc:
                log_safe_failure('auto-availability',exc)
                self.store.cancel_auto_release(self.auto_session)
                return
            operation=secrets.token_hex(12)
            ids=self.store.next_auto_release(self.auto_session,operation,incremental=True,concurrent=True)
            if not ids:return
            try:
                row=call({'action':'auto_release','id':operation,'ids':ids})
                while row.get('state')=='running' and not self.stopping:
                    time.sleep(2)
                    row=call({'action':'operation','id':operation})
                if self.stopping:return
                self.store.finish_auto_release(operation,row.get('rows',[]),row.get('detail','自动释放未确认'))
                if row.get('state')!='complete':
                    self.store.cancel_auto_release(self.auto_session)
                    return
                if incremental:return
            except Exception as exc:
                log_safe_failure('auto-release',exc)
                if isinstance(exc,ValueError) and str(exc)=='已有清理操作正在运行':
                    # Explicit refusal before execution. Preserve this file
                    # for manual release; do not recreate a revoked intent.
                    self.store.finish_auto_release(operation,[],'其他清理已先提交；本地保留，可手动清理')
                    waited=True
                    continue
                self.store.finish_auto_release(operation,[],'清理服务未确认结果；请检查隔离区，不自动重试')
                self.store.cancel_auto_release(self.auto_session)
                return

    def cached_hash(self,p,fp,progress):
        # Include ctime, link count and exact path; never use cache as cleanup evidence.
        key=json.dumps([str(p),*fp],ensure_ascii=False)
        digest=self.store.hash_lookup(key)
        if not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{40}',digest):
            digest=sha1_file(p,progress)
            if fingerprint(p)!=fp:raise ValueError('本地文件已变化')
            self.store.hash_save(key,digest)
        if fingerprint(p)!=fp:raise ValueError('本地文件已变化')
        progress(fp[2])
        return digest

    def run(self,i,j):
        with self.queue_condition:
            while self.store.paused() and not self.stopping:
                if not self.store.is_queued(i):return
                self.queue_condition.wait(timeout=1)
            if self.stopping or not self.store.claim(i):return
        size=0;last_done=0;transfer_error=None
        try:
            p=safe_local(self.root,j.local); fp=fingerprint(p); size=fp[2]; cp=cloudpath(self.prefix,j.cloud)
            last=[0.0]
            def progress(state,n):
                nonlocal last_done
                last_done=n
                t=time.monotonic()
                if t-last[0]>=0.5 or n==size: self.store.update(i,state,n,size); last[0]=t
            if j.mode=='upload':self.require_upload()
            if getattr(self.ol,'direct',False) is True:
                self.ol.preflight(cp,size,j.mode)
            self.store.update(i,'hashing',0,size)
            h=self.cached_hash(p,fp,lambda n:progress('hashing',n))
            if fingerprint(p)!=fp: raise ValueError('本地文件已变化')
            outcome='核验任务'
            if j.mode=='rapid':
                self.store.update(i,'uploading',0,size,'仅发送哈希及控制请求，不上传文件内容')
                outcome=run_rapid(self,j.cloud,p,fp,h)
            if j.mode=='upload':
                self.require_upload()
                self.store.update(i,'uploading',0,size)
                try:
                    from .direct115 import configured_rate
                    def rate():
                        self.require_upload()
                        return configured_rate(getattr(self,'settings',{}))
                    outcome=self.ol.transfer(cp,p,fp,h,lambda n:progress('uploading',n),rate=rate)
                except (httpx.HTTPError,ValueError,OSError) as exc:
                    log_safe_failure('transfer',exc)
                    transfer_error=str(exc) if type(exc) in (ValueError,DirectoryChanged,APIError,TokenUnavailable) else '上传连接或文件读取失败'
                    outcome='直连上传未确认，重新查询目标（不自动重传）'
            self.store.update(i,'verifying',0,size)
            d=self.ol.confirm(cp,size,h) if getattr(self.ol,'direct',False) is True and j.mode!='verify' else self.ol.get(cp)
            if d.get('is_dir') or d.get('size')!=size: raise ValueError('云端大小不符或不是文件')
            rh=remote_sha1(d)
            if rh is None: raise ValueError('云端未提供明确 SHA-1，不能确认完整性')
            if rh!=h: raise ValueError('SHA-1 不一致')
            if fingerprint(p)!=fp: raise ValueError('本地文件已变化')
            self.evidence.record(i,j.local,cp,self.ol.base,fp,h)
            if getattr(self.ol,'direct',False) is True:
                try:self.ol.finish(cp,fp,h)
                except (OSError,ValueError):pass # verified data remains valid; stale journal is conservative
            detail=outcome+'；云端元数据大小及 SHA-1 匹配；未删除本地文件'
            from .migration_plan import MEDIA_SUFFIXES, VIDEO_SUFFIXES
            existing=j.mode in ('rapid','upload') and outcome=='115已有文件，完整性核验'
            if j.prompt_duplicate and existing and p.suffix.lower() in MEDIA_SUFFIXES:
                self.store.verified_duplicate(i,size,detail)
            else:
                self.store.verified_transfer(i,size,detail,existing_duplicate=existing and p.suffix.lower() in VIDEO_SUFFIXES)
        except RapidMiss:
            self.store.update(i,'missed',0,size,'秒传未命中；未发送文件内容，可单独选择普通上传')
        except Exception as e:
            # Do not store upstream error strings that may contain private URLs/tokens.
            log_safe_failure('migration',e)
            msg=str(e) if type(e) in (ValueError,DirectoryChanged,APIError,TokenUnavailable) else '上游或文件操作失败，请检查容器日志'
            if transfer_error and transfer_error!=msg:msg=transfer_error+'；'+msg
            self.store.update(i,'blocked',min(last_done,size),size,msg)
    def local_list(self,path):
        p=safe_local(self.root,path)
        out=[]
        for x in sorted(p.iterdir(),key=lambda x:(not x.is_dir(),x.name.casefold())):
            if x.is_symlink() or x.name.casefold() in ('@eadir','#recycle','@tmp','.snapshot','.nas115-isolation') or 'immich' in x.name.casefold(): continue
            st=x.stat()
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)): continue
            out.append({'name':x.name,'is_dir':x.is_dir(),'size':st.st_size,'links':st.st_nlink})
        return out

# qBittorrent guard: read-only, checks all torrents, not only actively seeding.
def qb_guard(p, config=None):
    from .qb_index import guard
    return guard(p,dict(os.environ) if config is None else config)

def make_cloud(values,tokens=None):
    from .direct115 import NativeCloud
    return NativeCloud(values,tokens=tokens)

def cloud_identity(g):
    try:return g.ol.base if g.ol.token else ''
    except (ValueError,httpx.HTTPError,OSError):return ''

def configure_cloud(g,values):
    g.settings=values;g.ol=make_cloud(values,g.pan_tokens);g.prefix=values['CLOUD_PREFIX']
    g.allow_upload=flag('UPLOAD_ENABLED') if values.get('UPLOAD_ALLOWED','inherit')=='inherit' else values['UPLOAD_ALLOWED']=='true'
    g.egress_check=lambda:g.ol.ready()
    g.attach_hash_cache()
    return g

@asynccontextmanager
async def lifespan(app):
    db = env('DB_PATH','/data/jobs.sqlite')
    Path(db).parent.mkdir(parents=True,exist_ok=True)
    # Acquire ownership before JobStore startup mutates interrupted records.
    # Existing deployments use a single Uvicorn worker; refuse a second owner.
    if os.name=='posix':
        with maintenance_lock(db,exclusive=True,create=True,_name='gateway-instance.lock'):
            async with gateway_lifespan(app,db):yield
    else:
        async with gateway_lifespan(app,db):yield

@asynccontextmanager
async def gateway_lifespan(app,db):
    app.state.account=Account(Path(db).with_name('account.json'),env('GATEWAY_USERNAME','admin'),env('GATEWAY_PASSWORD'))
    app.state.sessions=Sessions(Path(db).with_name('login-sessions.sqlite'))
    app.state.settings_path = Path(db).with_name('service-settings.json')
    app.state.config_lock = threading.Lock()
    values = service_settings.load(app.state.settings_path)
    app.state.g=Gateway(env('MEDIA_ROOT','/media'),values['CLOUD_PREFIX'],make_cloud(values),JobStore(db),False)
    configure_cloud(app.state.g,values)
    if os.name=='posix':
        for name in ('maintenance.lock','admission.lock'):
            fd=os.open(Path(db).with_name(name),os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600);os.close(fd)
    broker=None
    if os.name=='posix' and env('WEB_CLEANUP_SOCKET'):
        from .token_broker import RefreshBroker,refresh_current
        def refresh(seed,rejected):
            with app.state.config_lock:
                g=app.state.g
                refresh_current(g.pan_tokens,g.settings,seed,rejected)
        broker=RefreshBroker(Path(db).with_name('pan115-tokens.json'),refresh)
    try:yield
    finally:
        if broker:broker.close()
        app.state.g.close()

app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
def cookie_auth(req):
    return req.app.state.sessions.valid(req.cookies.get(COOKIE),req.app.state.account)

def auth(req:Request):
    if cookie_auth(req):return
    # Keep explicitly authenticated legacy scripts working; browser UI never
    # falls back to cached Basic credentials after session expiry/logout.
    if COOKIE not in req.cookies and not req.headers.get('X-Gateway-Browser') and not req.headers.get('Sec-Fetch-Mode'):
        username,password=basic_credentials(req.headers.get('Authorization',''))
        if req.app.state.account.check(username,password):return
    raise HTTPException(401,'登录已失效，请重新登录')
def mutation(x_gateway_action:str=Header(default='')):
    if x_gateway_action!='1': raise HTTPException(403,'缺少操作请求头')
@app.middleware('http')
async def headers(req,call_next):
    r=await call_next(req); r.headers['Cache-Control']='no-store'; r.headers['Referrer-Policy']='no-referrer'; r.headers['X-Content-Type-Options']='nosniff'; r.headers['X-Frame-Options']='DENY'; r.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'"; return r
@app.exception_handler(ValueError)
async def bad(req,e): return JSONResponse({'detail':str(e)},400)
@app.exception_handler(httpx.HTTPError)
async def upstream(req,e):
    log_safe_failure('http',e)
    return JSONResponse({'detail':'上游服务请求失败，请查看容器日志'},502)
@app.exception_handler(OSError)
async def os_error(req,e):
    log_safe_failure('filesystem',e)
    return JSONResponse({'detail':'文件或存储访问失败，请查看容器日志'},400)
@app.get('/health')
def health(): return {'status':'ok'}
@app.get('/')
def home(req:Request):
    name='index.html' if cookie_auth(req) else 'login.html'
    return HTMLResponse(Path(__file__).with_name(name).read_text(encoding='utf-8'))

# Static assets contain no account, credentials or media data.
@app.get('/ui.js')
def script(): return FileResponse(Path(__file__).with_name('ui.js'),media_type='application/javascript')
@app.get('/ui.css')
def css(): return FileResponse(Path(__file__).with_name('ui.css'),media_type='text/css')
@app.get('/login.js')
def login_script(): return FileResponse(Path(__file__).with_name('login.js'),media_type='application/javascript')

class LoginRequest(BaseModel):
    username: str = Field(min_length=1,max_length=256)
    password: str = Field(min_length=1,max_length=1024)
    remember: StrictBool = True

@app.post('/api/login',dependencies=[Depends(mutation)])
def login(req:Request,b:LoginRequest):
    with req.app.state.config_lock:
        try:result=req.app.state.sessions.login(req.app.state.account,b.username,b.password,b.remember,req.cookies.get(COOKIE))
        except PermissionError as e:raise HTTPException(429,str(e)) from None
        if not result:raise HTTPException(401,'账号或密码错误')
        token,age=result
        response=JSONResponse({'ok':True,'expires_in':age})
        # HTTP remains compatible with the current DSM entry point. HTTPS
        # deployments use Secure cookies; never trust arbitrary custom headers.
        response.set_cookie(COOKIE,token,max_age=age if b.remember else None,httponly=True,secure=req.url.scheme=='https',samesite='lax',path='/')
        return response

@app.post('/api/logout',dependencies=[Depends(mutation)])
def logout(req:Request):
    req.app.state.sessions.revoke(req.cookies.get(COOKIE))
    response=JSONResponse({'ok':True})
    response.delete_cookie(COOKIE,path='/',httponly=True,samesite='lax',secure=req.url.scheme=='https')
    return response
@app.get('/api/status',dependencies=[Depends(auth)])
def status(req:Request):
    g=req.app.state.g; return {'upload_enabled':g.upload_enabled(),'cleanup_enabled':False,'gateway_upload_kbps':int(g.settings['UPLOAD_RATE_KBPS']),'upload_limit_enabled':g.settings.get('UPLOAD_LIMIT_ENABLED','true')=='true','egress_verified':False,'cloud_configured':bool(g.ol.token),'cloud_backend':'115'}
@app.get('/api/list',dependencies=[Depends(auth)])
def listing(req:Request,source:str,path:str='',page:int=1):
    g=req.app.state.g
    if source=='local': return {'content':g.local_list(path)}
    if source!='cloud' or not 1<=page<=10000: raise ValueError('参数无效')
    data=g.ol.listing(cloudpath(g.prefix,path),page)
    return {'content':[{'name':x['name'],'size':x.get('size',0),'is_dir':x.get('is_dir',False)} for x in data.get('content') or [] if 'immich' not in x['name'].casefold()], 'total':data.get('total')}
@app.post('/api/jobs',dependencies=[Depends(auth),Depends(mutation)],status_code=202)
def create(req:Request,b:Batch):
    with req.app.state.config_lock:
        return {'ids':req.app.state.g.submit(b.jobs)}
@app.get('/api/jobs',dependencies=[Depends(auth)])
def jobs(req:Request): return req.app.state.g.store.rows()
@app.get('/api/jobs/page',dependencies=[Depends(auth)])
def jobs_page(req:Request,limit:int=50,offset:int=0,state:str=''):
    g=req.app.state.g
    repaired=g.scheduler.reconcile(g.store.reconcile_orphaned)
    if repaired:log.warning('reconciled orphan migration records: %d',repaired)
    return {**g.store.page(limit,offset,state),'paused':g.store.paused(),'migration_workers':g.scheduler.workers,'migration_load':{'reason':'fixed','default':FIXED_WORKERS,'maximum':FIXED_WORKERS},'auto_release':g.store.auto_summary(g.auto_session)}

@app.get('/api/jobs/failed-selection',dependencies=[Depends(auth)])
def failed_selection(req:Request):
    return {'ids':req.app.state.g.store.failed_selection()}

@app.post('/api/jobs/{ident}/keep-local',dependencies=[Depends(auth),Depends(mutation)])
def keep_local(req:Request,ident:str):
    with req.app.state.config_lock:
        req.app.state.g.store.keep_duplicate(ident)
    return {'kept':True}

@app.post('/api/jobs/cancel-auto-release',dependencies=[Depends(auth),Depends(mutation)])
def cancel_auto_release(req:Request):
    with req.app.state.config_lock:
        g=req.app.state.g
        return {'cancelled':g.store.cancel_auto_release(g.auto_session)}

class QueuePause(BaseModel):
    paused: bool

@app.post('/api/jobs/queue',dependencies=[Depends(auth),Depends(mutation)])
def set_queue(req:Request,b:QueuePause):
    with req.app.state.config_lock:
        g=req.app.state.g;g.set_queue_paused(b.paused)
        return {'paused':g.store.paused()}

class RetryBatch(BaseModel):
    state: str
    mode: str
    expected_prefix: str
    expected_base: str

@app.post('/api/jobs/retry-state',dependencies=[Depends(auth),Depends(mutation)],status_code=202)
def retry_state(req:Request,b:RetryBatch):
    with req.app.state.config_lock:
        g=req.app.state.g
        if b.expected_base!=g.ol.base or b.expected_prefix!=g.prefix:
            raise HTTPException(409,'115账户或范围已变化，请重新确认')
        if b.mode not in ('rapid','verify','upload','original'):raise ValueError('请选择明确的重试模式')
        rows=g.store.retry_rows(b.state)
        jobs=[Job(local=x['local'],cloud=x['cloud'],mode=x['mode'] if b.mode=='original' else b.mode) for x in rows]
        return {'ids':g.submit(jobs,replaces=[x['id'] for x in rows],bulk=True) if jobs else []}

class SelectedRetry(BaseModel):
    ids: list[str] = Field(min_length=1)
    failed_only: StrictBool = False
    mode: str
    expected_prefix: str
    expected_base: str
    auto_release: StrictBool = False
    release_confirmed: StrictBool = False
    writers_paused: StrictBool = False

@app.post('/api/jobs/retry-selected',dependencies=[Depends(auth),Depends(mutation)],status_code=202)
def retry_selected(req:Request,b:SelectedRetry):
    with req.app.state.config_lock:
        g=req.app.state.g
        if b.expected_base!=g.ol.base or b.expected_prefix!=g.prefix:raise HTTPException(409,'115账户已变化，请重新确认')
        if b.mode not in ('rapid','upload','verify','original'):raise ValueError('请选择重试方式')
        if b.auto_release and (b.mode not in ('rapid','upload') or not b.release_confirmed or not b.writers_paused):raise ValueError('自动释放需要明确传输模式及本次授权')
        rows=g.store.selected_retry(b.ids,b.mode,failed_only=True) if b.failed_only else g.store.selected_retry(b.ids,b.mode)
        superseded=len(b.ids)-len(rows)
        unavailable=0
        if b.failed_only:
            ready=[]
            for x in rows:
                try:
                    fingerprint(safe_local(g.root,x['local']))
                    if not parts(x['cloud']):raise ValueError('云端文件路径不能为空')
                    cloudpath(g.prefix,x['cloud'])
                except (ValueError,OSError):
                    unavailable+=1
                    continue
                ready.append(x)
            rows=ready
        kwargs={'replaces':[x['id'] for x in rows if x['state']!='verified']}
        if b.auto_release:kwargs['auto_release']=True
        if b.failed_only:kwargs['bulk']=True
        jobs=[Job(local=x['local'],cloud=x['cloud'],mode=x['mode'] if b.mode=='original' else b.mode) for x in rows]
        return {'ids':g.submit(jobs,**kwargs) if jobs else [],'superseded':superseded,'unavailable':unavailable}

class RemoveRecords(BaseModel):
    ids: list[str] | None = Field(default=None)
    group: str | None = None

@app.post('/api/jobs/remove-records',dependencies=[Depends(auth),Depends(mutation)])
def remove_records(req:Request,b:RemoveRecords):
    with req.app.state.config_lock:
        g=req.app.state.g
        with maintenance_lock(g.store.path,create=True):
            return {'removed':g.store.remove_records(ids=b.ids,group=b.group)}

class ArchiveRequest(BaseModel):
    state: str

@app.post('/api/jobs/archive-state',dependencies=[Depends(auth),Depends(mutation)])
def archive_state(req:Request,b:ArchiveRequest):
    with req.app.state.config_lock:
        return {'cleared':req.app.state.g.store.clear_records(b.state)}

@app.post('/api/jobs/clear-cancelled',dependencies=[Depends(auth),Depends(mutation)])
def clear_cancelled(req:Request):
    with req.app.state.config_lock:
        return {'cleared':req.app.state.g.store.clear_records('cancelled')}
@app.post('/api/jobs/cancel-queued',dependencies=[Depends(auth),Depends(mutation)])
def cancel_queued(req:Request):
    with req.app.state.config_lock:
        g=req.app.state.g
        n=g.store.cancel_queued()
        # Cancelling the migration queue also withdraws pending automatic deletion.
        g.store.cancel_auto_release(g.auto_session)
        return {'cancelled':n}

@app.post('/api/jobs/{ident}/cancel',dependencies=[Depends(auth),Depends(mutation)])
def cancel_job(req:Request,ident:str):
    if not req.app.state.g.store.cancel(ident):
        raise HTTPException(409,'任务不存在或已开始处理，不能取消排队')
    return {'cancelled':True}
class RecoveryRequest(BaseModel):
    expected_prefix: str
    expected_base: str

@app.post('/api/jobs/{ident}/reverify',dependencies=[Depends(auth),Depends(mutation)],status_code=202)
def reverify_job(req:Request,ident:str,b:RecoveryRequest):
    with req.app.state.config_lock:
        g=req.app.state.g
        if b.expected_base.rstrip('/')!=g.ol.base:
            raise HTTPException(409,'云端账户或服务地址已变化，请刷新')
        job=Job(**recovery_target(g,ident,b.expected_prefix))
        return {'ids':g.submit([job])}

@app.get('/api/jobs/{ident}/evidence',dependencies=[Depends(auth)])
def job_evidence(req:Request,ident:str):
    g=req.app.state.g
    with closing(g.store.db()) as c:
        row=c.execute('select local,cloud,state from jobs where id=?',(ident,)).fetchone()
    if row is None or row['state']!='verified':
        raise HTTPException(404,'没有已完成核验的任务')
    p=safe_local(g.root,row['local'])
    fp=fingerprint(p)
    cp=cloudpath(g.prefix,row['cloud'])
    result=g.evidence.assess(ident,row['local'],cp,g.ol.base,fp)
    if result['state']=='record_matches':
        remote=g.ol.get(cp)
        if (not isinstance(remote,dict) or remote.get('is_dir') or remote.get('size')!=fp[2]
                or remote_sha1(remote)!=result['sha1'] or fingerprint(p)!=fp):
            result={'state':'changed','detail':'云端元数据或本地文件已变化，请重新核验'}
        else:
            result['state']='metadata_matches'
            result['detail']='本地状态与原核验记录匹配，云端大小及SHA-1重新查询一致；真实播放、硬链接及做种检查仍需完成'
    return {**result,'local':row['local'],'cloud':row['cloud'],'can_delete':False}

@app.get('/api/cleanup-preview',dependencies=[Depends(auth)])
def preview(req:Request,path:str):
    g=req.app.state.g; p=safe_local(g.root,path); fp=fingerprint(p); st=p.stat()
    return {'size':st.st_size,'allocated_bytes':st.st_blocks*512 if hasattr(st,'st_blocks') else None,'inode':fp[1],'hardlinks':fp[-1],'qb':qb_guard(p,g.settings),'can_delete':False,'reason':'本版本不执行删除；需完成 STRM 对应关系、全部硬链接及真实群晖验收'}


class BatchReview(BaseModel):
    ids: list[str] = Field(min_length=1,max_length=50)

@app.post('/api/cleanup-batch-preview',dependencies=[Depends(auth),Depends(mutation)])
def cleanup_batch(req:Request,b:BatchReview):
    from .batch_cleanup import preview
    g=req.app.state.g
    return {'rows':preview(g,b.ids,g.store.path),'can_delete':False}

@app.get('/api/cleanup-review',dependencies=[Depends(auth)])
def cleanup_review(req:Request,local:str,cloud:str):
    from .cleanup_review import review
    g=req.app.state.g
    return review(g,local,cloud,g.settings['STRM_SCAN_DIR'])

@app.get('/api/diagnostics/cloud',dependencies=[Depends(auth)])
def diagnose_cloud(req:Request,path:str=''):
    from .audit import cloud_diagnostic
    return cloud_diagnostic(req.app.state.g,path)

@app.get('/api/diagnostics/links',dependencies=[Depends(auth)])
def diagnose_links(req:Request,path:str):
    from .audit import inspect_links
    g=req.app.state.g
    return inspect_links(g.root,safe_local(g.root,path))

@app.get('/api/diagnostics/strm',dependencies=[Depends(auth)])
def diagnose_strm(req:Request,strm:str,cloud:str):
    from .audit import inspect_strm
    if not parts(cloud): raise ValueError('云端路径不能为空')
    g=req.app.state.g
    return inspect_strm(g.root,strm,cloud,g.settings['STRM_URL_PREFIX'])


class AccountUpdate(BaseModel):
    username: str = Field(min_length=1,max_length=256)
    password: str = Field(min_length=1,max_length=1024)
    current_password: str = Field(default='',max_length=1024)

@app.get('/api/account',dependencies=[Depends(auth)])
def account_info(req:Request):
    return {'username':req.app.state.account.values['username']}

@app.put('/api/account',dependencies=[Depends(auth),Depends(mutation)])
def account_update(req:Request,b:AccountUpdate):
    with req.app.state.config_lock:
        account=req.app.state.account
        if cookie_auth(req):
            username,password=account.values['username'],b.current_password
        else:
            username,password=basic_credentials(req.headers.get('Authorization',''))
        if not account.check(username,password):
            raise HTTPException(403,'当前密码错误，未修改账号')
        account.update(b.username,b.password)
        req.app.state.sessions.revoke_all()
    response=JSONResponse({'username':b.username,'detail':'账号已保存，请使用新凭证重新登录'})
    response.delete_cookie(COOKIE,path='/',httponly=True,samesite='lax',secure=req.url.scheme=='https')
    return response

@app.get('/api/settings/snapshot',dependencies=[Depends(auth)])
def settings_snapshot(req:Request):
    # Pure local read: no 115 token refresh, network, or cleanup socket.
    from .native_upload_limit import report
    g=req.app.state.g
    values=g.settings
    return {'values':service_settings.public(values),
            'upload_allowed':g.allow_upload,'egress':report(g),
            'username':req.app.state.account.values['username'],
            'active_jobs':g.store.active_count(),
            'auto_release':g.store.auto_summary(g.auto_session)}

@app.get('/api/settings',dependencies=[Depends(auth)])
def get_settings(req:Request):
    g=req.app.state.g
    return {'values':service_settings.public(g.settings),'cloud_identity':cloud_identity(g), 'upload_enabled':g.upload_enabled(), 'upload_allowed':g.allow_upload,
            'media_root':str(g.root),'active_jobs':g.store.active_count()}

@app.put('/api/settings',dependencies=[Depends(auth),Depends(mutation)])
async def put_settings(req:Request):
    from starlette.concurrency import run_in_threadpool
    try:
        patch=await req.json()
    except Exception:
        raise HTTPException(400,'配置请求格式错误') from None
    def apply():
        with req.app.state.config_lock:
            g=req.app.state.g
            if g.store.active_count() or any(g.store.auto_summary(g.auto_session).get(x) for x in ('pending','sent')):
                raise HTTPException(409,'有迁移、核验或自动释放任务，请在任务结束后保存配置')
            with maintenance_lock(g.store.path,exclusive=True,create=True):
                return apply_values(g)
    def apply_values(g):
            values=service_settings.merge(g.settings,patch)
            if values['STRM_SCAN_DIR']!=g.settings['STRM_SCAN_DIR'] and not safe_local(g.root,values['STRM_SCAN_DIR']).is_dir():
                raise ValueError('所选 STRM 目录不存在或未挂载')
            new=copy(g)
            configure_cloud(new,values)
            if values.get('CLOUD_BACKEND')=='115':
                # Read-only account/root validation before changing the persisted route.
                new.ol.listing(new.prefix,1)
            service_settings.save(req.app.state.settings_path,values)
            req.app.state.g=new
            return {'values':service_settings.public(values),'cloud_identity':cloud_identity(new), 'upload_enabled':new.upload_enabled(), 'upload_allowed':new.allow_upload,
                    'media_root':str(new.root),'active_jobs':0}
    return await run_in_threadpool(apply)


from .migration_plan import install as install_migration
install_migration(app, auth, mutation)


from .native_upload_limit import install as install_native_upload_limit
install_native_upload_limit(app, auth, mutation)

@app.get('/api/diagnostics/playback',dependencies=[Depends(auth)])
def diagnose_playback(req:Request,cloud:str):
    from .playback import observe
    return observe(req.app.state.g,cloud)

from .web_cleanup import install as install_web_cleanup
install_web_cleanup(app, auth, mutation)
