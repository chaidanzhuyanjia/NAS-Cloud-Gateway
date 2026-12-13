import tempfile
import unittest
from pathlib import Path
from tools.egress_limit import plan, read_policy
from tools.host_egress_agent import Controller


class OldTc:
    def __init__(self):
        self.root='qdisc noqueue 0: root refcnt 2';self.classes=[];self.filters=[]
    def __call__(self,args):
        assert '-j' not in args and 'flower' not in args
        if 'show' in args:
            kind=args[2] if args[1]=='-s' else args[1]
            if kind=='qdisc': return self.root+'\n'
            return '\n'.join(self.classes if kind=='class' else self.filters)
        kind,op=args[1:3]
        if kind=='qdisc':
            self.root='qdisc htb 17: root refcnt 2 r2q 10 default 20' if op=='add' else 'qdisc noqueue 0: root refcnt 2'
            if op=='del': self.classes=[];self.filters=[]
        elif kind=='class': self.classes.append('class htb '+args[args.index('classid')+1]+' rate '+args[args.index('rate')+1])
        elif kind=='filter': self.filters.append(' '.join(args[3:]))
        return ''


class DSMTests(unittest.TestCase):
    def test_u32_plan_and_proxy_host_precedence(self):
        p=plan('ovs_eth2',1000,10000,['192.168.0.0/24','fe80::/64'],('192.168.0.4',1081),'u32')
        self.assertEqual(p[4][-3:],['192.168.0.4/32','flowid','17:20'])
        self.assertEqual(p[5][-3:],['192.168.0.0/24','flowid','17:10'])
        self.assertIn('ip6',p[6]);self.assertNotIn('flower',str(p));self.assertIn('1000kbit',p[3])
    def test_old_tc_lifecycle_and_foreign_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg={'interface':'ovs_eth2','link_mbps':10000,'lan':['192.168.0.0/24'],'proxy':['192.168.0.4',1081],'tc_backend':'u32'}
            tc=OldTc();p=Path(tmp)/'state';c=Controller(cfg,p,tc,'boot')
            self.assertFalse(c.status()['active']);self.assertTrue(c.enable(1000)['active'])
            c=Controller(cfg,p,tc,'boot');self.assertTrue(c.status()['active']);tc.filters.append('foreign')
            self.assertTrue(c.status()['foreign_policy'])
            with self.assertRaises(ValueError):c.disable()
            tc.filters.pop();self.assertFalse(c.disable()['active'])
            tc.root='qdisc mq 0: root';self.assertTrue(c.status()['foreign_policy'])
            with self.assertRaises(ValueError):c.enable(1000)
    def test_unknown_root_refuses_changes(self):
        with self.assertRaises(ValueError):read_policy('ovs_eth2','qdisc',lambda _: 'unexpected', 'u32')
