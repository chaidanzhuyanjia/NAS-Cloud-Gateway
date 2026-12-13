import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from app.host_control import upload_policy_ready
from tools.migration_egress import MigrationController, ScopedController, inspect_worker, NAME, NETWORK, LABEL, ENDPOINT
from test_dsm_egress import OldTc


class MigrationEgressTests(unittest.TestCase):
    def test_dedicated_namespace_lifecycle_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'state';tc=OldTc();worker=['id',123,'172.30.0.2'];ns=[1,2]
            @contextmanager
            def namespace(current):
                self.assertEqual(tuple(worker),current)
                yield tc,tuple(ns)
            c=MigrationController({'scope':'migration'},path,lambda:tuple(worker),namespace)
            self.assertFalse(c.dispatch({'action':'status'})['active'])
            with self.assertRaises(ValueError):c.dispatch({'action':'enable','rate_kbps':1001})
            self.assertTrue(c.dispatch({'action':'enable','rate_kbps':1000})['active'])
            self.assertEqual(tc.filters,[]);self.assertEqual(len(tc.classes),1)
            self.assertEqual(c.dispatch({'action':'status'})['scope'],'migration')
            ns[1]=3
            self.assertTrue(c.dispatch({'action':'status'})['foreign_policy'])
            with self.assertRaises(ValueError):c.dispatch({'action':'disable'})
            ns[1]=2;self.assertFalse(c.dispatch({'action':'disable'})['active'])
            self.assertEqual(len(ScopedController({'interface':'eth0','link_mbps':1000,'lan':[],'tc_backend':'u32'},path,tc,'boot').commands(1000)),2)

    def test_shared_or_unlabelled_container_refused(self):
        row={'Name':'/'+NAME,'Id':'abc','Config':{'Labels':{LABEL:'migration-uploader'}},'HostConfig':{'NetworkMode':NETWORK,'Privileged':False,'CapAdd':None},'State':{'Pid':123,'Running':True},'NetworkSettings':{'Networks':{NETWORK:{'IPAddress':'172.30.0.2'}}}}
        def runner(args):
            if args[1]=='ps':return 'abc\n'
            if args[1]=='network':return json.dumps([{'Driver':'bridge','Internal':False,'Containers':{'abc':{}}}])
            return json.dumps([row])
        self.assertEqual(inspect_worker(runner),('abc',123,'172.30.0.2'))
        for key,value in [('NetworkMode','host'),('Privileged',True),('CapAdd',['NET_ADMIN'])]:
            original=row['HostConfig'][key];row['HostConfig'][key]=value
            with self.assertRaises(ValueError):inspect_worker(runner)
            row['HostConfig'][key]=original
        row['Config']['Labels']={}
        with self.assertRaises(ValueError):inspect_worker(runner)
        row['Config']['Labels']={LABEL:'migration-uploader'}
        def shared(args):
            if args[1]=='ps':return 'abc\nother\n'
            if args[-1]=='other':return json.dumps([row,{'Id':'other','HostConfig':{'NetworkMode':'container:abc'}}])
            return runner(args)
        with self.assertRaises(ValueError):inspect_worker(shared)

    def test_gateway_rejects_legacy_shared_endpoint_and_dns_mismatch(self):
        status={'available':True,'active':True,'foreign_policy':False,'rate_kbps':1000}
        with patch('app.host_control.call_agent',return_value=status):
            self.assertFalse(upload_policy_ready(ENDPOINT))
        with patch('app.host_control.call_agent',return_value={**status,'scope':'migration','endpoint':ENDPOINT,'worker_ip':'172.30.0.2'}),patch('app.host_control.socket.getaddrinfo',return_value=[(0,0,0,'',('172.30.0.3',5244))]):
            self.assertFalse(upload_policy_ready('http://host.docker.internal:5244'))
            self.assertFalse(upload_policy_ready(ENDPOINT))

    def test_setns_child_refuses_current_namespace(self):
        import os
        import subprocess
        import sys
        from tools.migration_egress import SETNS_TC_CHILD
        fd=os.open('/proc/self/ns/net',os.O_RDONLY)
        try:
            result=subprocess.run([sys.executable,'-I','-c',SETNS_TC_CHILD,str(fd),'qdisc','show','dev','eth0'],pass_fds=(fd,),capture_output=True,text=True,timeout=15)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('refusing host network namespace',result.stderr)
        finally:os.close(fd)
