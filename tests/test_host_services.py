import os
import socket
import tempfile
import unittest
from pathlib import Path
from tools.host_socket import socket_owner
from tools.host_services import stage, unit, checked_path


class HostServiceTests(unittest.TestCase):
    def test_recover_abandoned_socket_not_live_or_regular_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'agent.sock'
            s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);s.bind(str(p));s.close()
            with socket_owner(p):
                self.assertFalse(p.exists())
                with self.assertRaises(ValueError):
                    with socket_owner(p):pass
            p.write_text('do not delete')
            with self.assertRaises(ValueError):
                with socket_owner(p):pass
            self.assertEqual(p.read_text(),'do not delete')
    def test_bundle_excludes_secrets_and_units_are_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'source';source.mkdir()
            for folder in ('app','tools'):
                (source/folder).mkdir();(source/folder/'a.py').write_text('pass');(source/folder/'secret.json').write_text('private')
            (source/'requirements.txt').write_text('x==1\n');(source/'.env').write_text('SECRET=private')
            dest=stage(source,root/'out');self.assertTrue((dest/'app'/'a.py').exists());self.assertFalse((dest/'.env').exists());self.assertFalse((dest/'app'/'secret.json').exists())
            with self.assertRaises(FileExistsError):stage(source,dest)
            u=unit('egress','/opt/gateway','/opt/venv/bin/python','/etc/gateway/egress.json')
            self.assertIn('ExecStart=/opt/venv/bin/python -m tools.host_egress_agent --config /etc/gateway/egress.json',u);self.assertIn('WantedBy=multi-user.target',u)
            self.assertNotIn('ExecStartPre=',u)
            for path in ('relative','/tmp/a b','/tmp/../foo','/tmp/%n'):
                with self.assertRaises(ValueError):checked_path(path)
    def test_reuse_config_and_no_overwrite(self):
        import json
        from unittest.mock import patch
        from tools.host_services import configure
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'data').mkdir();cfg=root/'cfg';cfg.mkdir();layout=root/'layout.json'
            layout.write_text(json.dumps({'egress':{'interface':'eth0','link_mbps':1000,'lan':['192.168.0.0/24'],'proxy':['192.168.0.4',1081],'socket':'/run/nas-cloud-gateway-agent/egress.sock','socket_gid':10001,'restore_on_start':True},'cleanup':{'socket':'/run/nas-cloud-gateway-agent/cleanup.sock','socket_gid':10001,'cleanup_enabled':True,'gateway_db':str(root/'data'/'jobs.sqlite')}}))
            (root/'data'/'service-settings.json').write_text(json.dumps({'OPENLIST_TOKEN':'saved','PAN115_REFRESH_TOKEN':'dedicated'}))
            with patch('tools.host_services.trusted_path',side_effect=lambda p,directory=False:Path(p)):
                result=configure(layout,'gateway',cfg,lambda _:json.dumps(['OPENLIST_URL=http://host.docker.internal:5244','OPENLIST_TOKEN=initial']))
                self.assertEqual(result['configured'],['egress','cleanup']);cleanup=json.loads((cfg/'cleanup.json').read_text());self.assertEqual(cleanup['services']['OPENLIST_TOKEN'],'saved');self.assertEqual(cleanup['services']['PAN115_REFRESH_TOKEN'],'dedicated');self.assertFalse(cleanup['cleanup_enabled']);self.assertFalse(json.loads((cfg/'egress.json').read_text())['restore_on_start']);self.assertEqual((cfg/'cleanup.json').stat().st_mode&0o777,0o600)
                self.assertNotIn('dedicated',str(result))
                with self.assertRaises(ValueError):configure(layout,'gateway',cfg,lambda _:self.fail('unexpected inspection'))
    def test_register_does_not_activate_or_overwrite(self):
        import json
        from unittest.mock import patch
        from tools.host_services import register, unit_name
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);prefix=root/'prefix';prefix.mkdir();cfg=root/'cfg';cfg.mkdir();units=root/'units';units.mkdir();py=prefix/'python';py.touch()
            for name in ('egress','cleanup'):
                p=cfg/(name+'.json');p.write_text('{}');p.chmod(0o600)
            calls=[]
            with patch('tools.host_services.trusted_path',side_effect=lambda p,directory=False:Path(p)):
                result=register(prefix,py,cfg,units,lambda a:calls.append(a) or '')
                self.assertFalse(result['started']);self.assertEqual(calls[-1],['systemctl','daemon-reload']);self.assertFalse(any('enable' in x for x in calls))
                foreign=units/unit_name('egress');foreign.write_text('foreign')
                with self.assertRaises(ValueError):register(prefix,py,cfg,units,lambda _: '')
                self.assertEqual(foreign.read_text(),'foreign')
