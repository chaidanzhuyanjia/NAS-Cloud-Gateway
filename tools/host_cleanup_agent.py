"""Optional root-managed cleanup service with fixed media roots and a durable journal."""
import argparse
import json
import os
import socketserver
import signal
import stat
from pathlib import Path
from app.cleanup_tasks import CleanupTasks
from .host_egress_agent import Handler
from .host_socket import socket_owner


def trusted_path(path, directory=False):
    path=Path(path)
    if not path.is_absolute() or path.resolve(strict=True)!=path:
        raise ValueError('宿主机配置路径必须为真实绝对路径')
    for p in (path,*path.parents):
        s=p.stat()
        if s.st_uid!=0 or s.st_mode & 0o022: raise ValueError('宿主机配置目录必须由root控制')
    s=path.stat()
    if not (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)):
        raise ValueError('宿主机路径类型不符')
    return path


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);a=p.parse_args()
    if os.geteuid()!=0: raise SystemExit('宿主机清理代理需要管理员权限')
    cfgpath=trusted_path(a.config)
    if cfgpath.stat().st_mode & 0o077: raise SystemExit('含既有服务凭证的配置须仅root可读')
    cfg=json.loads(cfgpath.read_text())
    sock=Path(cfg['socket']);parent=sock.parent
    if sock.name!='cleanup.sock' or parent.name!='nas-cloud-gateway-agent' or not sock.is_absolute(): raise SystemExit('请使用独立清理socket路径')
    trusted_path(parent.parent,True);parent.mkdir(mode=0o750,exist_ok=True);trusted_path(parent,True)
    journal=cfgpath.with_name('cleanup-journal');journal.mkdir(mode=0o700,exist_ok=True);trusted_path(journal,True)
    if journal.stat().st_mode & 0o077: raise SystemExit('清理记录目录须仅root可访问')
    gid=int(cfg.get('socket_gid',0));os.chown(parent,0,gid);os.chmod(parent,0o750)
    def stop(*_): raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    with socket_owner(sock):
        controller=CleanupTasks(cfg,journal)
        try:
            with socketserver.UnixStreamServer(str(sock),Handler) as server:
                server.controller=controller;os.chown(sock,0,gid);os.chmod(sock,0o660)
                try: server.serve_forever()
                except KeyboardInterrupt: pass
                finally: sock.unlink(missing_ok=True)
        finally: controller.worker.shutdown(wait=True)

if __name__=='__main__': main()
