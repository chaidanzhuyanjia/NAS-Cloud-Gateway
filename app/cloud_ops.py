"""Conservative cloud directory creation using OpenList's filesystem API."""
PAGE_SIZE = 100


def directory_entries(ol, path):
    """Require a complete, internally consistent listing before declaring absence."""
    names = {}
    expected = None
    for page in range(1, 10001):
        result = ol.listing(path, page)
        if not isinstance(result, dict):
            raise ValueError('云端目录响应异常')
        total = result.get('total')
        rows = result.get('content')
        if type(total) is not int or total < 0:
            raise ValueError('云端目录总数未知')
        if rows is None and total == 0:
            rows = []
        if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
            raise ValueError('云端目录分页异常')
        if expected is None:
            expected = total
        if expected != total or len(names) + len(rows) > total:
            raise ValueError('云端目录在扫描期间变化')
        for item in rows:
            if not isinstance(item, dict):
                raise ValueError('云端目录条目异常')
            name = item.get('name')
            if not isinstance(name, str) or not name or '/' in name or name in names:
                raise ValueError('云端目录名称或分页重复')
            if type(item.get('is_dir')) is not bool:
                raise ValueError('云端文件类型未知')
            names[name] = item
        if len(names) == total:
            return names
        if len(rows) != PAGE_SIZE:
            raise ValueError('云端目录分页不完整')
    raise ValueError('云端目录过大，无法确认完整性')


def prepare_upload(ol, prefix, relative, split_path, allow_existing=False):
    """Create missing parent directories only, never overwrite a named object."""
    root = split_path(prefix)
    segments = split_path(relative)
    if not root or not segments:
        raise ValueError('云端目标路径不能为空')
    parent = '/' + '/'.join(root)
    for name in segments[:-1]:
        entries = directory_entries(ol, parent)
        child = parent + '/' + name
        if name not in entries:
            # No automatic retry on ambiguous mkdir response. Re-read on a new job.
            ol.api('mkdir', {'path': child})
            entries = directory_entries(ol, parent)
        if not entries.get(name, {}).get('is_dir'):
            raise ValueError('云端父目录未确认或存在同名文件')
        parent = child
    existing = directory_entries(ol, parent).get(segments[-1])
    if existing is not None and (not allow_existing or existing['is_dir']):
        raise ValueError('云端同名对象已存在，请核验或调整目标路径')
    path = parent + '/' + segments[-1]
    return (path, existing is not None) if allow_existing else path
