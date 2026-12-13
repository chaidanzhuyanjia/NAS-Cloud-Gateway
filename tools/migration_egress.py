"""Shape only an isolated, explicitly labelled migration OpenList network namespace."""
import hashlib
import ipaddress
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from .host_egress_agent import Controller
from .egress_limit import HANDLE, execute

NAME = 'nas115-migration-openlist'
NETWORK = 'nas115-migration-uplink'
ENDPOINT = 'http://migration-openlist:5244'
LABEL = 'io.nas-cloud-gateway.role'


def inspect_worker(runner=execute):
    rows=json.loads(runner(['docker','inspect','--type','container',NAME]))
    if not isinstance(rows,list) or len(rows)!=1: raise ValueError('迁移实例不存在')
    row=rows[0]; cfg=row['Config']; host=row['HostConfig']; state=row['State']
    networks=row['NetworkSettings']['Networks']
    if (row['Name']!='/'+NAME or (cfg.get('Labels') or {}).get(LABEL)!='migration-uploader'
            or host.get('NetworkMode')!=NETWORK or host.get('Privileged') or host.get('CapAdd')
            or set(networks)!={NETWORK} or state.get('Running') is not True):
        raise ValueError('拒绝限速：不是独立迁移上传实例')
    pid=state['Pid']; ident=row['Id']; address=ipaddress.ip_address(networks[NETWORK]['IPAddress'])
    if type(pid) is not int or pid<=1 or address.version!=4: raise ValueError('迁移网络状态异常')
    net=json.loads(runner(['docker','network','inspect',NETWORK]))
    if len(net)!=1 or net[0]['Driver']!='bridge' or net[0].get('Internal') or ident not in net[0]['Containers']:
        raise ValueError('迁移实例须使用独立桥接网络')
    # A different container must not share the upload worker namespace.
    ids=runner(['docker','ps','-q','--no-trunc']).split()
    if ids:
        for other in json.loads(runner(['docker','inspect','--type','container']+ids)):
            if other['Id']!=ident and str(other['HostConfig'].get('NetworkMode','')).startswith('container:'):
                peer=str(other['HostConfig']['NetworkMode']).split(':',1)[1]
                if peer==NAME or peer==row['Name'] or ident.startswith(peer):
                    raise ValueError('迁移实例网络命名空间被其他容器共享')
    return ident,pid,str(address)


# Run setns only in a disposable child; the privileged service stays in the
# original namespace even if tc fails or the operation times out.
SETNS_TC_CHILD = r"""
import ctypes
import os
import sys
fd = int(sys.argv[1])
args = sys.argv[2:]
if 'dev' not in args or args[args.index('dev')+1] != 'eth0':
    raise SystemExit('invalid migration interface')
target = os.fstat(fd)
original = os.stat('/proc/self/ns/net')
identity = lambda st: (st.st_dev, st.st_ino)
if identity(target) == identity(original):
    raise SystemExit('refusing host network namespace')
libc = ctypes.CDLL(None, use_errno=True)
libc.setns.argtypes = [ctypes.c_int, ctypes.c_int]
libc.setns.restype = ctypes.c_int
if libc.setns(fd, 0x40000000) != 0:
    raise OSError(ctypes.get_errno(), 'setns failed')
if identity(os.stat('/proc/self/ns/net')) != identity(target):
    raise SystemExit('network namespace mismatch')
os.close(fd)
os.execv('/sbin/tc', ['/sbin/tc'] + args)
"""


@contextmanager
def worker_namespace(worker):
    ident,pid,address=worker
    fd=os.open('/proc/{}/ns/net'.format(pid),os.O_RDONLY)
    try:
        st=os.fstat(fd); host=os.stat('/proc/self/ns/net')
        if (st.st_dev,st.st_ino)==(host.st_dev,host.st_ino): raise ValueError('拒绝在宿主机网络命名空间限速')
        if inspect_worker()!=worker: raise ValueError('迁移实例已变化')
        def run(args):
            if not args or args[0]!='tc' or 'dev' not in args or args[args.index('dev')+1]!='eth0':
                raise ValueError('只允许迁移实例eth0队列操作')
            return subprocess.run([sys.executable,'-I','-c',SETNS_TC_CHILD,str(fd)]+args[1:],
                pass_fds=(fd,),check=True,capture_output=True,text=True,timeout=15).stdout
        yield run,(st.st_dev,st.st_ino)
    finally: os.close(fd)


class ScopedController(Controller):
    def commands(self, rate):
        if type(rate) is not int or not 1<=rate<=1000: raise ValueError('迁移限速必须为1至1000 kbps')
        return [['tc','qdisc','add','dev','eth0','root','handle',HANDLE,'htb','default','20'],
                ['tc','class','add','dev','eth0','parent',HANDLE,'classid','17:20','htb','rate',str(rate)+'kbit','ceil',str(rate)+'kbit']]


class MigrationController:
    def __init__(self,config,state_file,inspect_fn=inspect_worker,namespace_fn=worker_namespace):
        if config.get('scope')!='migration' or config.get('restore_on_start'):
            raise ValueError('仅支持迁移实例限速；重新启动后须确认新实例规则')
        self.state_file=state_file;self.inspect_fn=inspect_fn;self.namespace_fn=namespace_fn

    def dispatch(self,message):
        if not isinstance(message,dict) or message.get('action') not in ('status','enable','disable'):
            raise ValueError('不支持的迁移限速操作')
        worker=self.inspect_fn()
        with self.namespace_fn(worker) as (runner,ns):
            c=ScopedController({'interface':'eth0','link_mbps':1000,'lan':[],'tc_backend':'u32'},self.state_file,runner)
            c.config_hash=hashlib.sha256(json.dumps([c.config_hash,worker[0],ns]).encode()).hexdigest()
            result=c.dispatch(message)
            if self.inspect_fn()!=worker: raise ValueError('迁移实例已变化，请重新确认规则')
            return {**result,'scope':'migration','endpoint':ENDPOINT,'worker_ip':worker[2],
                    'container':NAME,'detail':'仅独立迁移实例出口；真实吞吐仍需实测' if result['active'] else '迁移实例尚无已确认限速规则'}
