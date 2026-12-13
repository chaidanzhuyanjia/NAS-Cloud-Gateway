"""Expose safe link diagnostics without exposing signed URLs or fetching media."""
import re
from urllib.parse import urlsplit


KNOWN_REASONS = {
    '无可用下载链接', '需要配置 OpenList 公网 HTTPS 地址',
    '云端需要额外请求头，不能透明302', '下载链接主机未授权', '目录不能下载',
}


def inspect_route(ol, path, metadata):
    raw = metadata.get('raw_url')
    headers = metadata.get('header') not in (None, '', {}, [])
    result = {'candidate_host': None, 'candidate_scheme': None,
              'requires_headers': headers, 'trust_candidate': False,
              'state': 'link_blocked', 'route': None}
    if not isinstance(raw, str) or not raw or any(ord(c) < 33 or c == '\\' for c in raw):
        return {**result, 'detail': 'OpenList 未返回有效的下载地址'}
    try:
        u = urlsplit(raw)
        base = urlsplit(ol.base)
        if (u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password or u.fragment):
            raise ValueError()
        _ = u.port
        host = u.hostname.lower()
        # Never display unvalidated authority text or the URL path/query.
        if not re.fullmatch(r'[a-z0-9.-]+|[0-9a-f:]+', host):
            raise ValueError()
    except ValueError:
        return {**result, 'detail': 'OpenList 返回的下载地址格式异常'}
    result['candidate_host'] = host
    result['candidate_scheme'] = u.scheme
    try:
        _, mode = ol.link(path, metadata=metadata)
    except ValueError as exc:
        reason = str(exc)
        result['detail'] = reason if reason in KNOWN_REASONS else '无法解析可用直链'
        result['trust_candidate'] = bool(
            reason == '下载链接主机未授权' and u.scheme == 'https' and not headers
            and u.netloc != base.netloc
            and re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+', host)
        )
        return result
    return {**result, 'state': 'link_candidate', 'route': mode,
            'detail': '链接已解析；未进行公网下载或 Range 验证'}
