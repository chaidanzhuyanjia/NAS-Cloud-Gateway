import hashlib
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.gateway import app, OpenList


class ReleaseFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.media=self.root/'media'; self.media.mkdir()
        self.file=self.media/'a.mkv'; self.file.write_bytes(b'abcdef')
        self.digest=hashlib.sha1(b'abcdef').hexdigest()
        self.env=patch.dict(os.environ,{'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'test7','MEDIA_ROOT':str(self.media),'DB_PATH':str(self.root/'jobs.sqlite'),'OPENLIST_URL':'http://openlist:5244','OPENLIST_TOKEN':'token','CLOUD_PREFIX':'/115','UPLOAD_ENABLED':'false','EGRESS_LIMIT_VERIFIED':'false'})
        self.env.start()
        self.auth=('admin','test7'); self.headers={'X-Gateway-Action':'1'}

    def tearDown(self):
        self.env.stop(); self.tmp.cleanup()

    def wait_job(self, ident):
        for _ in range(200):
            rows=app.state.g.store.rows()
            row=next(x for x in rows if x['id']==ident)
            if row['state'] not in ('queued','hashing','uploading','verifying'): return row
            time.sleep(.01)
        self.fail('job did not complete')

    def test_evidence_rechecks_live_metadata(self):
        remote={'is_dir':False,'size':6,'hash_info':{'sha1':self.digest}}
        with TestClient(app) as c, patch.object(OpenList,'get',return_value=remote):
            r=c.post('/api/jobs',auth=self.auth,headers=self.headers,json={'jobs':[{'local':'a.mkv','cloud':'a.mkv'}]})
            self.assertEqual(r.status_code,202); i=r.json()['ids'][0]
            self.assertEqual(self.wait_job(i)['state'],'verified')
            route='/api/jobs/'+i+'/evidence'
            self.assertEqual(c.get(route).status_code,401)
            e=c.get(route,auth=self.auth).json()
            self.assertEqual(e['state'],'metadata_matches'); self.assertFalse(e['can_delete'])
            remote['size']=7
            self.assertEqual(c.get(route,auth=self.auth).json()['state'],'changed')
            remote['size']=6; self.file.write_bytes(b'changed')
            self.assertEqual(c.get(route,auth=self.auth).json()['state'],'changed')
            self.assertTrue(self.file.exists())

    def test_reverify_uses_current_target_and_never_uploads(self):
        with TestClient(app) as c, patch.object(OpenList,'get',return_value={'is_dir':False,'size':6,'hash_info':{'sha1':self.digest}}), patch.object(OpenList,'put') as put:
            i=app.state.g.store.add('a.mkv','a.mkv','upload'); app.state.g.store.update(i,'interrupted')
            route='/api/jobs/'+i+'/reverify'; payload={'expected_prefix':'/115','expected_base':'http://openlist:5244'}
            self.assertEqual(c.post(route,auth=self.auth,json=payload).status_code,403)
            self.assertEqual(c.post(route,auth=self.auth,headers=self.headers,json={**payload,'expected_base':'http://other:5244'}).status_code,409)
            r=c.post(route,auth=self.auth,headers=self.headers,json=payload)
            self.assertEqual(r.status_code,202)
            row=self.wait_job(r.json()['ids'][0]); self.assertEqual(row['mode'],'verify'); self.assertEqual(row['state'],'verified'); put.assert_not_called()

    def test_real_download_route_counts_range(self):
        with TestClient(app,follow_redirects=False) as c:
            self.assertEqual(c.get('/api/traffic').status_code,401)
            r=c.get('/download?source=local&path=a.mkv',auth=self.auth,headers={'Range':'bytes=1-3'})
            self.assertEqual(r.status_code,206); self.assertEqual(r.content,b'bcd')
            c.head('/download?source=local&path=a.mkv',auth=self.auth)
            with patch.object(OpenList,'link',return_value=('https://example.org/a','cloud_candidate')):
                self.assertEqual(c.get('/download?source=cloud&path=a.mkv',auth=self.auth).status_code,302)
            days=c.get('/api/traffic',auth=self.auth).json()['days']; self.assertEqual(len(days),1)
            self.assertEqual((days[0]['local_bytes'],days[0]['local_responses'],days[0]['redirects']),(3,1,1))
