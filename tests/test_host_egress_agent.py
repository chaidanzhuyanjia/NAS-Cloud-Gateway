import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from app.host_control import install
from tools.host_egress_agent import Controller

class FakeTc:
    def __init__(self): self.q=False;self.classes=[];self.filters=[];self.foreign=False
    def __call__(self,args):
        if args[:2]==['tc','-j']:
            kind=args[3] if args[2]=='-s' else args[2]
            if kind=='qdisc': return json.dumps([{'kind':'htb' if self.q else 'noqueue','handle':'17:' if self.q else '0:','root':True}])
            return json.dumps(self.classes if kind=='class' else self.filters)
        kind,op=args[1:3]
        if kind=='qdisc':
            self.q=op=='add'
            if not self.q: self.classes=[];self.filters=[]
        elif kind=='class': self.classes.append({'handle':args[args.index('classid')+1],'rate':args[args.index('rate')+1]})
        elif kind=='filter': self.filters.append({'args':args[3:]})
        return ''

class HostEgressTests(unittest.TestCase):
    def test_enable_restart_foreign_and_disable(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg={'interface':'eth0','link_mbps':1000,'lan':['192.168.0.0/24'],'proxy':['192.168.0.4',7892]};path=Path(tmp)/'state.json';tc=FakeTc(); c=Controller(cfg,path,tc,'boot')
            self.assertFalse(c.status()['active']); self.assertTrue(c.enable(1000)['active']); self.assertEqual(c.status()['rate_kbps'],1000)
            with self.assertRaises(ValueError): c.enable(500)
            restarted=Controller(cfg,path,tc,'boot'); self.assertTrue(restarted.status()['active']); tc.filters.append({'foreign':True})
            self.assertTrue(restarted.status()['foreign_policy']);
            with self.assertRaises(ValueError): restarted.disable()
            tc.filters.pop(); self.assertFalse(restarted.disable()['active']); self.assertTrue(restarted.enable(500)['active'])
            with self.assertRaises(ValueError): restarted.dispatch({'action':'exec','command':'anything'})
    def test_gateway_auth_and_narrow_protocol(self):
        app=FastAPI()
        def auth(x_auth:str=Header(default='')):
            if x_auth!='ok': raise HTTPException(401)
        def mutation(x_gateway_action:str=Header(default='')):
            if x_gateway_action!='1': raise HTTPException(403)
        install(app,auth,mutation)
        with TestClient(app) as c, patch('app.host_control.call_agent',return_value={'available':True,'active':True,'scope':'migration','endpoint':'http://migration-openlist:5244'}) as call:
            self.assertEqual(c.get('/api/egress').status_code,401); a={'X-Auth':'ok'}
            self.assertEqual(c.post('/api/egress',headers=a,json={'action':'enable','rate_kbps':1000}).status_code,403)
            a['X-Gateway-Action']='1'; self.assertEqual(c.post('/api/egress',headers=a,json={'action':'exec'}).status_code,422)
            self.assertEqual(c.post('/api/egress',headers=a,json={'action':'enable','rate_kbps':1000}).status_code,200);self.assertEqual(call.call_args_list[-1].args,({'action':'enable','rate_kbps':1000},))

    def test_unix_socket_round_trip(self):
        import socketserver
        import threading
        from tools.host_egress_agent import Handler
        from app.host_control import call_agent
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'agent.sock'; c=Controller({'interface':'eth0','link_mbps':1000,'lan':['192.168.0.0/24']},Path(tmp)/'state.json',FakeTc(),'boot')
            with socketserver.UnixStreamServer(str(path),Handler) as server:
                server.controller=c; t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
                try:
                    self.assertFalse(call_agent({'action':'status'},str(path))['active'])
                    self.assertTrue(call_agent({'action':'enable','rate_kbps':1000},str(path))['active'])
                    with self.assertRaises(ValueError): call_agent({'action':'exec','command':'id'},str(path))
                    self.assertFalse(call_agent({'action':'disable'},str(path))['active'])
                finally: server.shutdown();t.join()
