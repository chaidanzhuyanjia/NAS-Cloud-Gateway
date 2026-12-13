"""Personal NAS migration: read-only local mounts, verified 115 transfer and safe cleanup."""
import os, re, time, json, sqlite3, hashlib, secrets, stat, threading, posixpath, logging
from pathlib import Path, PurePosixPath
from copy import copy
from . import settings as service_settings
from .job_store import JobStore, MAX_BATCH
from .cloud_ops import prepare_upload
from .recovery import recovery_target
from .evidence import Evidence
from .account import Account, basic_credentials
from .native115 import run_rapid, client_from
from .pan_tokens import Tokens
from urllib.parse import urlsplit, urlunsplit, quote
from contextlib import asynccontextmanager, closing
from concurrent.futures import ThreadPoolExecutor
import httpx
from fastapi import FastAPI, HTTPException, Depends, Header, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

log=logging.getLogger('gateway')
security=HTTPBasic()

def env(k, default=''): return os.environ.get(k,default)
def flag(k): return env(k).lower()=='true'
def parts(s):
    if not isinstance(s,str) or '\\' in s or '\x00' in s or any(ord(c)<32 for c in s): raise ValueError('非法路径')
    p=s.strip('/').split('/') if s.strip('/') else []
    if any(x in ('','.','..') or 'immich' in x.casefold() for x in p): raise ValueError('禁止访问的路径')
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

class OpenList:
    def __init__(self,base,token,public='',hosts=()):
        self.base=base.rstrip('/'); self.token=token; self.public=public.rstrip('/'); self.hosts=tuple(hosts)
    def api(self,endpoint,body):
        if not self.base or not self.token: raise ValueError('尚未配置 OpenList')
        with httpx.Client(timeout=30,follow_redirects=False,trust_env=False) as c:
            r=c.post(self.base+'/api/fs/'+endpoint,json=body,headers={'Authorization':self.token})
            r.raise_for_status(); j=r.json()
        if j.get('code')!=200: raise ValueError('OpenList 接口未成功: '+str(j.get('code')))
        return j.get('data')
    def get(self,path): return self.api('get',{'path':path,'refresh':True})
    def listing(self,path,page=1): return self.api('list',{'path':path,'page':page,'per_page':100,'refresh':True})
    def link(self,path,metadata=None):
        d=self.get(path) if metadata is None else metadata
        if d.get('is_dir'): raise ValueError('目录不能下载')
        u=urlsplit(d.get('raw_url') or ''); base=urlsplit(self.base); public=urlsplit(self.public)
        if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.fragment: raise ValueError('无可用下载链接')
        if u.netloc==base.netloc and u.scheme==base.scheme:
            if public.scheme!='https' or not public.netloc or not u.path.startswith(('/d/','/p/')): raise ValueError('需要配置 OpenList 公网 HTTPS 地址')
            return urlunsplit((public.scheme,public.netloc,public.path.rstrip('/')+u.path,u.query,'')), 'openlist_redirect_or_proxy'
        if u.scheme=='https' and any(u.hostname==h or u.hostname.endswith('.'+h) for h in self.hosts):
            if d.get('header') not in (None,'',{},[]): raise ValueError('云端需要额外请求头，不能透明302')
            return u.geturl(),'cloud_candidate'
        raise ValueError('下载链接主机未授权')
    def put(self,path,p,digest,progress,rate=125000):
        size=p.stat().st_size
        def chunks():
            n=0; t=time.monotonic()
            with p.open('rb') as f:
                for b in iter(lambda:f.read(64*1024),b''):
                    n+=len(b); delay=n/rate-(time.monotonic()-t)
                    if delay>0: time.sleep(delay)
                    yield b; progress(n)
        headers={'Authorization':self.token,'File-Path':quote(path,safe=''),'As-Task':'false','Content-Length':str(size),'Content-Type':'application/octet-stream','X-File-Sha1':digest}
        with httpx.Client(timeout=httpx.Timeout(300,connect=15),follow_redirects=False,trust_env=False) as c:
            r=c.put(self.base+'/api/fs/put',headers=headers,content=chunks()); r.raise_for_status(); j=r.json()
        if j.get('code')!=200: raise ValueError('OpenList 上传未成功')

class Job(BaseModel):
    local: str = Field(max_length=2048)
    cloud: str = Field(max_length=2048)
    mode: str='verify'

class Batch(BaseModel):
    jobs: list[Job] = Field(min_length=1,max_length=MAX_BATCH)

