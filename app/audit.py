"""Read-only deployment and cleanup diagnostics. Never fetch STRM-supplied URLs."""
import os
import stat
import time
from pathlib import Path
from urllib.parse import urlsplit, unquote, parse_qsl


def inspect_links(root, path, limit=50000, seconds=4):
    from .gateway import fingerprint
    root = Path(root).resolve(strict=True)
    before = fingerprint(path)
    found = []
    examined = 0
    skipped = 0
    stopped = False
    deadline = time.monotonic() + seconds
    stack = [root]
    while stack and not stopped:
        directory = stack.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if examined >= limit or time.monotonic() >= deadline:
                        stopped = True
                        break
                    examined += 1
                    if 'immich' in entry.name.casefold() or entry.is_symlink():
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if stat.S_ISDIR(st.st_mode):
                            if st.st_dev == before[0]:
                                stack.append(Path(entry.path))
                        elif stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) == before[:2]:
                            found.append(Path(entry.path).relative_to(root).as_posix())
                    except OSError:
                        skipped += 1
        except OSError:
            skipped += 1
    unchanged = fingerprint(path) == before
    return {'paths': sorted(found), 'expected': before[-1], 'examined': examined,
            'scan_truncated': stopped, 'scan_errors': skipped,
            'all_links_located': unchanged and not stopped and not skipped and len(found) == before[-1],
            'unchanged': unchanged}


def inspect_strm(root, strm, cloud, prefix):
    from .gateway import safe_local, fingerprint, parts
    if not prefix:
        return {'state': 'unconfigured', 'detail': '未配置 STRM_URL_PREFIX'}
    path = safe_local(root, strm)
    before = fingerprint(path)
    if path.suffix.lower() != '.strm' or before[2] > 16384:
        raise ValueError('仅支持不超过 16 KiB 的 STRM 文件')
    with path.open('rb') as stream:
        data = stream.read(16385)
    if len(data) > 16384 or fingerprint(path) != before:
        raise ValueError('STRM 文件已变化')
    try:
        lines = data.decode('utf-8-sig').splitlines()
        urls = [s.strip() for s in lines if s.strip()]
        if len(urls) != 1:
            raise ValueError()
        raw = urls[0]
        if any(ord(c) < 32 or c == '\\' for c in raw):
            raise ValueError()
        actual, base = urlsplit(raw), urlsplit(prefix)
        if (base.scheme not in ('http', 'https') or not base.hostname or base.username or base.password
                or base.query or base.fragment or not base.path.endswith('/')):
            raise ValueError()
        if (actual.scheme, actual.netloc) != (base.scheme, base.netloc) or actual.fragment:
            raise ValueError()
        if actual.username or actual.password or not actual.path.startswith(base.path):
            raise ValueError()
        # Only a single OpenList-style sign parameter; query-based file IDs need a separate adapter.
        params = parse_qsl(actual.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
        if params and (len(params) != 1 or params[0][0] != 'sign' or not params[0][1]):
            raise ValueError()
        suffix = actual.path[len(base.path):]
        decoded = [unquote(segment, errors='strict') for segment in suffix.split('/')]
        if any('/' in segment or '%' in segment or '\\' in segment for segment in decoded):
            raise ValueError()
        if parts('/'.join(decoded)) != decoded or decoded != parts(cloud):
            raise ValueError()
    except (ValueError, UnicodeError):
        return {'state': 'unmatched', 'detail': 'STRM 与配置的云端路径不匹配或格式不受支持'}
    return {'state': 'path_matched', 'detail': '路径匹配；未验证签名有效、媒体内容或实际播放'}


def cloud_diagnostic(gateway, path):
    from .gateway import cloudpath, remote_sha1
    from .route_info import inspect_route
    cp = cloudpath(gateway.prefix, path)
    if not path.strip('/'):
        result = gateway.ol.listing(cp, 1)
        if not isinstance(result, dict) or (not isinstance(result.get('content'), list) and not (result.get('content') is None and result.get('total') == 0)):
            raise ValueError('云端目录响应格式异常')
        return {'state': 'listing_ok', 'total': result.get('total'), 'route': None,
                'detail': '目录 API 可用；未验证直链或公网带宽'}
    data = gateway.ol.get(cp)
    if data.get('is_dir'):
        return {'state': 'directory_ok', 'route': None, 'detail': '目录元数据可用'}
    if getattr(gateway.ol,'direct',False) is True:
        from urllib.parse import urlsplit
        try:
            url,mode=gateway.ol.link(cp,metadata=data)
            return {'state':'link_candidate','route':mode,'candidate_host':urlsplit(url).hostname,'candidate_scheme':'https','size':data.get('size'),'sha1_available':remote_sha1(data) is not None,'detail':'115直链已确认，未下载验证'}
        except ValueError:
            return {'state':'link_blocked','detail':'115直链未确认，请核实下载域名配置','size':data.get('size'),'sha1_available':remote_sha1(data) is not None}
    return {**inspect_route(gateway.ol, cp, data), 'size': data.get('size'),
            'sha1_available': remote_sha1(data) is not None}
