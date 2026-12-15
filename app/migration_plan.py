"""Read-only migration preview and explicit submission to the existing queue."""
import hashlib
import json
import os
import re
import stat
import secrets
import threading
import time
from pathlib import Path
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool

SCAN_REPORT_INTERVAL = 256
SYSTEM_NAMES = {'@eadir', '#recycle', '@tmp', '.snapshot', '.nas115-isolation'}
MEDIA_SUFFIXES = set('.mkv .mp4 .m4v .avi .mov .wmv .flv .webm .ts .m2ts .mts .mpg .mpeg .rmvb .vob .iso .mp3 .flac .wav .aac .m4a .alac .ogg .opus .ape .dsf .dff .wma'.split())


VIDEO_SUFFIXES = set('.mkv .mp4 .m4v .avi .mov .wmv .flv .webm .ts .m2ts .mts .mpg .mpeg .rmvb .vob .iso'.split())

class PlanRequest(BaseModel):
    sources: list[str] = Field(min_length=1)
    destination: str = Field(default='', max_length=2048)
    mode: str = 'verify'
    include_extras: bool = False
    auto_release: StrictBool = False
    prompt_duplicate: StrictBool = False
    auto_duplicate: StrictBool = False


class SubmitRequest(PlanRequest):
    revision: str = Field(min_length=64, max_length=64)
    release_confirmed: StrictBool = False
    writers_paused: StrictBool = False


def excluded(name):
    return name.casefold() in SYSTEM_NAMES or 'immich' in name.casefold()


def scan_tree(path, relative):
    """Stream directory entries; only open ancestors, not a full directory stack."""
    info=path.lstat()
    yield path,relative,info
    if stat.S_ISDIR(info.st_mode) and not excluded(path.name):
        with os.scandir(path) as entries:
            for entry in entries:
                yield from scan_tree(Path(entry.path),relative+[entry.name])