class Gateway:
    def __init__(self,root,cloudprefix,ol,store,allow_upload=False):
        self.root=Path(root);
        if not parts(cloudprefix): raise ValueError('云端范围不能为空')
        self.prefix=cloudprefix; self.ol=ol; self.store=store; self.allow_upload=allow_upload; self.pool=ThreadPoolExecutor(max_workers=1); self.lock=threading.Lock(); self.evidence=Evidence(store.path); self.pan_tokens=Tokens(Path(store.path).with_name('pan115-tokens.json'))
        self.egress_check=None
    def upload_enabled(self):
        return self.allow_upload and (self.egress_check is None or self.egress_check())
    def require_upload(self):
        if not self.upload_enabled(): raise ValueError('普通上传未启用：请核实当前115连接及限速配置')
    def submit(self,jobs):
        if any(j.mode=='upload' for j in jobs): self.require_upload()
        for j in jobs:
            if j.mode not in ('verify','upload','rapid'): raise ValueError('未知任务')
            if j.mode=='rapid': client_from(self)
            p=safe_local(self.root,j.local); fingerprint(p); cp=cloudpath(self.prefix,j.cloud)
            if not parts(j.cloud): raise ValueError('云端文件路径不能为空')
        normalized=[Job(local='/'.join(parts(j.local)),cloud='/'.join(parts(j.cloud)),mode=j.mode) for j in jobs]
        with self.lock:
            ids=self.store.add_many((j.local,j.cloud,j.mode) for j in normalized)
            for i,j in zip(ids,normalized):
                self.pool.submit(self.run,i,j)
        return ids
    def run(self,i,j):
        if not self.store.claim(i):
            return
        try:
            p=safe_local(self.root,j.local); fp=fingerprint(p); size=fp[2]; cp=cloudpath(self.prefix,j.cloud)
            last=[0.0]
            def progress(state,n):
                t=time.monotonic()
                if t-last[0]>=0.5 or n==size: self.store.update(i,state,n,size); last[0]=t
            self.store.update(i,'hashing',0,size)
            h=sha1_file(p,lambda n:progress('hashing',n))
            if fingerprint(p)!=fp: raise ValueError('本地文件已变化')
            outcome='核验任务'
            if j.mode=='rapid':
                self.store.update(i,'uploading',0,size,'仅发送哈希及控制请求，不上传文件内容')
                outcome=run_rapid(self,j.cloud,p,fp,h)
            if j.mode=='upload':
                self.require_upload()
                if getattr(self.ol,'direct',False) is True:
                    self.store.update(i,'uploading',0,size)
                    try:
                        rate=min(int(getattr(self,'settings',{}).get('UPLOAD_RATE_KBPS','1000'))*125,120*1024)
                        outcome=self.ol.transfer(cp,p,fp,h,lambda n:progress('uploading',n),rate=rate)
                    except (httpx.HTTPError,ValueError,OSError):
                        outcome='直连上传未确认，重新查询目标（不自动重传）'
                else:
                    cp,exists=prepare_upload(self.ol,self.prefix,j.cloud,parts,allow_existing=True)
                    if fingerprint(p)!=fp: raise ValueError('本地文件已变化')
                    if exists:
                        outcome='已有目标复核（未上传）'
                    else:
                        self.require_upload()
                        self.store.update(i,'uploading',0,size)
                        try:
                            rate=min(int(getattr(self,'settings',{}).get('UPLOAD_RATE_KBPS','1000'))*125,120*1024)
                            self.ol.put(cp,p,h,lambda n:progress('uploading',n),rate=rate)
                            outcome='OpenList 上传返回成功（是否秒传未知）'
                        except (httpx.HTTPError,ValueError,OSError):
                            outcome='上传响应异常，重新查询目标（未自动重传）'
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
            self.store.update(i,'verified',size,size,outcome+'；云端元数据大小及 SHA-1 匹配；未删除本地文件')
        except Exception as e:
            # Do not store upstream error strings that may contain private URLs/tokens.
            msg=str(e) if type(e) is ValueError else '上游或文件操作失败，请检查配置及服务状态'
            self.store.update(i,'blocked',detail=msg)
    def local_list(self,path):
        p=safe_local(self.root,path)
        out=[]
        for x in sorted(p.iterdir(),key=lambda x:(not x.is_dir(),x.name.casefold())):
            if x.is_symlink() or 'immich' in x.name.casefold(): continue
            st=x.stat()
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)): continue
            out.append({'name':x.name,'is_dir':x.is_dir(),'size':st.st_size,'links':st.st_nlink})
        return out

