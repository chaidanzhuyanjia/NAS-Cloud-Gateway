import hashlib
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from contextlib import closing
from unittest.mock import patch, Mock
from fastapi.testclient import TestClient
from app.gateway import app, Gateway, Job, JobStore
from app.account import Account
from app.native_upload_limit import upload_policy_ready


class ReleaseCompatibilityTests(unittest.TestCase):
    def test_original_sqlite_and_legacy_settings_upgrade_preserves_data(self):
        # Exact jobs table used by the initial deployed version, before Evidence/account/traffic.
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);media=p/'media';media.mkdir();f=media/'a.mkv';f.write_bytes(b'abc')
            db=p/'jobs.sqlite';ids=['a'*24,'b'*24]
            with closing(sqlite3.connect(db)) as c, c:
                c.execute('create table jobs(id text primary key, local text, cloud text, mode text, state text, done integer, total integer, detail text, updated real)')
                c.executemany('insert into jobs values(?,?,?,?,?,?,?,?,?)',[
                    (ids[0],'a.mkv','a.mkv','verify','verified',3,3,'legacy ok',1),
                    (ids[1],'a.mkv','other.mkv','upload','uploading',1,3,'legacy work',2)])
            settings=p/'service-settings.json'; settings.write_text(json.dumps({'OPENLIST_URL':'http://openlist:5244','OPENLIST_TOKEN':'old-token','CLOUD_PREFIX':'/115','STRM_URL_PREFIX':''}))
            before=settings.read_bytes()
            env={'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'old','MEDIA_ROOT':str(media),'DB_PATH':str(db),'OPENLIST_TOKEN':'env-token','UPLOAD_ENABLED':'false','EGRESS_LIMIT_VERIFIED':'false'}
            with patch.dict(os.environ,env),TestClient(app) as c:
                a=('admin','old');h={'X-Gateway-Action':'1'}
                rows={x['id']:x for x in c.get('/api/jobs',auth=a).json()}
                self.assertEqual(rows[ids[0]]['state'],'verified');self.assertEqual(rows[ids[0]]['detail'],'legacy ok');self.assertEqual(rows[ids[1]]['state'],'interrupted');self.assertEqual(rows[ids[1]]['done'],1)
                self.assertEqual(c.get('/api/jobs/'+ids[0]+'/evidence',auth=a).json()['state'],'missing')
                self.assertEqual(app.state.g.ol.token,'old-token');self.assertEqual(settings.read_bytes(),before)
                r=c.put('/api/account',auth=a,headers=h,json={'username':'mine','password':'7'});self.assertEqual(r.status_code,200)
            # Upgraded account takes precedence over old bootstrap environment on restart.
            with patch.dict(os.environ,{**env,'GATEWAY_PASSWORD':''}),TestClient(app) as c:
                self.assertEqual(c.get('/api/jobs',auth=('admin','old')).status_code,401)
                self.assertEqual(c.get('/api/jobs',auth=('mine','7')).status_code,200)
                self.assertEqual(app.state.g.store.page()['total'],2)
            self.assertEqual(f.read_bytes(),b'abc')

    def test_live_shaper_required_for_new_and_queued_uploads(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);media=p/'media';media.mkdir();(media/'a').write_bytes(b'abc')
            g=Gateway(media,'/115',Mock(),JobStore(p/'jobs.db'),True)
            try:
                g.egress_check=lambda:False
                j=Job(local='a',cloud='a',mode='upload')
                with self.assertRaisesRegex(ValueError,'限速'):g.submit([j])
                ident=g.store.add('a','a','upload');g.run(ident,j)
                self.assertEqual(g.store.rows()[0]['state'],'blocked');g.ol.put.assert_not_called();g.ol.listing.assert_not_called()
            finally:g.pool.shutdown()
        with patch('app.native_upload_limit.read_policy',return_value={'active':False}):
            self.assertFalse(upload_policy_ready(Mock(),'/115'))

    def test_legacy_attestation_does_not_enable_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);media=p/'media';media.mkdir()
            env={'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'test7','MEDIA_ROOT':str(media),'DB_PATH':str(p/'jobs.db'),'UPLOAD_ENABLED':'true','EGRESS_LIMIT_VERIFIED':'true','OPENLIST_UPLOAD_VERIFIED':'false'}
            with patch.dict(os.environ,env),TestClient(app) as c:
                self.assertFalse(c.get('/api/status',auth=('admin','test7')).json()['upload_enabled'])
                self.assertEqual(c.post('/api/egress',auth=('admin','test7'),headers={'X-Gateway-Action':'1'},json={'action':'enable','rate_kbps':1000}).status_code,405)

    def test_new_attestation_requires_live_native_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);media=p/'media';media.mkdir()
            env={'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'test7','MEDIA_ROOT':str(media),'DB_PATH':str(p/'jobs.db'),'UPLOAD_ENABLED':'true','OPENLIST_UPLOAD_VERIFIED':'true'}
            with patch.dict(os.environ,env),TestClient(app) as c,patch('app.native_upload_limit.read_policy',return_value={'active':True}) as check:
                a=('admin','test7')
                self.assertTrue(c.get('/api/status',auth=a).json()['upload_enabled'])
                check.return_value={'active':False}
                self.assertFalse(c.get('/api/status',auth=a).json()['upload_enabled'])
