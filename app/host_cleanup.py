"""Host-side cleanup primitives. Only explicit allowlisted media roots; not a web delete API."""
import os
import stat
from pathlib import Path
from contextlib import ExitStack


class CleanupBlocked(ValueError):
    pass


def file_fp(st):
    if not stat.S_ISREG(st.st_mode): raise CleanupBlocked('仅支持普通文件')
    return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_nlink)


def locate_all(roots, target, limit=500000):
    """Deduplicate aliases to the same directory entry, not only inode numbers."""
    target=Path(target); before=file_fp(target.lstat()); found={}; dirs=set(); examined=0
    for root in roots:
        root=Path(root)
        if not root.is_absolute() or root.resolve(strict=True)!=root or not root.is_dir():
            raise CleanupBlocked('扫描根目录必须是已确认的绝对真实路径')
        stack=[root]
        while stack:
            directory=stack.pop(); ds=directory.stat(); identity=(ds.st_dev,ds.st_ino)
            if identity in dirs: continue
            dirs.add(identity)
            with os.scandir(directory) as entries:
                for entry in entries:
                    examined+=1
                    if examined>limit: raise CleanupBlocked('硬链接扫描未完成，请扩大独立扫描范围')
                    if entry.is_symlink() or entry.name.casefold() in ('@eadir','#recycle','@tmp','.snapshot','.nas115-isolation') or 'immich' in entry.name.casefold(): continue
                    st=entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode): stack.append(Path(entry.path))
                    elif stat.S_ISREG(st.st_mode) and (st.st_dev,st.st_ino)==before[:2]:
                        found[(identity,entry.name)]=Path(entry.path)
    if file_fp(target.lstat())!=before or len(found)!=before[-1]:
        raise CleanupBlocked('文件变化或未定位全部硬链接')
    return before, sorted(found.values(),key=str)


def open_parent(path):
    """Walk the real directory chain using dirfds; reject symlink components."""
    path=Path(path)
    if not path.is_absolute() or '..' in path.parts or not path.name: raise CleanupBlocked('无效路径')
    fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
            os.close(fd); fd=nxt
        return fd
    except BaseException:
        os.close(fd); raise


def host_open_handles(fp, proc='/proc'):
    """Require host PID namespace and sufficient privileges; uncertainty blocks cleanup."""
    matches=[]
    for pid in Path(proc).iterdir():
        if not pid.name.isdecimal(): continue
        try:
            with os.scandir(pid/'fd') as entries:
                for entry in entries:
                    try: st=entry.stat(follow_symlinks=True)
                    except FileNotFoundError: continue
                    if (st.st_dev,st.st_ino)==fp[:2]: matches.append(int(pid.name))
            # mmap may outlive the file descriptor.
            with (pid/'maps').open(errors='replace') as stream:
                for line in stream:
                    fields=line.split(None,5)
                    if len(fields)<5: raise CleanupBlocked('进程映射格式异常')
                    major,minor=(int(x,16) for x in fields[3].split(':'))
                    if (os.makedev(major,minor),int(fields[4]))==fp[:2]: matches.append(int(pid.name))
        except FileNotFoundError:
            if pid.exists(): raise CleanupBlocked('无法检查仍运行进程的打开文件')
        except (PermissionError,ValueError,OSError) as e:
            raise CleanupBlocked('无法完整检查宿主机进程句柄') from e
    return sorted(set(matches))


def execute_cleanup(roots, target, expected, selected, *, confirm, maintenance, cloud_check, playback_check, qb_check, handles_check=host_open_handles, journal=lambda path, removed:None):
    """Explicit host-only execution; callers must quiesce writers and supply live checks.

    No claim of atomic multi-unlink: a mid-operation failure returns the exact partial result.
    Filesystem free-block delta is observed, not a per-file attributable estimate.
    """
    if not confirm or not maintenance: raise CleanupBlocked('需明确清理确认，并停止相关目录写入')
    fp, paths=locate_all(roots,target)
    if tuple(expected)!=fp or set(map(str,paths))!=set(map(str,selected)):
        raise CleanupBlocked('预览已变化或选择未覆盖全部硬链接')
    if not cloud_check() or not playback_check() or not qb_check(fp):
        raise CleanupBlocked('实时云端、播放或做种证据未通过')
    if handles_check(fp): raise CleanupBlocked('文件仍被进程打开或映射')
    removed=[]; error=None
    with ExitStack() as stack:
        dirs=[]
        for path in paths:
            fd=open_parent(path); stack.callback(os.close,fd)
            if file_fp(os.stat(path.name,dir_fd=fd,follow_symlinks=False))!=fp: raise CleanupBlocked('清理路径已变化')
            dirs.append((path,fd))
        before=os.fstatvfs(dirs[0][1]); blocks=before.f_bfree*before.f_frsize
        for i,(path,fd) in enumerate(dirs):
            try:
                now=file_fp(os.stat(path.name,dir_fd=fd,follow_symlinks=False))
                if now[:4]!=fp[:4] or now[-1]!=fp[-1]-i or (i==0 and now!=fp):
                    raise CleanupBlocked('删除过程中发现文件状态变化')
                journal(str(path),removed)
                os.unlink(path.name,dir_fd=fd); removed.append(str(path))
                os.fsync(fd)
                journal(None,removed)
            except (OSError,CleanupBlocked):
                error='清理中断；保留剩余链接，不自动重试'; break
        after=os.fstatvfs(dirs[0][1]); delta=after.f_bfree*after.f_frsize-blocks
    return {'removed':removed,'remaining':[str(p) for p in paths if str(p) not in removed],
            'complete':len(removed)==len(paths) and error is None,'error':error,
            'observed_free_bytes_delta':delta,'logical_bytes':fp[2],
            'note':'文件系统空闲块变化为实际观测值，受其他写入、快照及共享块影响，不能视为本文件独占释放量。'}
