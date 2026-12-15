"""Read-only migration preview and explicit submission to the existing queue."""
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool

from .job_store import MAX_BATCH as MAX_JOBS
SYSTEM_NAMES = {'@eadir', '#recycle', '@tmp', '.snapshot', '.nas115-isolation'}
MEDIA_SUFFIXES = set('.mkv .mp4 .m4v .avi .mov .wmv .flv .webm .ts .m2ts .mts .mpg .mpeg .rmvb .vob .iso .mp3 .flac .wav .aac .m4a .alac .ogg .opus .ape .dsf .dff .wma'.split())


VIDEO_SUFFIXES = set('.mkv .mp4 .m4v .avi .mov .wmv .flv .webm .ts .m2ts .mts .mpg .mpeg .rmvb .vob .iso'.split())

class PlanRequest(BaseModel):
    sources: list[str] = Field(min_length=1, max_length=MAX_JOBS)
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


def build_plan(g, data):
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
    skipped = examined = 0
    for source in data.sources:
        segments = parts(source)
        if not segments or any(excluded(x) for x in segments):
            raise ValueError('请选择明确的本地文件或媒体文件夹')
        source_path = safe_local(root, source)
        stack = [(source_path, [source_path.name])]
        while stack:
            path, relative = stack.pop()
            examined += 1
            if examined > 50000:
                raise ValueError('目录扫描范围过大，请分目录选择')
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or excluded(path.name):
                skipped += 1
                continue
            if stat.S_ISDIR(info.st_mode):
                with os.scandir(path) as entries:
                    for entry in entries:
                        if excluded(entry.name) or entry.is_symlink():
                            skipped += 1
                            continue
                        if len(stack) >= 50000:
                            raise ValueError('目录扫描范围过大，请分目录选择')
                        stack.append((Path(entry.path), relative + [entry.name]))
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
            if len(rows) >= MAX_JOBS:
                raise ValueError(f'每批最多{MAX_JOBS}个文件，请分批选择；没有提交任何任务')
            rows.append({'local': local, 'cloud': cloud, 'size': fp[2]})
            fingerprints.append((local, fp))
    if not rows and not protected_skips:
        raise ValueError('所选目录没有可处理的普通文件')
    rows.sort(key=lambda r: r['local'])
    # The revision detects changes between preview and submission, not an authorization token.
    revision = hashlib.sha256(json.dumps([id(g), g.prefix, cloud_base, data.mode, data.include_extras, data.auto_release, data.prompt_duplicate, data.auto_duplicate, rows,
                                          sorted(fingerprints),sorted(protected_skips)], ensure_ascii=False).encode()).hexdigest()
    return {'rows': rows, 'count': len(rows), 'logical_bytes': sum(r['size'] for r in rows),
            'skipped': skipped, 'seed_skipped':len(protected_skips), 'revision': revision, 'cloud_prefix': g.prefix,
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

    @router.post('/plan', dependencies=[Depends(mutation)])
    def plan(req: Request, data: PlanRequest):
        g = req.app.state.g
        result = build_plan(g, data)
        if result['count']:check_destination(g, data.destination)
        return result

    @router.post('/submit', dependencies=[Depends(mutation)], status_code=202)
    def submit(req: Request, data: SubmitRequest):
        with req.app.state.config_lock:
            g = req.app.state.g
            result = build_plan(g, data)
            if result['revision'] != data.revision:
                raise HTTPException(409, '文件或网关配置已变化，请重新预览')
            if not result['count']:return {'ids':[], 'seed_skipped':result['seed_skipped']}
            check_destination(g, data.destination)
            jobs = [Job(local=r['local'], cloud=r['cloud'], mode=data.mode,prompt_duplicate=data.prompt_duplicate) for r in result['rows']]
            if (data.auto_release or data.auto_duplicate) and not (data.release_confirmed and data.writers_paused):raise ValueError('须明确确认永久释放及暂停相关写入')
            if data.auto_duplicate:return {'ids':g.submit(jobs,auto_release=data.auto_release,auto_duplicate=True)}
            return {'ids': g.submit(jobs,auto_release=True) if data.auto_release else g.submit(jobs)}

    app.include_router(router)
