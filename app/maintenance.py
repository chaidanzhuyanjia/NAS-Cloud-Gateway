"""Local interprocess lock for migration submission and cleanup."""
import os
from pathlib import Path
from contextlib import contextmanager

@contextmanager
def maintenance_lock(db, *, exclusive=False, create=False, wait=False, _name='maintenance.lock'):
    if os.name!='posix':
        if exclusive:raise ValueError('清理服务仅支持Linux')
        yield
        return
    import fcntl
    path=Path(db).with_name(_name)
    fd=os.open(path,(os.O_CREAT|os.O_RDWR if create else os.O_RDONLY)|os.O_NOFOLLOW,0o600)
    try:
        try:fcntl.flock(fd,(fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)|(0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:raise ValueError('正在进行安全清理，请等待完成') from None
        yield
    finally:os.close(fd)

def admission_lock(db, *, exclusive=False, create=False, wait=False):
    """Exclude new queue admissions only during final local filesystem changes.
    No 115 network requests or token broker calls while holding this lock.
    """
    return maintenance_lock(db,exclusive=exclusive,create=create,wait=wait,_name='admission.lock')
