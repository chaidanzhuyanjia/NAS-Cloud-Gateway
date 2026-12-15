"""Read-only cleanup review. Never interpret a match as authorization to unlink."""
import os
import time
from pathlib import Path
from .audit import inspect_links, inspect_strm
from .migration_plan import excluded


def find_strm(root, cloud, prefix, directory='STRM', limit=50000, seconds=8, pickcode=None, endpoint=''):
    from .gateway import safe_local, parts, fingerprint
    from .native115 import moviepilot_pickcode
    if not parts(cloud):
        raise ValueError('云端文件路径不能为空')
    base = Path(root).resolve(strict=True)
    scan = safe_local(base, directory)
    result = {'matches': [], 'examined': 0, 'strm_count': 0, 'errors': 0,
              'truncated': False, 'complete': False, 'state': 'unconfigured'}
    if not (prefix or (pickcode and endpoint)) or not scan.is_dir():
        return result
    stack = [scan]
    deadline = time.monotonic() + seconds
    while stack and not result['truncated']:
        p = stack.pop()
        try:
            with os.scandir(p) as entries:
                for entry in entries:
                    if result['examined'] >= limit or time.monotonic() >= deadline:
                        result['truncated'] = True
                        break
                    result['examined'] += 1
                    if entry.is_symlink() or excluded(entry.name):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.name.lower().endswith('.strm') and entry.is_file(follow_symlinks=False):
                        result['strm_count'] += 1
                        rel = Path(entry.path).relative_to(base).as_posix()
                        try:
                            matched=bool(prefix and inspect_strm(base, rel, cloud, prefix)['state'] == 'path_matched')
                            if not matched and pickcode and endpoint:
                                file=safe_local(base,rel); fp=fingerprint(file)
                                if fp[2]>16384: raise ValueError('STRM过大')
                                with file.open('rb') as f: raw=f.read(16385)
                                if len(raw)>16384 or fingerprint(file)!=fp: raise ValueError('STRM已变化')
                                lines=[x.strip() for x in raw.decode('utf-8-sig').splitlines() if x.strip()]
                                matched=len(lines)==1 and moviepilot_pickcode(lines[0],endpoint)==pickcode
                            if matched: result['matches'].append(rel)
                        except (ValueError, OSError, UnicodeError):
                            result['errors'] += 1
        except OSError:
            result['errors'] += 1
    result['matches'].sort()
    result['complete'] = not result['truncated'] and not result['errors']
    result['state'] = 'matched' if result['matches'] else 'not_found'
    return result


def review(g, local, cloud, strm_directory='STRM'):
    from .gateway import safe_local, fingerprint, qb_guard
    p = safe_local(g.root, local)
    before = fingerprint(p)
    blocks = getattr(p.stat(),'st_blocks',None)
    allocated = blocks*512 if blocks is not None else None
    links = inspect_links(g.root, p)
    strm = associate(g, cloud, strm_directory)
    qb = qb_guard(p, g.settings)
    unchanged = fingerprint(p) == before
    return {'links': links, 'strm': strm, 'qb': qb, 'unchanged': unchanged,
            'logical_bytes': before[2], 'allocated_bytes': allocated,
            'potential_bytes': allocated if allocated is not None and unchanged and links['all_links_located'] else 0,
            'can_delete': False, 'released_bytes': None,
            'detail': '仅估算全部链接删除后的已分配块上限；快照、共享块、打开句柄及真实播放未核实，禁止自动删除。'}


def associate(g, cloud, strm_directory):
    pickcode=None; pickcode_status='未配置'
    endpoint=g.settings.get('MP_STRM_ENDPOINT','')
    if endpoint:
        from .native115 import native_matches, PICK, APIError
        from .pan_tokens import TokenUnavailable
        from .gateway import cloudpath, remote_sha1
        import httpx
        try:
            remote=g.ol.get(cloudpath(g.prefix,cloud)); row=g.ol.native.find(cloud)
            digest=remote_sha1(remote); code=row.get('pc','') if row else ''
            if digest and native_matches(row,remote.get('size'),digest) and isinstance(code,str) and PICK.fullmatch(code):
                pickcode=code; pickcode_status='原生元数据交叉核验一致'
            else: pickcode_status='原生元数据不一致'
        except (APIError,TokenUnavailable):raise
        except (ValueError,OSError,httpx.HTTPError): pickcode_status='原生查询失败'
    strm = find_strm(g.root, cloud, g.settings.get('STRM_URL_PREFIX',''), strm_directory,pickcode=pickcode,endpoint=endpoint)
    strm['pickcode_status']=pickcode_status
    return strm
