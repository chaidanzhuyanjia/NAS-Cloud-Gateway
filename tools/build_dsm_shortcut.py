"""Build a DSM 7 launcher SPK offline; never install or control a container."""
import argparse
import hashlib
import io
import json
import re
import struct
import tarfile
import zlib
from pathlib import Path
from urllib.parse import urlsplit

PACKAGE = 'LocalNASCloudGatewayShortcut'
LINK = 'NASCloudGatewayDocker'
APP = 'SYNO.SDS.NASCloudGatewayDocker.Application'


def png(size):
    def chunk(name, data):
        return struct.pack('>I',len(data))+name+data+struct.pack('>I',zlib.crc32(name+data)&0xffffffff)
    rows=[]
    for y in range(size):
        row=bytearray([0])
        for x in range(size):
            a,b=x/size,y/size
            color=(30,75,117,255)
            if .15<=a<=.85 and (.22<=b<=.40 or .48<=b<=.66 or .74<=b<=.82):
                color=(231,243,249,255)
                if .68<=a<=.77 and b<.70: color=(48,162,127,255)
            row.extend(color)
        rows.append(bytes(row))
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',size,size,8,6,0,0,0))+chunk(b'IDAT',zlib.compress(b''.join(rows)))+chunk(b'IEND',b'')


def archive(entries, mode):
    out=io.BytesIO()
    with tarfile.open(fileobj=out,mode=mode,format=tarfile.USTAR_FORMAT) as tar:
        for name,data,permissions in entries:
            item=tarfile.TarInfo(name); item.size=len(data); item.mode=permissions
            tar.addfile(item,io.BytesIO(data))
    return out.getvalue()


def build(url,version):
    u=urlsplit(url)
    if (u.scheme!='https' or not u.hostname or u.username or u.password or u.query or u.fragment
            or any(c.isspace() or c=='\\' for c in url)):
        raise ValueError('DSM 入口需要实际 HTTPS 地址，不带凭证、查询或片段')
    _=u.port
    if not re.fullmatch(r'\d+\.\d+\.\d+-\d+',version):
        raise ValueError('SPK 版本格式为 x.y.z-build')
    conf={'.url':{APP:{'title':'NAS Cloud Gateway','desc':'NAS 云端文件与迁移管理','icon':'images/icon_{0}.png','type':'url','url':url,'allUsers':False}}}
    base='ui/'+LINK+'/'
    payload=archive([(base+'config',json.dumps(conf,ensure_ascii=False).encode(),0o644)]+[(base+f'images/icon_{size}.png',png(size),0o644) for size in (16,24,32,48,64,72,128,256)],'w:gz')
    info={'package':PACKAGE,'version':version,'displayname':'NAS Cloud Gateway','description':'Independent Docker launcher; no service or data ownership','arch':'noarch','maintainer':'Local Administrator','os_min_ver':'7.0-40000','ctl_stop':'no','dsmuidir':LINK+':ui/'+LINK,'dsmappname':APP,'install_reboot':'no','checksum':hashlib.md5(payload).hexdigest()}
    entries=[('INFO',''.join(f'{k}="{v}"\n' for k,v in info.items()).encode(),0o644),('package.tgz',payload,0o644),('conf/privilege',b'{"defaults":{"run-as":"package"}}\n',0o644),('conf/resource',b'{"systemd-unit":{}}\n',0o644),('PACKAGE_ICON.PNG',png(64),0o644),('PACKAGE_ICON_256.PNG',png(256),0o644)]
    entries.extend(('scripts/'+s,b'#!/bin/sh\nexit 0\n',0o755) for s in ('preinst','postinst','preuninst','postuninst','preupgrade','postupgrade','start-stop-status'))
    return archive(entries,'w')


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--url',required=True); p.add_argument('--version',required=True); p.add_argument('--output',type=Path,required=True); a=p.parse_args()
    with a.output.open('xb') as f: f.write(build(a.url,a.version))
    print(a.output)

if __name__=='__main__': main()
