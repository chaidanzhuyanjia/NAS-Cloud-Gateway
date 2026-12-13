import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from app.job_store import JobStore
from app.gateway import Gateway, Job, fingerprint

class EfficiencyTests(unittest.TestCase):
    def test_cancel_only_queued(self):
        with tempfile.TemporaryDirectory() as t:
            s=JobStore(Path(t)/'jobs.db')
            a,b=s.add_many([('a','a','verify'),('b','b','verify')])
            self.assertTrue(s.claim(a))
            self.assertEqual(s.cancel_queued(),1)
            self.assertFalse(s.claim(b))
            self.assertEqual(s.page()['counts'],{'hashing':1,'cancelled':1})

    def test_preflight_before_hash(self):
        class Cloud:
            direct=True
            def preflight(self,*args):raise ValueError('missing parent')
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'a.mkv';p.write_bytes(b'abc')
            s=JobStore(Path(t)/'jobs.db');g=Gateway(t,'/115',Cloud(),s)
            i=s.add('a.mkv','missing/a.mkv','verify')
            try:
                with patch('app.gateway.sha1_file') as sha:
                    g.run(i,Job(local='a.mkv',cloud='missing/a.mkv'))
                    sha.assert_not_called()
                self.assertEqual(s.rows()[0]['state'],'blocked')
            finally:g.pool.shutdown()

    def test_hash_reuse_and_invalidation(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'a.mkv';p.write_bytes(b'abc')
            s=JobStore(Path(t)/'jobs.db');g=Gateway(t,'/115',object(),s)
            try:
                digest=g.cached_hash(p,fingerprint(p),lambda n:None)
                with patch('app.gateway.sha1_file') as sha:
                    self.assertEqual(g.cached_hash(p,fingerprint(p),lambda n:None),digest)
                    sha.assert_not_called()
                p.write_bytes(b'changed')
                self.assertNotEqual(g.cached_hash(p,fingerprint(p),lambda n:None),digest)
            finally:g.pool.shutdown()
