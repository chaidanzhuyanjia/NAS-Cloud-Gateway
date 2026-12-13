"""Personal NAS gateway: read-only local mounts, authenticated cloud links and migration jobs."""
import os, re, time, json, sqlite3, hashlib, secrets, stat, threading, posixpath, logging
from pathlib import Path, PurePosixPath
from copy import copy
from . import settings as service_settings
from urllib.parse import urlsplit, urlunsplit, quote
from contextlib import asynccontextmanager, closing
from concurrent.futures import ThreadPoolExecutor
import httpx
from fastapi import FastAPI, HTTPException, Depends, Header, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import FileResponse, RedirectResponse, HTMLResponse, JSONResponse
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

class JobStore:
    def __init__(self,path):
        self.path=str(path); Path(path).parent.mkdir(parents=True,exist_ok=True)
        with closing(self.db()) as c:
            c.execute('create table if not exists jobs(id text primary key, local text, cloud text, mode text, state text, done integer, total integer, detail text, updated real)')
            c.execute("update jobs set state='interrupted',detail='服务重启，需重新核验' where state in ('queued','hashing','uploading','verifying')")
    def db(self):
        c=sqlite3.connect(self.path,timeout=15,isolation_level=None); c.row_factory=sqlite3.Row; return c
    def add(self,local,cloud,mode):
        ident=secrets.token_hex(12)
        with closing(self.db()) as c: c.execute('insert into jobs values(?,?,?,?,?,?,?,?,?)',(ident,local,cloud,mode,'queued',0,0,'',time.time()))
        return ident
    def update(self,id,state,done=0,total=0,detail=''):
        with closing(self.db()) as c: c.execute('update jobs set state=?,done=?,total=?,detail=?,updated=? where id=?',(state,done,total,detail,time.time(),id))
    def active_count(self):
        with closing(self.db()) as c: return c.execute("select count(*) from jobs where state in ('queued','hashing','uploading','verifying')").fetchone()[0]
    def rows(self):
        with closing(self.db()) as c: return [dict(r) for r in c.execute('select * from jobs order by updated desc limit 200')]

class Job(BaseModel):
    local: str = Field(max_length=2048)
    cloud: str = Field(max_length=2048)
    mode: str='verify'

class Batch(BaseModel):
    jobs: list[Job] = Field(min_length=1,max_length=100)

class Gateway:
    def __init__(self,root,cloudprefix,ol,store,allow_upload=False):
        self.root=Path(root);
        if not parts(cloudprefix): raise ValueError('云端范围不能为空')
        self.prefix=cloudprefix; self.ol=ol; self.store=store; self.allow_upload=allow_upload; self.pool=ThreadPoolExecutor(max_workers=1); self.lock=threading.Lock()
    def submit(self,jobs):
        for j in jobs:
            if j.mode not in ('verify','upload'): raise ValueError('未知任务')
            if j.mode=='upload' and not self.allow_upload: raise ValueError('上传未启用：先验证独立 OpenList 实际公网出口限速')
            p=safe_local(self.root,j.local); fingerprint(p); cp=cloudpath(self.prefix,j.cloud)
            if not parts(j.cloud): raise ValueError('云端文件路径不能为空')
        ids=[]
        with self.lock:
            active=self.store.active_count()
            if active+len(jobs)>100: raise ValueError('任务队列已满')
            for j in jobs:
                i=self.store.add(j.local,j.cloud,j.mode); ids.append(i); self.pool.submit(self.run,i,j)
        return ids
    def run(self,i,j):
        try:
            p=safe_local(self.root,j.local); fp=fingerprint(p); size=fp[2]; cp=cloudpath(self.prefix,j.cloud)
            last=[0.0]
            def progress(state,n):
                t=time.monotonic()
                if t-last[0]>=0.5 or n==size: self.store.update(i,state,n,size); last[0]=t
            self.store.update(i,'hashing',0,size)
            h=sha1_file(p,lambda n:progress('hashing',n))
            if fingerprint(p)!=fp: raise ValueError('本地文件已变化')
            if j.mode=='upload':
                parent,name=posixpath.split(cp)
                # Check ALL pages; never intentionally overwrite existing cloud object.
                page=1
                while True:
                    listing=self.ol.listing(parent,page); items=listing.get('content') or []
                    if any(x.get('name')==name for x in items): raise ValueError('云端同名文件已存在，请使用核验任务')
                    total=listing.get('total')
                    if not isinstance(total,int) or total<0: raise ValueError('不能确认云端目录完整性')
                    if page*100>=total: break
                    if not items or page>=10000: raise ValueError('云端目录分页异常')
                    page+=1
                self.store.update(i,'uploading',0,size)
                self.ol.put(cp,p,h,lambda n:progress('uploading',n))
            self.store.update(i,'verifying',0,size)
            d=self.ol.get(cp)
            if d.get('is_dir') or d.get('size')!=size: raise ValueError('云端大小不符或不是文件')
            rh=remote_sha1(d)
            if rh is None: raise ValueError('云端未提供明确 SHA-1，不能确认完整性')
            if rh!=h: raise ValueError('SHA-1 不一致')
            if fingerprint(p)!=fp: raise ValueError('本地文件已变化')
            self.store.update(i,'verified',size,size,'云端元数据大小及 SHA-1 匹配；未删除本地文件')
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
            if fp[-1]>1: return '存在多个硬链接；必须完整定位所有链接后再清理'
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
            return '当前任务列表未发现同 inode；仍需 STRM、打开句柄及完整路径验证'
    except Exception: return 'qBittorrent 检查失败；禁止清理'

