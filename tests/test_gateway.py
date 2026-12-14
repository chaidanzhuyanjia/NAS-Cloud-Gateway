import os, tempfile, unittest, hashlib, time
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.gateway import app, safe_local, parts, remote_sha1, Gateway, JobStore, Job
from app.direct115 import NativeCloud
from app.settings import DEFAULTS
from types import SimpleNamespace

class FakeCloud:
    base='115-native://123/0'
    direct=True
    def preflight(self,*args):pass
    def confirm(self,p,size,digest):return self.get(p)
    def finish(self,*args):pass
    def __init__(self,h,size): self.h=h;self.size=size
    def get(self,p): return {'size':self.size,'is_dir':False,'hash_info':{'SHA-1':self.h}}
    def listing(self,p,page): return {'total':1,'content':[{'name':'a.bin','is_dir':False}]}
    def transfer(self,*a,**kwargs): return '115已有文件，未上传'

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name); self.media=self.root/'media';self.media.mkdir();self.p=self.media/'a.bin';self.p.write_bytes(b'abcdef');self.h=hashlib.sha1(b'abcdef').hexdigest()
    def tearDown(self): self.tmp.cleanup()
    def test_paths(self):
        for p in ('../escape','foo/../a','immich/a','foo\\bar','foo//bar'):
            with self.assertRaises(ValueError): safe_local(self.media,p)
        (self.media/'sym').symlink_to(self.root)
        with self.assertRaises(ValueError): safe_local(self.media,'sym/x')
        self.assertEqual(safe_local(self.media,'a.bin'),self.p)
    def test_hash(self):
        self.assertEqual(remote_sha1({'hashinfo':'{"sha1":"'+self.h+'"}'}),self.h)
        self.assertIsNone(remote_sha1({'content_hash':self.h}))
    def test_direct_download_link_validation(self):
        o=NativeCloud({**DEFAULTS,'CLOUD_HOSTS':'115.example.org'})
        o._uid='123';o.native=SimpleNamespace(cid='0')
        d={'is_dir':False,'id':'10','size':6,'pickcode':'abcdefghijklmnopq','hash_info':{'sha1':self.h}}
        def response(url,sha=None):
            return {'data':{'10':{'pick_code':d['pickcode'],'file_size':6,'sha1':sha or self.h,'url':{'url':url}}}}
        for url in ['https://115.example.org.evil.test/a','http://115.example.org/a','https://u:p@115.example.org/a']:
            o.native.request=lambda *a,**kw:response(url)
            with self.assertRaises(ValueError):o.link('/115/a',metadata=d)
        o.native.request=lambda *a,**kw:response('https://115.example.org/a','0'*40)
        with self.assertRaises(ValueError):o.link('/115/a',metadata=d)
        o.native.request=lambda *a,**kw:response('https://115.example.org/a')
        self.assertEqual(o.link('/115/a',metadata=d),('https://115.example.org/a','cloud_candidate'))
    def test_jobs(self):
        db=JobStore(self.root/'jobs.sqlite'); g=Gateway(self.media,'/115',FakeCloud(self.h,6),db,True)
        try:
            g.run(db.add('a.bin','a.bin','verify'),Job(local='a.bin',cloud='a.bin'))
            self.assertEqual(db.rows()[0]['state'],'verified')
            self.assertEqual(g.evidence.lookup(db.rows()[0]['id'])['sha1'],self.h)
            g.run(db.add('a.bin','a.bin','upload'),Job(local='a.bin',cloud='a.bin',mode='upload'))
            self.assertEqual(db.rows()[0]['state'],'verified'); self.assertIn('未上传',db.rows()[0]['detail']); self.assertTrue(self.p.exists())
            g.ol.h='0'*40;g.run(db.add('a.bin','a.bin','verify'),Job(local='a.bin',cloud='a.bin'))
            self.assertEqual(db.rows()[0]['state'],'blocked')
        finally:g.pool.shutdown()
    def test_api(self):
        with patch.dict(os.environ,{'GATEWAY_PASSWORD':'test7','GATEWAY_USERNAME':'admin','MEDIA_ROOT':str(self.media),'DB_PATH':str(self.root/'api.sqlite'),'UPLOAD_ENABLED':'false','QB_URL':''}):
            with TestClient(app) as c:
                auth=('admin','test7'); self.assertEqual(c.get('/api/list?source=local').status_code,401)
                self.assertIn('loginForm',c.get('/').text)
                self.assertEqual(c.post('/api/login',headers={'X-Gateway-Action':'1'},json={'username':'admin','password':'test7'}).status_code,200)
                self.assertIn('id="migration"',c.get('/').text)
                self.assertEqual(c.get('/api/list?source=local',auth=auth).json()['content'][0]['name'],'a.bin')
                self.assertEqual(c.get('/download?source=local&path=a.bin',auth=auth).status_code,404)
                self.assertEqual(c.get('/api/list?source=local&path=..',auth=auth).status_code,400)
                b={'jobs':[{'local':'a.bin','cloud':'a.bin','mode':'upload'}]}
                self.assertEqual(c.post('/api/jobs',auth=auth,json=b).status_code,403)
                self.assertEqual(c.post('/api/jobs',auth=auth,json=b,headers={'X-Gateway-Action':'1'}).status_code,400)
                os.link(self.p,self.media/'hardlink')
                d=c.get('/api/cleanup-preview?path=a.bin',auth=auth).json();self.assertEqual(d['hardlinks'],2);self.assertFalse(d['can_delete'])
    def test_restart(self):
        path=self.root/'jobs.sqlite'; d=JobStore(path);d.add('a','b','verify');self.assertEqual(JobStore(path).rows()[0]['state'],'interrupted')

if __name__=='__main__':unittest.main()
