"""Explicit host-interface HTB shaper. Plan by default; never invoked by the web app."""
import argparse
import ipaddress
import json
import re
import subprocess
import time

HANDLE='17:'


def plan(interface, rate_kbps, link_mbps, lan, proxy=None, backend="flower"):
    if backend not in ("flower", "u32"):
        raise ValueError("不支持的限速后端")
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,15}',interface) or interface=='lo':
        raise ValueError('请选择明确的物理或逻辑出口网卡')
    if not 1<=rate_kbps<link_mbps*1000 or not lan:
        raise ValueError('需要正数限速、实际链路速率及明确的局域网网段')
    networks=[ipaddress.ip_network(v,strict=True) for v in lan]
    if any(n.prefixlen==0 for n in networks): raise ValueError('禁止将默认路由设为局域网豁免')
    if proxy:
        ip,port=proxy; ip=ipaddress.ip_address(ip); port=int(port)
        if not 1<=port<=65535: raise ValueError('代理端口不正确')
    common=['tc']
    q=['qdisc','add','dev',interface,'root','handle',HANDLE,'htb','default','20']
    commands=[common+q]
    for ident,parent,rate,ceil in [('1',HANDLE,f'{link_mbps}mbit',f'{link_mbps}mbit'),('10','17:1',f'{link_mbps*1000-rate_kbps}kbit',f'{link_mbps}mbit'),('20','17:1',f'{rate_kbps}kbit',f'{rate_kbps}kbit')]:
        commands.append(common+['class','add','dev',interface,'parent',parent,'classid','17:'+ident,'htb','rate',rate,'ceil',ceil])
    def filt(proto,prio,match,target):
        return common+['filter','add','dev',interface,'parent',HANDLE,'protocol',proto,'prio',str(prio),'flower','skip_hw']+match+['classid',target]
    if backend == 'u32':
        def legacy(n, prio, target):
            family='ip' if n.version==4 else 'ip6'
            return common+['filter','add','dev',interface,'parent',HANDLE,'protocol','ip' if n.version==4 else 'ipv6','prio',str(prio),'u32','match',family,'dst',str(n),'flowid',target]
        # Match the entire proxy host before LAN rules, including fragmented packets.
        if proxy:
            commands.append(legacy(ipaddress.ip_network(ip),1,'17:20'))
        for i,n in enumerate(networks,100):
            commands.append(legacy(n,i,'17:10'))
        return commands
    if proxy:
        proto='ip' if ip.version==4 else 'ipv6'
        for i,transport in enumerate(('tcp','udp'),1):
            commands.append(filt(proto,i,['dst_ip',str(ip),'ip_proto',transport,'dst_port',str(port)],'17:20'))
    for i,n in enumerate(networks,100):
        commands.append(filt('ip' if n.version==4 else 'ipv6',i,['dst_ip',str(n)],'17:10'))
    return commands


def execute(args):
    return subprocess.run(args,check=True,capture_output=True,text=True,timeout=15).stdout


def read_policy(interface, kind, runner=execute, backend='flower', stats=False):
    args=['tc']+(['-j'] if backend=='flower' else [])+(['-s'] if stats else [])+[kind,'show','dev',interface]+(['parent',HANDLE] if kind=='filter' else [])
    raw=runner(args)
    if backend=='flower': return json.loads(raw)
    if backend!='u32': raise ValueError('不支持的限速后端')
    # DSM tc lacks JSON. Non-statistical output retains all rule fields for ownership.
    lines=[' '.join(x.split()) for x in raw.splitlines() if x.strip()]
    if kind=='qdisc':
        result=[]
        for line in lines:
            m=re.fullmatch(r'qdisc (\S+) (\S+)(?: (.*))?',line)
            if not m: raise ValueError('无法识别宿主机队列')
            result.append({'kind':m[1],'handle':m[2],'root':'root' in (m[3] or '').split(),'text':line})
        if not any(x['root'] for x in result): raise ValueError('未找到出口根队列')
        return result
    return lines


def inspect(interface, runner=execute, backend='flower'):
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,15}',interface) or interface=='lo': raise ValueError('网卡不合法')
    q=read_policy(interface,'qdisc',runner,backend)
    classes=read_policy(interface,'class',runner,backend,stats=True)
    return {'interface':interface,'checked_at':time.time(),'root_owned':any(x.get('root') and x.get('kind')=='htb' and x.get('handle')==HANDLE for x in q),'qdiscs':q,'classes':classes}


def apply(commands, interface, runner=execute, backend='flower'):
    q=read_policy(interface,'qdisc',runner,backend)
    # Refuse to replace any existing explicit root or multiqueue configuration.
    if any(x.get('root') and (x.get('handle')!='0:' or x.get('kind') not in ('noqueue','pfifo_fast')) for x in q):
        raise ValueError('现有出口队列不是可安全替换的默认队列，未更改')
    installed=False
    try:
        for command in commands:
            runner(command); installed=True
        return inspect(interface,runner,backend)
    except Exception:
        if installed:
            runner(['tc','qdisc','del','dev',interface,'root','handle',HANDLE])
        raise


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('action',choices=['plan','apply','status']); p.add_argument('--interface',required=True);p.add_argument('--backend',choices=['flower','u32'],default='flower');p.add_argument('--rate-kbps',type=int,default=1000);p.add_argument('--link-mbps',type=int);p.add_argument('--lan',action='append',default=[]);p.add_argument('--proxy-ip');p.add_argument('--proxy-port',type=int);a=p.parse_args()
    if a.action=='status': result=inspect(a.interface,backend=a.backend)
    else:
        if a.link_mbps is None or bool(a.proxy_ip)!=bool(a.proxy_port): p.error('需要实际链路速率；代理地址与端口必须同时填写')
        commands=plan(a.interface,a.rate_kbps,a.link_mbps,a.lan,(a.proxy_ip,a.proxy_port) if a.proxy_ip else None,a.backend)
        result=apply(commands,a.interface,backend=a.backend) if a.action=='apply' else {'commands':commands,'applied':False}
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__': main()