# qBittorrent guard: read-only, checks all torrents, not only actively seeding.
def qb_guard(p, config=None):
    get = config.get if config is not None else env
    base=get('QB_URL').rstrip('/'); hostprefix=get('QB_PATH_PREFIX'); mountprefix=get('QB_MOUNT_PREFIX')
    if not all((base,hostprefix,mountprefix,get('QB_USERNAME'),get('QB_PASSWORD'))): return 'qBittorrent 未配置；禁止清理'
    try:
        with httpx.Client(timeout=30,follow_redirects=False,trust_env=False) as c:
            r=c.post(base+'/api/v2/auth/login',data={'username':get('QB_USERNAME'),'password':get('QB_PASSWORD')},headers={'Referer':base+'/'}); r.raise_for_status()
            if r.text.strip()!='Ok.': raise ValueError()
            r=c.get(base+'/api/v2/torrents/info'); r.raise_for_status(); ts=r.json()
            if not isinstance(ts,list): raise ValueError()
            fp=fingerprint(p)
            for t in ts:
                save=PurePosixPath(t['save_path']); content=PurePosixPath(t['content_path']); prefix=PurePosixPath(hostprefix)
                r=c.get(base+'/api/v2/torrents/files',params={'hash':t['hash']}); r.raise_for_status(); files=r.json()
                if not isinstance(files,list) or not files: raise ValueError()
                # qBittorrent names are relative to save_path. Reject unknown mapping.
                for f in files:
                    rel=parts(f['name']); raw=save.joinpath(*rel)
                    if not raw.is_relative_to(prefix) or not content.is_relative_to(prefix): return '存在未映射做种目录；禁止清理'
                    q=safe_local(mountprefix,str(raw.relative_to(prefix)))
                    if not q.exists(): return '做种文件路径未确认；禁止清理'
                    if q.samefile(p): return 'qBittorrent 任务仍引用该文件；禁止清理'
            if fingerprint(p)!=fp: return '文件状态变化；禁止清理'
            return '当前任务列表未发现同 inode；仍需 STRM、打开句柄及完整路径验证'
    except Exception: return 'qBittorrent 检查失败；禁止清理'

def make_openlist(values):
    return OpenList(values['OPENLIST_URL'], values['OPENLIST_TOKEN'], values['OPENLIST_PUBLIC_URL'], [h.strip().lower() for h in values['CLOUD_HOSTS'].split(',') if h.strip()])

def make_cloud(values,tokens=None):
    if values.get('CLOUD_BACKEND')=='115':
        from .direct115 import NativeCloud
        return NativeCloud(values,tokens=tokens)
    return make_openlist(values)

def cloud_identity(g):
    try:return g.ol.base if g.ol.token else ''
    except (ValueError,httpx.HTTPError,OSError):return ''

def configure_cloud(g,values):
    g.settings=values;g.ol=make_cloud(values,g.pan_tokens);g.prefix=values['CLOUD_PREFIX']
    if values.get('CLOUD_BACKEND')=='115':
        g.allow_upload=flag('UPLOAD_ENABLED')
        g.egress_check=lambda:g.ol.ready()
    else:
        from .native_upload_limit import upload_policy_ready
        g.allow_upload=flag('UPLOAD_ENABLED') and flag('OPENLIST_UPLOAD_VERIFIED')
        g.egress_check=lambda:upload_policy_ready(g.ol,g.prefix)
    return g

@asynccontextmanager
async def lifespan(app):
    db = env('DB_PATH','/data/jobs.sqlite')
    Path(db).parent.mkdir(parents=True,exist_ok=True)
    app.state.account=Account(Path(db).with_name('account.json'),env('GATEWAY_USERNAME','admin'),env('GATEWAY_PASSWORD'))
    app.state.settings_path = Path(db).with_name('service-settings.json')
    app.state.config_lock = threading.Lock()
    values = service_settings.load(app.state.settings_path)
    app.state.g=Gateway(env('MEDIA_ROOT','/media'),values['CLOUD_PREFIX'],make_openlist(values),JobStore(db),flag('UPLOAD_ENABLED') and flag('OPENLIST_UPLOAD_VERIFIED'))
    configure_cloud(app.state.g,values)
    yield
    app.state.g.pool.shutdown(wait=False,cancel_futures=True)

app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
def auth(req:Request):
    username,password=basic_credentials(req.headers.get('Authorization',''))
    if not req.app.state.account.check(username,password):
        raise HTTPException(401,'认证失败',headers={'WWW-Authenticate':'Basic realm="NAS Cloud Gateway", charset="UTF-8"'})
def mutation(x_gateway_action:str=Header(default='')):
    if x_gateway_action!='1': raise HTTPException(403,'缺少操作请求头')
