"""Run from an external client, not the NAS; report bounded Range and redirect evidence."""
import argparse
import getpass
import json
import re
from urllib.parse import urlsplit, urljoin, urlencode
import httpx


class ProbeError(ValueError):
    pass


def origin(url):
    u = urlsplit(url)
    if (u.scheme != 'https' or not u.hostname or u.username or u.password
            or u.fragment or any(ord(c) < 33 or c == '\\' for c in url)):
        raise ProbeError('只允许无凭证、无片段的 HTTPS 地址')
    return u.hostname.lower(), u.port or 443


def probe(client, url, auth, intermediate, cloud_hosts, start, end, expected_bytes=None):
    initial = origin(url)
    hops = []
    visited = set()
    for _ in range(7):
        host, port = origin(url)
        cloud = port == 443 and any(host == h or host.endswith('.' + h) for h in cloud_hosts)
        if (host, port) not in {initial, *intermediate} and not cloud:
            raise ProbeError('跳转目标未授权')
        if url in visited:
            raise ProbeError('重定向循环')
        first = not hops
        visited.add(url)
        client.cookies.clear()
        with client.stream('GET', url, auth=auth if first else None,
                           headers={'Range': f'bytes={start}-{end}', 'Accept-Encoding': 'identity'},
                           follow_redirects=False) as response:
            hops.append({'host': host, 'port': port, 'status': response.status_code})
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get('location')
                if not location:
                    raise ProbeError('跳转缺少 Location')
                url = urljoin(url, location)
                continue
            if response.status_code != 206:
                raise ProbeError(f'目标未返回 HTTP 206（HTTP {response.status_code}）')
            match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('content-range', ''))
            if not match or tuple(map(int, match.groups()[:2])) != (start, end):
                raise ProbeError('Content-Range 与请求不一致')
            total = int(match.group(3))
            if total <= end:
                raise ProbeError('文件长度异常')
            ctype = response.headers.get('content-type', '').split(';')[0].strip().lower()
            if ctype in ('text/html', 'application/json', 'application/problem+json'):
                raise ProbeError('响应为网页或错误数据')
            if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                raise ProbeError('响应压缩，无法精确核验字节范围')
            size = 0
            for chunk in response.iter_raw(chunk_size=4096):
                if expected_bytes is not None and chunk!=expected_bytes[size:size+len(chunk)]:
                    raise ProbeError('远端区间字节与本地文件不一致')
                size += len(chunk)
                if size > end - start + 1:
                    raise ProbeError('响应超过请求范围')
            if size != end - start + 1:
                raise ProbeError('实际返回字节数不符')
            return {'hops': hops, 'bytes': size, 'total': total,
                    'cloud_endpoint': cloud and (host, port) not in {initial, *intermediate}}
    raise ProbeError('跳转次数超过上限')


def run(client, url, auth, intermediate=(), cloud_hosts=()):
    results = [probe(client, url, auth, intermediate, cloud_hosts, s, s+4095) for s in (0, 4096)]
    if results[0]['total'] != results[1]['total']:
        raise ProbeError('两次 Range 的文件总长度不同')
    return {'range_verified': True, 'cloud_endpoint_candidate': all(r['cloud_endpoint'] for r in results),
            'samples': results, 'note': '仅验证两次分段下载及最终端点；仍需 NAS 上行流量对照，不能证明完全卸载或完整播放。'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--gateway', required=True, help='网关 HTTPS 根地址')
    p.add_argument('--path', required=True, help='云端相对路径，选择至少 8192 字节的测试文件')
    p.add_argument('--username', default='admin')
    p.add_argument('--intermediate', action='append', default=[], help='允许的 OpenList 等中间 HTTPS 根地址，可重复')
    p.add_argument('--cloud-host', action='append', default=[], help='已核实的云端 DNS 后缀，可重复')
    args = p.parse_args()
    try:
        u = urlsplit(args.gateway)
        origin(args.gateway)
        if u.query or u.path not in ('', '/'):
            raise ProbeError('网关需填写 HTTPS 根地址')
        hosts = tuple(h.lower() for h in args.cloud_host)
        if any(not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+', h) for h in hosts):
            raise ProbeError('云端后缀格式错误')
        intermediate = tuple(origin(u) for u in args.intermediate)
        password = getpass.getpass('Gateway password: ')
        url = args.gateway.rstrip('/') + '/download?' + urlencode({'source': 'cloud', 'path': args.path})
        with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
            print(json.dumps(run(client, url, (args.username, password), intermediate, hosts), ensure_ascii=False, indent=2))
        return 0
    except ProbeError as exc:
        print(json.dumps({'range_verified': False, 'error': str(exc)}, ensure_ascii=False))
    except (httpx.HTTPError, ValueError, OSError):
        print(json.dumps({'range_verified': False, 'error': '网络、TLS 或响应格式错误'}, ensure_ascii=False))
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