def build_plan(g, data, report=None):
    from .gateway import parts, safe_local, fingerprint, cloudpath
    if (data.auto_release or data.auto_duplicate) and data.mode=='verify':raise ValueError('仅核验模式不允许自动释放')
    if data.auto_duplicate and data.prompt_duplicate:raise ValueError('不能同时启用旧版重复提示与自动清理')
    if data.mode not in ('verify', 'upload', 'rapid'):
        raise ValueError('未知迁移方式')
    upload_enabled=getattr(g,'upload_enabled',lambda:g.allow_upload)()
    if data.mode == 'upload' and not upload_enabled:
        raise ValueError('请在设置中开启普通上传')
    if data.mode == 'rapid':
        from .native115 import client_from
        client_from(g)
    root = Path(g.root).resolve(strict=True)
    dest = parts(data.destination)
    if any(excluded(x) for x in dest):
        raise ValueError('目标目录不允许访问')
    rows, seen, targets, fingerprints = [], {}, {}, []
    cloud_base=g.ol.base
    store=getattr(g,'store',None)
    protected=store.protected_migrations(cloud_base) if store is not None and data.mode!='verify' else {}
    protected_skips=[]
    active_skips=[]
    active=store.active_migrations() if store is not None and data.mode!='verify' else {}
    skipped = examined = 0
    for source in data.sources:
        segments = parts(source)
        if not segments or any(excluded(x) for x in segments):
            raise ValueError('请选择明确的本地文件或媒体文件夹')
        source_path = safe_local(root, source)
        for path,relative,info in scan_tree(source_path,[source_path.name]):
            examined += 1
            if report and examined%SCAN_REPORT_INTERVAL==0:
                report(examined,len(rows),len(protected_skips),len(active_skips))
            if stat.S_ISLNK(info.st_mode) or excluded(path.name):
                skipped += 1
                continue
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode):
                skipped += 1
                continue
            if not data.include_extras and path.suffix.lower() not in MEDIA_SUFFIXES:
                skipped += 1
                continue
            local = path.relative_to(root).as_posix()
            cloud = '/'.join(dest + relative)
            safe_local(root, local)
            cloudpath(g.prefix, cloud)
            if local in seen:
                if seen[local] != cloud:
                    raise ValueError('同时选择了父目录和子文件，请取消重叠选择')
                continue
            if cloud in targets:
                raise ValueError('多个源文件对应同一目标，请调整选择或目标目录')
            fp = fingerprint(path)
            seen[local] = cloud
            targets[cloud] = local
            record=protected.get((local,cloud))
            if record and record['cloud_path']==cloudpath(g.prefix,cloud) and re.fullmatch('[0-9a-f]{40}',record['sha1'] or ''):
                try: unchanged=json.loads(record['local_fp'])==list(fp)
                except (TypeError,ValueError): unchanged=False
                if unchanged:
                    protected_skips.append((local,cloud,record['id'],fp))
                    continue
            if cloud in active:
                if active[cloud]['local']!=local:
                    raise ValueError('云端目标已被另一迁移任务占用，请核对目标目录')
                active_skips.append((local,cloud,active[cloud]['id'],fp))
                continue
            rows.append({'local': local, 'cloud': cloud, 'size': fp[2]})
            fingerprints.append((local, fp))
    if report:report(examined,len(rows),len(protected_skips),len(active_skips))
    if not rows and not protected_skips and not active_skips:
        raise ValueError('所选目录没有可处理的普通文件')
    rows.sort(key=lambda r: r['local'])
    # The revision detects changes between preview and submission, not an authorization token.
    revision = hashlib.sha256(json.dumps([id(g), g.prefix, cloud_base, data.mode, data.include_extras, data.auto_release, data.prompt_duplicate, data.auto_duplicate, rows,
                                          sorted(fingerprints),sorted(protected_skips),sorted(active_skips)], ensure_ascii=False).encode()).hexdigest()
    return {'rows': rows, 'count': len(rows), 'logical_bytes': sum(r['size'] for r in rows),
            'skipped': skipped, 'seed_skipped':len(protected_skips), 'active_skipped':len(active_skips), 'examined':examined, 'revision': revision, 'cloud_prefix': g.prefix,
            'mode': data.mode, 'upload_enabled': upload_enabled, 'auto_release':data.auto_release, 'prompt_duplicate':data.prompt_duplicate, 'auto_duplicate':data.auto_duplicate,
            'note': '仅预览路径和逻辑文件大小；自动迁移和仅秒传可创建目标子目录；仅核验要求文件已存在。默认仅媒体文件；蓝光原盘完整结构须勾选全部文件。未校验文件内容，未上传或删除。'}


def mount_status(root):
    root = Path(root).resolve(strict=True)
    mounts = set()
    try:
        with open('/proc/self/mountinfo', encoding='utf-8') as file:
            for line in file:
                fields = line.split()
                if len(fields) > 5:
                    name = fields[4].replace('\\040', ' ').replace('\\011', '\t').replace('\\134', '\\')
                    if Path(name).parent == root:
                        mounts.add(name)
    except OSError:
        pass
    results = []
    with os.scandir(root) as entries:
        for entry in entries:
            if excluded(entry.name) or entry.is_symlink():
                continue
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                with os.scandir(entry.path) as children:
                    next(children, None)
                readable = True
            except OSError:
                readable = False
            results.append({'name': entry.name, 'path': entry.path, 'readable': readable,
                            'mount_detected': entry.path in mounts})
    return sorted(results, key=lambda row: row['name'])


def check_destination(g, destination):
    from .gateway import cloudpath
    directory = g.ol.listing(cloudpath(g.prefix, destination), 1)
    if not isinstance(directory, dict):
        raise ValueError('无法确认云端目标目录')
    if not isinstance(directory.get('content'), list) and not (directory.get('content') is None and directory.get('total') == 0):
        raise ValueError('无法确认云端目标目录')


