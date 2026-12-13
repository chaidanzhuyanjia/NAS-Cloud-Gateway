import json
import unittest
from tools.egress_limit import plan, apply

class EgressTests(unittest.TestCase):
    def test_plan_ipv4_ipv6_and_proxy_precedence(self):
        p=plan('eth0',1000,1000,['192.168.0.0/24','fd00::/64'],('192.168.0.4',1081))
        self.assertEqual(p[0][-2:],['default','20']); self.assertIn('1000kbit',p[3])
        self.assertIn('1081',p[4]); self.assertEqual(p[4][-1],'17:20'); self.assertEqual(p[6][-1],'17:10');self.assertIn('ipv6',p[7])
        for cidr in ('0.0.0.0/0','::/0'):
            with self.assertRaises(ValueError): plan('eth0',1000,1000,[cidr])
    def test_existing_qdisc_preserved_and_failed_setup_rolled_back(self):
        cmds=plan('eth0',1000,1000,['192.168.0.0/24']); calls=[]
        def existing(args):
            calls.append(args); return json.dumps([{'root':True,'kind':'cake','handle':'1:'}])
        with self.assertRaises(ValueError): apply(cmds,'eth0',existing)
        self.assertEqual(len(calls),1)
        calls.clear()
        def failure(args):
            calls.append(args)
            if len(calls)==1: return json.dumps([{'root':True,'kind':'noqueue','handle':'0:'}])
            if len(calls)==3: raise RuntimeError('no HTB support')
            return ''
        with self.assertRaises(RuntimeError): apply(cmds,'eth0',failure)
        self.assertEqual(calls[-1],['tc','qdisc','del','dev','eth0','root','handle','17:'])
