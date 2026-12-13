"""Optional local Unix-socket control agent for a preconfigured host egress interface."""
import argparse
import hashlib
import json
import os
import socketserver
import signal
import stat
from pathlib import Path
from .egress_limit import HANDLE, plan, inspect, apply, execute, read_policy
from .host_socket import socket_owner


def boot_id():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


class Controller:
    def __init__(self, config, state_file, runner=execute, boot=None):
        self.interface=config['interface']; self.link=config['link_mbps']; self.lan=config['lan']; self.proxy=config.get('proxy')
        self.backend=config.get('tc_backend','flower')
        self.state_file=Path(state_file); self.runner=runner; self.boot=boot or boot_id()
        self.commands(1000)
        self.config_hash=hashlib.sha256(json.dumps([self.interface,self.link,self.lan,self.proxy]+([self.backend] if self.backend!='flower' else []),sort_keys=True).encode()).hexdigest()
        self.state=json.loads(self.state_file.read_text()) if self.state_file.exists() else {}

    def commands(self, rate):
        return plan(self.interface,rate,self.link,self.lan,self.proxy,self.backend)

    def save(self, value):
        from app.settings import save
        save(self.state_file,value); self.state=value

    def signature(self):
        # Non-statistical tc output only. A foreign modification invalidates ownership.
        values=[read_policy(self.interface,kind,self.runner,self.backend) for kind in ('qdisc','class','filter')]
        return hashlib.sha256(json.dumps(values,sort_keys=True,separators=(',',':')).encode()).hexdigest()

    def status(self):
        snapshot=inspect(self.interface,self.runner,self.backend); owned=False
        if snapshot['root_owned'] and self.state.get('boot')==self.boot and self.state.get('config')==self.config_hash:
            owned=self.state.get('signature')==self.signature()
        return {'available':True,'interface':self.interface,'lan':self.lan,'proxy':self.proxy,
                'active':owned,'foreign_policy':not owned and any(x.get('root') and (x.get('handle')!='0:' or x.get('kind') not in ('noqueue','pfifo_fast')) for x in snapshot['qdiscs']),
                'tc_backend':self.backend,'proxy_scope':'host' if self.backend=='u32' and self.proxy else 'port',
                'rate_kbps':self.state.get('rate_kbps',1000),'classes':snapshot['classes'],
                'detail':'宿主机规则已安装；真实公网及局域网吞吐仍需实测' if owned else '本工具未确认有效限速规则'}

    def enable(self, rate):
        if type(rate) is not int: raise ValueError('速率必须为整数kbps')
        commands=self.commands(rate)
        status=self.status()
        if status['active']:
            if rate==status['rate_kbps']: return status
            raise ValueError('请先停用当前限速，再应用新速率')
        if status['foreign_policy']: raise ValueError('已有不属于本工具的策略，拒绝覆盖')
        installed=False
        try:
            apply(commands,self.interface,self.runner,self.backend); installed=True
            value={'enabled':True,'rate_kbps':rate,'boot':self.boot,'config':self.config_hash,'signature':self.signature()}
            self.save(value)
            result=self.status()
            if not result['active']: raise ValueError('规则安装后无法确认所有权')
            return result
        except Exception:
            if installed:
                self.runner(['tc','qdisc','del','dev',self.interface,'root','handle',HANDLE])
            raise

    def disable(self):
        current=self.status()
        if current['foreign_policy']: raise ValueError('无法确认规则所有权，拒绝删除')
        if current['active']:
            self.runner(['tc','qdisc','del','dev',self.interface,'root','handle',HANDLE])
        self.save({'enabled':False,'rate_kbps':current['rate_kbps'],'config':self.config_hash})
        return self.status()

    def dispatch(self, message):
        if not isinstance(message,dict): raise ValueError('请求格式错误')
        action=message.get('action')
        if action=='status' and set(message)=={'action'}: return self.status()
        if action=='disable' and set(message)=={'action'}: return self.disable()
        if action=='enable' and set(message)=={'action','rate_kbps'}: return self.enable(message['rate_kbps'])
        raise ValueError('不支持的宿主机操作')

    def restore(self):
        if self.state.get('enabled') and self.state.get('config')==self.config_hash:
            return self.enable(self.state['rate_kbps'])


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(60)
        try:
            raw=self.rfile.readline(4097)
            if not raw.endswith(b'\n') or len(raw)>4096: raise ValueError('请求过大或不完整')
            result={'ok':True,'result':self.server.controller.dispatch(json.loads(raw))}
        except ValueError as e:
            result={'ok':False,'detail':str(e)}
        except Exception:
            result={'ok':False,'detail':'宿主机限速操作失败，请检查网卡、内核及现有规则'}
        self.wfile.write(json.dumps(result,ensure_ascii=False).encode()+b'\n')


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);a=p.parse_args()
    if os.geteuid()!=0: raise SystemExit('宿主机代理需要管理员权限')
    cfgpath=a.config.resolve(strict=True); st=cfgpath.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode & 0o022: raise SystemExit('配置必须由root拥有且不可被其他用户写入')
    for directory in cfgpath.parents:
        ds=directory.stat()
        if ds.st_uid!=0 or ds.st_mode & 0o022: raise SystemExit('配置目录链必须由root控制')
    config=json.loads(cfgpath.read_text()); socket_path=Path(config['socket']); parent=socket_path.parent
    if not socket_path.is_absolute() or parent.name!='nas-cloud-gateway-agent' or socket_path.name!='egress.sock': raise SystemExit('请使用专用nas-cloud-gateway-agent/egress.sock路径')
    parent.mkdir(parents=True,exist_ok=True,mode=0o750)
    if parent.resolve()!=parent: raise SystemExit('socket目录不能是符号链接')
    for directory in (parent,*parent.parents):
        ds=directory.stat()
        if ds.st_uid!=0 or ds.st_mode & 0o022: raise SystemExit('socket目录链必须由root控制')
    os.chown(parent,0,int(config.get('socket_gid',0))); os.chmod(parent,0o750)
    state_file=cfgpath.with_name('egress-state.json')
    if state_file.is_symlink() or (state_file.exists() and (not state_file.is_file() or state_file.stat().st_uid!=0 or state_file.stat().st_mode & 0o022)): raise SystemExit('状态文件不安全')
    def stop(*_): raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    with socket_owner(socket_path):
        if config.get('scope')!='migration':
            raise SystemExit('整机限速已退役；只允许独立迁移容器限速')
        from .migration_egress import MigrationController
        controller=MigrationController(config,state_file)
        with socketserver.UnixStreamServer(str(socket_path),Handler) as server:
            server.controller=controller; os.chown(socket_path,0,int(config.get('socket_gid',0)));os.chmod(socket_path,0o660)
            try: server.serve_forever()
            except KeyboardInterrupt: pass
            finally: socket_path.unlink(missing_ok=True)

if __name__=='__main__': main()
