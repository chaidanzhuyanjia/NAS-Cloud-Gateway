"""Stage/register/start/rollback the optional host agents; never deploy by default."""
import argparse
import json
import os
import re
from pathlib import Path
from .host_cleanup_agent import trusted_path
from .host_egress_agent import Controller
from .egress_limit import execute

SERVICES={'egress':'tools.host_egress_agent','cleanup':'tools.host_cleanup_agent'}


def unit_name(name): return 'nas-cloud-gateway-'+name+'.service'


def checked_path(path):
    p=Path(path)
    if not p.is_absolute() or not re.fullmatch(r'/[A-Za-z0-9_./-]+',str(p)) or '..' in p.parts:
        raise ValueError('系统服务路径必须为无歧义的绝对路径')
    return p


def unit(name,prefix,python,config):
    prefix,python,config=map(checked_path,(prefix,python,config))
    return f'''[Unit]
Description=NAS Cloud Gateway {name} host agent
After=network-online.target local-fs.target
Wants=network-online.target

[Service]
Type=simple
User=root
Group=root
UMask=0077
WorkingDirectory={prefix}
ExecStart={python} -m {SERVICES[name]} --config {config}
Restart=on-failure
RestartSec=5s
TimeoutStopSec=120s
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
'''


def stage(source,dest):
    """Offline staging: copy only Python code and pinned requirements, never credentials/data."""
    source,dest=Path(source),Path(dest)
    dest.mkdir(mode=0o700,parents=False,exist_ok=False)
    for name in ('app','tools'):
        folder=dest/name;folder.mkdir(mode=0o700)
        for src in sorted((source/name).glob('*.py')):
            if src.is_symlink() or not src.is_file():raise ValueError('源文件不是普通文件')
            out=folder/src.name;out.write_bytes(src.read_bytes());out.chmod(0o600)
    src=source/'requirements.txt'
    if not src.is_file() or src.is_symlink():raise ValueError('缺少依赖清单')
    (dest/'requirements.txt').write_bytes(src.read_bytes());(dest/'requirements.txt').chmod(0o600)
    for name in ('compose.host-agents.yaml','compose.migration-uplink.yaml','deployment/host-layout.example.json'):
        src=source/name
        if src.is_file() and not src.is_symlink():
            out=dest/name;out.parent.mkdir(mode=0o700,exist_ok=True);out.write_bytes(src.read_bytes());out.chmod(0o600)
    return dest


def configure(layout, container, config_dir, runner=execute):
    """Reuse current container and saved settings without printing or re-entering secrets."""
    from app.settings import DEFAULTS, validate, save
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*',container):raise ValueError('请输入现有网关容器名')
    config_dir=trusted_path(config_dir,True)
    layout=trusted_path(layout)
    data=json.loads(layout.read_text())
    if set(data)!=set(SERVICES):raise ValueError('宿主机布局配置缺少服务')
    egress,cleanup=data['egress'],data['cleanup']
    if Path(egress['socket']).parent!=Path(cleanup['socket']).parent or egress['socket_gid']!=cleanup['socket_gid']:
        raise ValueError('两个代理需共享相同的socket目录和访问组')
    if egress.get('scope')!='migration':raise ValueError('整机限速已退役；只允许迁移实例')
    for n in SERVICES:
        p=config_dir/f'{n}.json'
        if p.exists() or p.is_symlink():raise ValueError('已有宿主机配置，未覆盖')
    env=json.loads(runner(['docker','inspect','--format','{{json .Config.Env}}',container]))
    env=dict(x.split('=',1) for x in env if isinstance(x,str) and '=' in x)
    saved=Path(cleanup['gateway_db']).parent/'service-settings.json'
    values={k:env.get(k,v) for k,v in DEFAULTS.items()}
    if saved.is_file() and not saved.is_symlink():values.update(json.loads(saved.read_text()))
    cleanup['services']=validate(values)
    # Installation cannot silently enable destructive behavior or alter network policy.
    cleanup['cleanup_enabled']=False;egress['restore_on_start']=False
    created=[]
    try:
        for n in SERVICES:
            p=config_dir/f'{n}.json';save(p,data[n]);created.append(p)
    except Exception:
        for p in created:p.unlink(missing_ok=True)
        raise
    return {'configured':list(SERVICES),'note':'复用已有凭证；生产清理和自动限速恢复默认未启用'}


def configs(config_dir):
    return {name:trusted_path(Path(config_dir)/f'{name}.json') for name in SERVICES}


