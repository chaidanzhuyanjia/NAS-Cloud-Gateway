import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.cleanup_tasks import CleanupTasks
from app.gateway import app, fingerprint
from app.evidence import Evidence
from app.job_store import JobStore
from app.host_cleanup import CleanupBlocked
from app import settings


class CleanupTaskTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name).resolve();self.media=self.root/'TV';self.movies=self.root/'movies';self.strm=self.root/'STRM'
        for p in (self.media,self.movies,self.strm):p.mkdir()
        self.p=self.media/'a.mkv';self.p.write_bytes(b'abcdef');self.q=self.movies/'alias.mkv';os.link(self.p,self.q)
        self.db=self.root/'jobs.db';s=JobStore(self.db);self.job=s.add('TV/a.mkv','TV/a.mkv','verify');s.claim(self.job);s.update(self.job,'verified',6,6,'ok')
        cfg=settings.DEFAULTS.copy();cfg.update(OPENLIST_URL='http://openlist:5244',OPENLIST_TOKEN='fake',CLOUD_PREFIX='/115')
        Evidence(self.db).record(self.job,'TV/a.mkv','/115/TV/a.mkv','http://openlist:5244',fingerprint(self.p),hashlib.sha1(b'abcdef').hexdigest())
        self.cfg={'media_roots':{'TV':str(self.media),'movies':str(self.movies)},'strm_root':str(self.strm),'gateway_db':str(self.db),'qb_host_root':str(self.root),'services':cfg,'cleanup_enabled':True}
        self.tasks=CleanupTasks(self.cfg,self.root/'journal',handles_check=lambda fp:[])
    def tearDown(self):self.tasks.worker.shutdown(wait=True);self.tmp.cleanup()
    def wait(self, ident):
        for _ in range(500):
            row=self.tasks.get(ident)
            if row['state'] not in ('preparing','executing'):return row
            time.sleep(.01)
        self.fail('task timeout')
    def test_confirmed_workflow_and_journal(self):
        r=self.wait(self.tasks.prepare(self.job)['id']);self.assertEqual(r['state'],'ready');self.assertEqual(set(r['paths']),{str(self.p),str(self.q)})
        with self.assertRaises(CleanupBlocked):self.tasks.execute(r['id'],confirmed=True,playback_confirmed=False,writers_paused=True)
        self.assertTrue(self.p.exists())
        with patch.object(self.tasks,'check_cloud',return_value=True),patch.object(self.tasks,'check_playback',return_value=True),patch.object(self.tasks,'check_qb',return_value=True):
            result=self.wait(self.tasks.execute(r['id'],confirmed=True,playback_confirmed=True,writers_paused=True)['id'])
        self.assertEqual(result['state'],'complete');self.assertFalse(self.p.exists());self.assertFalse(self.q.exists());self.assertEqual(len(result['removed']),2)
        with self.assertRaises(CleanupBlocked):self.tasks.execute(r['id'],confirmed=True,playback_confirmed=True,writers_paused=True)
    def test_live_check_failure_no_deletion_and_restart(self):
        r=self.wait(self.tasks.prepare(self.job)['id']);self.assertEqual(r['state'],'ready')
        with patch.object(self.tasks,'check_cloud',return_value=False):
            done=self.wait(self.tasks.execute(r['id'],confirmed=True,playback_confirmed=True,writers_paused=True)['id'])
        self.assertEqual(done['state'],'blocked');self.assertTrue(self.p.exists());self.assertTrue(self.q.exists())
        r=self.wait(self.tasks.prepare(self.job)['id']);self.tasks.write({**r,'state':'executing','pending_path':str(self.q)})
        restarted=CleanupTasks(self.cfg,self.root/'journal',handles_check=lambda fp:[])
        try:
            self.assertEqual(restarted.get(r['id'])['state'],'interrupted');self.assertTrue(self.p.exists());self.assertTrue(self.q.exists())
            row=next(x for x in restarted.recent() if x['id']==r['id']);self.assertEqual({x['state'] for x in row['observed_paths']},{'original_present'})
        finally:restarted.worker.shutdown()
    def test_unknown_link_and_disabled_execution(self):
        os.link(self.p,self.root/'outside.mkv');r=self.wait(self.tasks.prepare(self.job)['id']);self.assertEqual(r['state'],'blocked');self.assertTrue(self.p.exists())
    def test_gateway_authenticated_narrow_protocol(self):
        from unittest.mock import Mock
        with patch.dict(os.environ,{'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'pass','MEDIA_ROOT':str(self.media),'DB_PATH':str(self.root/'api.db')}),TestClient(app) as c,patch('app.cleanup_control.call',return_value={'id':'a'*24}) as call:
            self.assertEqual(c.get('/api/cleanup/tasks').status_code,401);a=('admin','pass');h={'X-Gateway-Action':'1'}
            self.assertEqual(c.post('/api/cleanup/tasks/prepare',auth=a,json={'job':self.job}).status_code,403)
            self.assertEqual(c.post('/api/cleanup/tasks/prepare',auth=a,headers=h,json={'job':'/etc/passwd'}).status_code,422)
            self.assertEqual(c.post('/api/cleanup/tasks/prepare',auth=a,headers=h,json={'job':self.job}).status_code,202);call.assert_called_once_with({'action':'prepare','job':self.job})
    def test_real_range_comparison(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        import httpx
        fp=fingerprint(self.p);row={'sha1':hashlib.sha1(b'abcdef').hexdigest(),'cloud':'TV/a.mkv'}
        ol=Mock();ol.public='';ol.hosts=('cloud.example',);ol.get.return_value={'size':6,'is_dir':False,'hash_info':{'sha1':row['sha1']}}
        ol.link.return_value=('https://cloud.example/a','cloud_candidate');g=SimpleNamespace(prefix='/115',ol=ol)
        def client(data):
            return httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(206,headers={'Content-Range':'bytes 0-5/6'},stream=httpx.ByteStream(data))))
        from tools.probe_route import ProbeError
        for data in (b'abcdef',b'abcdeg'):
            c=client(data)
            with patch('httpx.Client',return_value=c):
                if data==b'abcdef':self.assertTrue(self.tasks.check_cloud(g,row,self.p,fp))
                else:
                    with self.assertRaises(ProbeError):self.tasks.check_cloud(g,row,self.p,fp)
    def test_real_socket_prepare_execute(self):
        import socketserver
        import threading
        from tools.host_egress_agent import Handler
        from app.host_control import call_agent
        path=self.root/'cleanup.sock'
        with socketserver.UnixStreamServer(str(path),Handler) as server:
            server.controller=self.tasks;t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                def call(m):return call_agent(m,str(path))
                r=self.wait(call({'action':'prepare','job':self.job})['id']);self.assertEqual(r['state'],'ready')
                with patch.object(self.tasks,'check_cloud',return_value=True),patch.object(self.tasks,'check_playback',return_value=True),patch.object(self.tasks,'check_qb',return_value=True):
                    r=self.wait(call({'action':'execute','id':r['id'],'confirmed':True,'playback_confirmed':True,'writers_paused':True})['id'])
                self.assertEqual(r['state'],'complete');self.assertFalse(self.p.exists());self.assertEqual(call({'action':'status'})['records'][0]['state'],'complete')
            finally:server.shutdown();t.join()
