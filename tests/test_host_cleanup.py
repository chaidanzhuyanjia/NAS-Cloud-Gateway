import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from app.host_cleanup import locate_all, execute_cleanup, CleanupBlocked

class HostCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name).resolve(); self.a=self.root/'TV';self.b=self.root/'movies';self.a.mkdir();self.b.mkdir();self.p=self.a/'a.mkv';self.p.write_bytes(b'x'*8192); self.q=self.b/'b.mkv';os.link(self.p,self.q)
    def tearDown(self): self.tmp.cleanup()
    def run_cleanup(self, fp, paths, **kw):
        args=dict(confirm=True,maintenance=True,cloud_check=lambda:True,playback_check=lambda:True,qb_check=lambda fp:True,handles_check=lambda fp:[]); args.update(kw)
        return execute_cleanup([self.a,self.b],self.p,fp,paths,**args)
    def test_all_links_and_actual_delete(self):
        fp,paths=locate_all([self.a,self.b,self.a],self.p);self.assertEqual(set(paths),{self.p,self.q});self.assertEqual(fp[-1],2)
        result=self.run_cleanup(fp,paths);self.assertTrue(result['complete']);self.assertEqual(len(result['removed']),2);self.assertFalse(self.p.exists());self.assertFalse(self.q.exists());self.assertIsInstance(result['observed_free_bytes_delta'],int)
    def test_fail_closed_and_no_mutation(self):
        fp,paths=locate_all([self.a,self.b],self.p)
        for kw in ({'confirm':False},{'maintenance':False},{'cloud_check':lambda:False},{'playback_check':lambda:False},{'qb_check':lambda fp:False},{'handles_check':lambda fp:[123]}):
            with self.assertRaises(CleanupBlocked): self.run_cleanup(fp,paths,**kw)
        with self.assertRaises(CleanupBlocked): self.run_cleanup(fp,[self.p])
        os.link(self.p,self.root/'outside')
        with self.assertRaises(CleanupBlocked): self.run_cleanup(fp,paths)
        self.assertTrue(self.p.exists());self.assertTrue(self.q.exists())
    def test_partial_failure_not_reported_complete(self):
        fp,paths=locate_all([self.a,self.b],self.p); real=os.unlink; calls=[]
        def unlink(name,**kwargs):
            calls.append(name)
            if len(calls)>1: raise OSError('test')
            return real(name,**kwargs)
        with patch('app.host_cleanup.os.unlink',side_effect=unlink): result=self.run_cleanup(fp,paths)
        self.assertFalse(result['complete']);self.assertEqual(len(result['removed']),1);self.assertEqual(len(result['remaining']),1)
