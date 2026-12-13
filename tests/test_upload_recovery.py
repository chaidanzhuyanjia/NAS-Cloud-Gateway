import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
import httpx
from app.gateway import Gateway, Job, JobStore

class UploadRecoveryTests(unittest.TestCase):
    def test_existing_or_uncertain_upload_is_verified_without_replay(self):
        for existing, fail, matching, expected in [(True,False,True,'verified'),(True,False,False,'blocked'),(False,True,True,'verified'),(False,True,False,'blocked'),(False,False,True,'verified')]:
            with self.subTest(existing=existing,fail=fail,matching=matching), tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp); (p/'media').mkdir(); (p/'media'/'a.mkv').write_bytes(b'abc')
                ol=Mock(); ol.base='http://openlist:5244'
                ol.listing.return_value={'total':int(existing),'content':[{'name':'a.mkv','is_dir':False}] if existing else []}
                ol.get.return_value={'size':3,'is_dir':False,'hash_info':{'sha1':hashlib.sha1(b'abc' if matching else b'xyz').hexdigest()}}
                if fail: ol.put.side_effect=httpx.ReadTimeout('private upstream details')
                g=Gateway(p/'media','/115',ol,JobStore(p/'jobs.db'),True)
                try:
                    i=g.store.add('a.mkv','a.mkv','upload'); g.run(i,Job(local='a.mkv',cloud='a.mkv',mode='upload'))
                    r=g.store.rows()[0]; self.assertEqual(r['state'],expected); self.assertEqual(ol.put.call_count,0 if existing else 1)
                    self.assertNotIn('private upstream',r['detail']); self.assertTrue((p/'media'/'a.mkv').exists())
                finally: g.pool.shutdown()
