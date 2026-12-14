import os, tempfile, unittest, hashlib, time
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.gateway import app, safe_local, parts, remote_sha1, OpenList, Gateway, JobStore, Job

class FakeCloud:
    base='http://openlist:5244'
    def __init__(self,h,size): self.h=h;self.size=size
    def get(self,p): return {'size':self.size,'is_dir':False,'hash_info':{'SHA-1':self.h}}
    def listing(self,p,page): return {'total':1,'content':[{'name':'a.bin','is_dir':False}]}
    def put(self,*a): raise AssertionError('must not overwrite')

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
    def test_redirect(self):
        o=OpenList('http://openlist:5244','token','https://files.example.org',('115.example.org',))
        for u in ['https://115.example.org.evil.test/a','http://115.example.org/a','https://u:p@115.example.org/a']:
            with patch.object(o,'get',return_value={'raw_url':u}):
                with self.assertRaises(ValueError): o.link('/115/a')
        with patch.object(o,'get',return_value={'raw_url':'http://openlist:5244/d/115/a?sign=x'}):
            self.assertEqual(o.link('/115/a'),('https://files.example.org/d/115/a?sign=x','openlist_redirect_or_proxy'))
        with patch.object(o,'get',return_value={'raw_url':'https://115.example.org/a','header':{'Cookie':'x'}}):
            with self.assertRaises(ValueError): o.link('/115/a')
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