def expected_units(prefix,python,config_dir):
    return {unit_name(n):unit(n,prefix,python,Path(config_dir)/f'{n}.json') for n in SERVICES}


def register(prefix,python,config_dir,units_dir,runner=execute):
    trusted_path(prefix,True);trusted_path(Path(python).parent,True);trusted_path(Path(python).resolve(strict=True));trusted_path(config_dir,True);trusted_path(units_dir,True)
    for p in Path(prefix).rglob('*.py'):trusted_path(p)
    cfg=configs(config_dir)
    for p in cfg.values():
        if p.stat().st_mode & 0o077:raise ValueError('宿主机服务配置须仅root可读')
    runner([str(python),'-c','import sys,fastapi,httpx; assert sys.version_info >= (3,10)'])
    wanted=expected_units(prefix,python,config_dir)
    for n,data in wanted.items():
        p=Path(units_dir)/n
        if p.is_symlink() or (p.exists() and (p.read_text()!=data or p.stat().st_uid!=0 or p.stat().st_mode & 0o022)):
            raise ValueError('同名服务存在且不属于当前安装，拒绝覆盖')
    created=[]
    try:
        for n,data in wanted.items():
            p=Path(units_dir)/n
            if not p.exists():
                with p.open('x') as f:f.write(data);f.flush();os.fsync(f.fileno())
                p.chmod(0o644);created.append(p)
        runner(['systemctl','daemon-reload'])
    except Exception:
        for p in created:p.unlink(missing_ok=True)
        raise
    return {'registered':list(wanted),'started':False}


def check_units(prefix,python,config_dir,units_dir):
    for n,body in expected_units(prefix,python,config_dir).items():
        path=trusted_path(Path(units_dir)/n)
        if path.read_text()!=body:raise ValueError('服务文件已变化，不执行操作')


def activate(prefix,python,config_dir,units_dir,runner=execute):
    check_units(prefix,python,config_dir,units_dir)
    for name in SERVICES:runner(['systemctl','enable','--now',unit_name(name)])
    return {'started':list(SERVICES),'note':'代理按现有root配置启动；限速恢复仅在已明确配置时执行'}


def rollback(prefix,python,config_dir,units_dir,runner=execute):
    check_units(prefix,python,config_dir,units_dir)
    cfg=configs(config_dir);egress=json.loads(cfg['egress'].read_text());cleanup=json.loads(cfg['cleanup'].read_text())
    journal=cfg['cleanup'].with_name('cleanup-journal')
    if journal.exists() and any(json.loads(p.read_text()).get('state') in ('preparing','executing') for p in journal.glob('*.json')):
        raise ValueError('存在运行中清理，请先完成或核查，不强行停止')
    # Stop new requests before touching qdisc, then use the same ownership checks offline.
    runner(['systemctl','disable','--now',unit_name('cleanup')]);runner(['systemctl','disable','--now',unit_name('egress')])
    if egress.get('scope')=='migration':
        from .migration_egress import MigrationController
        MigrationController(egress,cfg['egress'].with_name('egress-state.json')).dispatch({'action':'disable'})
    else:
        # Historical installations: only roll back rules with verified ownership.
        Controller(egress,cfg['egress'].with_name('egress-state.json'),runner).disable()
    return {'stopped':list(SERVICES),'retained':'保留程序、配置、清理记录及媒体；只停用本工具确认拥有的限速规则'}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['stage','configure','register','activate','rollback']);p.add_argument('--prefix',type=Path,required=True);p.add_argument('--python',type=Path);p.add_argument('--config-dir',type=Path);p.add_argument('--units-dir',type=Path,default=Path('/etc/systemd/system'));p.add_argument('--layout',type=Path);p.add_argument('--gateway-container');a=p.parse_args()
    if a.action=='stage':print(stage(Path(__file__).resolve().parents[1],a.prefix));return
    if os.geteuid()!=0:raise SystemExit('注册及启停需要宿主机管理员权限')
    if a.action=='configure':
        if not all((a.layout,a.gateway_container,a.config_dir)):p.error('需要布局、现有网关容器及root私有配置目录')
        print(json.dumps(configure(a.layout,a.gateway_container,a.config_dir),ensure_ascii=False));return
    if a.python is None or a.config_dir is None:p.error('需要已准备的Python环境及root私有配置目录')
    result={'register':register,'activate':activate,'rollback':rollback}[a.action](a.prefix,a.python,a.config_dir,a.units_dir)
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
