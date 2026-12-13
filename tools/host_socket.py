"""Recover abandoned Unix sockets only while holding our root-owned service lock."""
import contextlib
import fcntl
import os
import socket
import stat


@contextlib.contextmanager
def socket_owner(path):
    lock=path.with_suffix('.lock')
    fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode & 0o077:raise ValueError('代理锁文件不安全')
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('代理已运行') from None
        if path.exists() or path.is_symlink():
            st=path.lstat()
            if not stat.S_ISSOCK(st.st_mode) or st.st_uid!=os.geteuid():raise ValueError('socket路径被其他文件占用')
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as probe:
                probe.settimeout(2)
                try:probe.connect(str(path))
                except ConnectionRefusedError:path.unlink()
                else:raise ValueError('代理socket正在使用')
        yield
    finally:os.close(fd)