def install(app, auth, mutation):
    from .gateway import Job
    router = APIRouter(prefix='/api/migration', dependencies=[Depends(auth)])

    @router.get('/mounts')
    def mounts(req: Request):
        return {'directories': mount_status(req.app.state.g.root)}

    def make_plan(g,data,report=None):
        result=build_plan(g,data,report)
        if result['count']:check_destination(g,data.destination)
        return result

    def enqueue(state,g,data,report=None):
        with state.config_lock:
            if state.g is not g:raise HTTPException(409,'网关配置已变化，请重新预览')
            result=build_plan(g,data,report)
            if result['revision']!=data.revision:raise HTTPException(409,'文件、在途任务或网关配置已变化，请重新预览')
            if not result['count']:return {'ids':[],'seed_skipped':result['seed_skipped'],'active_skipped':result['active_skipped']}
            if (data.auto_release or data.auto_duplicate) and not (data.release_confirmed and data.writers_paused):raise ValueError('须明确确认永久释放及暂停相关写入')
            check_destination(g,data.destination)
            jobs=[Job(local=r['local'],cloud=r['cloud'],mode=data.mode,prompt_duplicate=data.prompt_duplicate) for r in result['rows']]
            kwargs={'bulk':True}
            if data.auto_release:kwargs['auto_release']=True
            if data.auto_duplicate:kwargs['auto_duplicate']=True
            return {'ids':g.submit(jobs,**kwargs),'seed_skipped':result['seed_skipped'],'active_skipped':result['active_skipped']}

    @router.post('/plan', dependencies=[Depends(mutation)])
    def plan(req: Request, data: PlanRequest):
        return make_plan(req.app.state.g,data)

    @router.post('/submit', dependencies=[Depends(mutation)], status_code=202)
    def submit(req: Request, data: SubmitRequest):
        return enqueue(req.app.state,req.app.state.g,data)

    # Background scan/submit tickets are process-local. The submitted file queue
    # itself is durable SQLite; an expired preview never grants deletion authority.
    work={}
    lock=threading.Lock()
    def launch(background,kind,fn):
        ident=secrets.token_hex(16)
        with lock:
            expired=[k for k,v in work.items() if v['state']!='running' and time.monotonic()-v['finished']>900]
            for k in expired:del work[k]
            if sum(v['state']=='running' for v in work.values())>=2:
                raise HTTPException(409,'已有后台扫描或提交，请稍后查看结果')
            # Bound retained response memory without imposing any file-count limit.
            finished=sorted((k for k in work if work[k]['state']!='running'),key=lambda k:work[k]['finished'])
            for k in finished[:-3]:del work[k]
            work[ident]={'state':'running','kind':kind,'examined':0,'count':0,'seed_skipped':0,'active_skipped':0}
        def report(examined,count,seed,active):
            with lock:work[ident].update(examined=examined,count=count,seed_skipped=seed,active_skipped=active)
        def run():
            try:
                result=fn(report)
                with lock:work[ident].update(state='complete',result=result,finished=time.monotonic())
            except Exception as exc:
                from .gateway import log_safe_failure
                if isinstance(exc,HTTPException):detail=exc.detail
                elif isinstance(exc,ValueError):detail=str(exc)
                else:
                    log_safe_failure('migration-background',exc)
                    detail='后台操作未确认，请刷新任务页检查是否已提交；未自动重试'
                with lock:work[ident].update(state='failed',detail=detail,finished=time.monotonic())
        background.add_task(run)
        return {'id':ident,'state':'running'}

    @router.post('/plan/start',dependencies=[Depends(mutation)],status_code=202)
    def plan_start(req:Request,data:PlanRequest,background:BackgroundTasks):
        g=req.app.state.g
        return launch(background,'plan',lambda report:make_plan(g,data,report))

    @router.post('/submit/start',dependencies=[Depends(mutation)],status_code=202)
    def submit_start(req:Request,data:SubmitRequest,background:BackgroundTasks):
        state=req.app.state;g=state.g
        return launch(background,'submit',lambda report:enqueue(state,g,data,report))

    @router.get('/work/{ident}')
    def work_status(ident:str):
        with lock:
            if ident not in work:raise HTTPException(404,'后台记录已过期或服务已重启；请刷新任务页核对')
            return {k:v for k,v in work[ident].items() if k!='finished'}

    app.include_router(router)