def make_openlist(values):
    return OpenList(values['OPENLIST_URL'], values['OPENLIST_TOKEN'], values['OPENLIST_PUBLIC_URL'], [h.strip().lower() for h in values['CLOUD_HOSTS'].split(',') if h.strip()])

@asynccontextmanager
async def lifespan(app):
    if not env('GATEWAY_PASSWORD'): raise RuntimeError('请设置网关登录密码')
    db = env('DB_PATH','/data/jobs.sqlite')
    app.state.settings_path = Path(db).with_name('service-settings.json')
    app.state.config_lock = threading.Lock()
    values = service_settings.load(app.state.settings_path)
    app.state.g=Gateway(env('MEDIA_ROOT','/media'),values['CLOUD_PREFIX'],make_openlist(values),JobStore(db),flag('UPLOAD_ENABLED') and flag('EGRESS_LIMIT_VERIFIED'))
    app.state.g.settings = values
    app.state.metrics={'local_requests':0,'cloud_candidate':0,'openlist_redirect_or_proxy':0}
    yield
    app.state.g.pool.shutdown(wait=False,cancel_futures=True)

app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
def auth(c:HTTPBasicCredentials=Depends(security)):
    ok=secrets.compare_digest(c.username.encode(),env('GATEWAY_USERNAME','admin').encode()) & secrets.compare_digest(c.password.encode(),env('GATEWAY_PASSWORD').encode())
    if not ok or not env('GATEWAY_PASSWORD'): raise HTTPException(401,'认证失败',headers={'WWW-Authenticate':'Basic'})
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
    g=req.app.state.g; return {'upload_enabled':g.allow_upload,'cleanup_enabled':False,'cloud_configured':bool(g.ol.token and g.ol.base),'metrics':req.app.state.metrics,'emby_url':g.settings['EMBY_URL'],'openlist_url':g.ol.public}
@app.get('/api/list',dependencies=[Depends(auth)])
def listing(req:Request,source:str,path:str='',page:int=1):
    g=req.app.state.g
    if source=='local': return {'content':g.local_list(path)}
    if source!='cloud' or not 1<=page<=10000: raise ValueError('参数无效')
    data=g.ol.listing(cloudpath(g.prefix,path),page)
    return {'content':[{'name':x['name'],'size':x.get('size',0),'is_dir':x.get('is_dir',False)} for x in data.get('content') or [] if 'immich' not in x['name'].casefold()], 'total':data.get('total')}
@app.api_route('/download',methods=['GET','HEAD'],dependencies=[Depends(auth)])
def download(req:Request,source:str,path:str):
    g=req.app.state.g
    if source=='local':
        p=safe_local(g.root,path); fingerprint(p); req.app.state.metrics['local_requests']+=1; return FileResponse(p,media_type='application/octet-stream',filename=p.name)
    if source!='cloud': raise ValueError('未知数据源')
    url,mode=g.ol.link(cloudpath(g.prefix,path)); req.app.state.metrics[mode]+=1; return RedirectResponse(url,302)
@app.post('/api/jobs',dependencies=[Depends(auth),Depends(mutation)],status_code=202)
def create(req:Request,b:Batch):
    with req.app.state.config_lock:
        return {'ids':req.app.state.g.submit(b.jobs)}
@app.get('/api/jobs',dependencies=[Depends(auth)])
def jobs(req:Request): return req.app.state.g.store.rows()
@app.get('/api/cleanup-preview',dependencies=[Depends(auth)])
def preview(req:Request,path:str):
    g=req.app.state.g; p=safe_local(g.root,path); fp=fingerprint(p); st=p.stat()
    return {'size':st.st_size,'allocated_bytes':st.st_blocks*512,'inode':fp[1],'hardlinks':fp[-1],'qb':qb_guard(p,g.settings),'can_delete':False,'reason':'本版本不执行删除；需完成 STRM 对应关系、全部硬链接及真实群晖验收'}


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


@app.get('/api/settings',dependencies=[Depends(auth)])
def get_settings(req:Request):
    g=req.app.state.g
    return {'values':service_settings.public(g.settings),'upload_enabled':g.allow_upload,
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
            if g.allow_upload and any(values[k]!=g.settings[k] for k in ('OPENLIST_URL','OPENLIST_TOKEN','CLOUD_PREFIX')):
                raise HTTPException(409,'上传已启用，更改云端连接前需重新核实出口限速')
            new=copy(g)
            new.settings=values
            new.ol=make_openlist(values)
            new.prefix=values['CLOUD_PREFIX']
            service_settings.save(req.app.state.settings_path,values)
            req.app.state.g=new
            return {'values':service_settings.public(values),'upload_enabled':new.allow_upload,
                    'media_root':str(new.root),'active_jobs':0}
    return await run_in_threadpool(apply)


from .migration_plan import install as install_migration
install_migration(app, auth, mutation)