@app.middleware('http')
async def headers(req,call_next):
    r=await call_next(req); r.headers['Cache-Control']='no-store'; r.headers['Referrer-Policy']='no-referrer'; r.headers['X-Content-Type-Options']='nosniff'; r.headers['X-Frame-Options']='DENY'; r.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'"; return r
@app.exception_handler(ValueError)
async def bad(req,e): return JSONResponse({'detail':str(e)},400)
@app.exception_handler(httpx.HTTPError)
async def upstream(req,e): return JSONResponse({'detail':'上游服务请求失败'},502)
@app.exception_handler(OSError)
async def os_error(req,e): return JSONResponse({'detail':'文件或存储访问失败'},400)
@app.get('/health')
def health(): return {'status':'ok'}
@app.get('/',dependencies=[Depends(auth)])
def home(): return HTMLResponse(Path(__file__).with_name('index.html').read_text())
@app.get('/ui.js',dependencies=[Depends(auth)])
def script(): return FileResponse(Path(__file__).with_name('ui.js'),media_type='application/javascript')
@app.get('/migration-ui.js',dependencies=[Depends(auth)])
def migration_script(): return FileResponse(Path(__file__).with_name('migration-ui.js'),media_type='application/javascript')
@app.get('/ui.css',dependencies=[Depends(auth)])
def css(): return FileResponse(Path(__file__).with_name('ui.css'),media_type='text/css')
@app.get('/api/status',dependencies=[Depends(auth)])
def status(req:Request):
    g=req.app.state.g; return {'upload_enabled':g.upload_enabled(),'cleanup_enabled':False,'gateway_upload_kbps':int(g.settings['UPLOAD_RATE_KBPS']),'egress_verified':flag('OPENLIST_UPLOAD_VERIFIED'),'cloud_configured':bool(g.ol.token),'cloud_backend':g.settings.get('CLOUD_BACKEND','openlist')}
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
    return req.app.state.g.store.page(limit,offset,state)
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
    username: str
    password: str

@app.get('/api/account',dependencies=[Depends(auth)])
def account_info(req:Request):
    return {'username':req.app.state.account.values['username']}

@app.put('/api/account',dependencies=[Depends(auth),Depends(mutation)])
def account_update(req:Request,b:AccountUpdate):
    with req.app.state.config_lock:
        username,password=basic_credentials(req.headers.get('Authorization',''))
        account=req.app.state.account
        if not account.check(username,password):
            raise HTTPException(401,'登录凭证已变化')
        account.update(b.username,b.password)
    return {'username':b.username,'detail':'账号已保存，请使用新凭证重新登录'}

@app.get('/api/settings',dependencies=[Depends(auth)])
def get_settings(req:Request):
    g=req.app.state.g
    return {'values':service_settings.public(g.settings),'cloud_identity':cloud_identity(g), 'upload_enabled':g.upload_enabled(),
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
            if g.store.active_count():
                raise HTTPException(409,'有迁移或核验任务正在运行，请在任务结束后保存配置')
            values=service_settings.merge(g.settings,patch)
            if values['STRM_SCAN_DIR']!=g.settings['STRM_SCAN_DIR'] and not safe_local(g.root,values['STRM_SCAN_DIR']).is_dir():
                raise ValueError('所选 STRM 目录不存在或未挂载')
            if g.allow_upload and values.get('CLOUD_BACKEND')=='openlist' and g.settings.get('CLOUD_BACKEND')=='openlist' and any(values[k]!=g.settings[k] for k in ('OPENLIST_URL','OPENLIST_TOKEN','CLOUD_PREFIX')):
                raise HTTPException(409,'上传已启用，更改云端连接前需重新核实出口限速')
            new=copy(g)
            configure_cloud(new,values)
            if values.get('CLOUD_BACKEND')=='115':
                # Read-only account/root validation before changing the persisted route.
                new.ol.listing(new.prefix,1)
            service_settings.save(req.app.state.settings_path,values)
            req.app.state.g=new
            return {'values':service_settings.public(values),'cloud_identity':cloud_identity(new), 'upload_enabled':new.upload_enabled(),
                    'media_root':str(new.root),'active_jobs':0}
    return await run_in_threadpool(apply)


from .migration_plan import install as install_migration
install_migration(app, auth, mutation)


from .native_upload_limit import install as install_native_upload_limit
install_native_upload_limit(app, auth)

@app.get('/api/diagnostics/playback',dependencies=[Depends(auth)])
def diagnose_playback(req:Request,cloud:str):
    from .playback import observe
    return observe(req.app.state.g,cloud)

from .cleanup_control import install as install_cleanup_control
install_cleanup_control(app, auth, mutation)
