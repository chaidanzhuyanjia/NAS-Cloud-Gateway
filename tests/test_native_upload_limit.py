import unittest
from types import SimpleNamespace
import httpx
from app.native_upload_limit import read_policy

class NativeUploadPolicyTests(unittest.TestCase):
    def read(self, rate='120', driver='115 Open', nested=False, total=None, code=200):
        mounts=[{'mount_path':'/115','driver':driver}]
        if nested: mounts.append({'mount_path':'/115/other','driver':'Local'})
        def handler(req):
            self.assertEqual(req.headers['Authorization'],'fake')
            if req.url.path.endswith('/setting/get'):
                self.assertEqual(req.url.params['key'],'max_server_upload_speed')
                data={'key':'max_server_upload_speed','value':rate}
            elif req.url.path.endswith('/storage/list'):
                data={'content':mounts,'total':len(mounts) if total is None else total}
            else: self.fail(str(req.url))
            return httpx.Response(200,json={'code':code,'data':data})
        return read_policy(SimpleNamespace(base='http://migration-openlist:5244',token='fake'),'/115',
            lambda **kw:httpx.Client(transport=httpx.MockTransport(handler),**kw))
    def test_native_limit_and_fail_closed(self):
        self.assertTrue(self.read()['active'])
        self.assertAlmostEqual(self.read()['rate_kbps'],983.04)
        for rate in ['-1','0','121','bad','--1',None]:
            self.assertFalse(self.read(rate=rate)['active'])
        self.assertFalse(self.read(driver='115 Cloud')['active'])
        self.assertFalse(self.read(nested=True)['active'])
        self.assertFalse(self.read(total=101)['active'])
        self.assertFalse(self.read(code=403)['active'])
