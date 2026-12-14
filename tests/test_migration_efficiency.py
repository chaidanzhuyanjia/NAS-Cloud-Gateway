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

    def test_duplicate_prompt_overrides_auto_release_and_keep(self):
        class Cloud:
            direct=True
            base='115-native://123/0'
            def preflight(self,*args):pass
            def rapid_only(self,*args):return '115已有文件，完整性核验'
            def confirm(self,path,size,digest):return {'is_dir':False,'size':size,'hash_info':{'sha1':digest}}
            def finish(self,*args):pass
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);p=root/'a.mkv';p.write_bytes(b'abc')
            s=JobStore(root/'jobs.db');g=Gateway(root,'/115',Cloud(),s)
            try:
                ident=s.add_many([('a.mkv','a.mkv','rapid')],auto_session=g.auto_session)[0]
                g.run(ident,Job(local='a.mkv',cloud='a.mkv',mode='rapid',prompt_duplicate=True))
                page=s.page(state='duplicates')
                self.assertEqual(page['total'],1)
                self.assertTrue(page['rows'][0]['duplicate_notice'])
                self.assertEqual(s.auto_summary(g.auto_session),{'skipped':1})
                self.assertEqual(s.next_auto_release(g.auto_session,'a'*24),[])
                s.keep_duplicate(ident)
                self.assertEqual(s.page(state='duplicates')['total'],0)
                self.assertEqual(s.page(state='verified')['total'],1)
                self.assertTrue(p.exists())
                with self.assertRaises(ValueError):s.keep_duplicate(ident)
                b=s.add('a.mkv','b.mkv','rapid')
                g.run(b,Job(local='a.mkv',cloud='b.mkv',mode='rapid'))
                self.assertEqual(s.page(state='duplicates')['total'],0)
                c=s.add('a.mkv','c.mkv','rapid')
                g.ol.rapid_only=lambda *args:'115原生秒传命中（未传文件内容）'
                g.run(c,Job(local='a.mkv',cloud='c.mkv',mode='rapid',prompt_duplicate=True))
                self.assertEqual(s.page(state='duplicates')['total'],0)
                d=s.add('a.mkv','d.mkv','rapid')
                g.ol.rapid_only=lambda *args:'115已有文件，完整性核验'
                g.ol.confirm=lambda *args:{'is_dir':False,'size':3,'hash_info':{'sha1':'0'*40}}
                g.run(d,Job(local='a.mkv',cloud='d.mkv',mode='rapid',prompt_duplicate=True))
                self.assertEqual(s.page(state='duplicates')['total'],0)
                self.assertEqual(s.page(state='failed')['total'],1)
                self.assertTrue(p.exists())
            finally:g.close()

    def test_existing_duplicate_only_policy_does_not_release_new_upload(self):
        class Cloud:
            direct=True
            base='115-native://123/0'
            def preflight(self,*args):pass
            def rapid_only(self,path,*args):
                return '115已有文件，完整性核验' if path.endswith('/a.mkv') else '115原生秒传命中（未传文件内容）'
            def confirm(self,path,size,digest):
                return {'is_dir':False,'size':size,'hash_info':{'sha1':digest}}
            def finish(self,*args):pass
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);p=root/'a.mkv';p.write_bytes(b'abc')
            s=JobStore(root/'jobs.db');g=Gateway(root,'/115',Cloud(),s)
            try:
                a,b=s.add_many([('a.mkv','a.mkv','rapid'),('a.mkv','b.mkv','rapid')],auto_session=g.auto_session,duplicate_only=True)
                g.run(a,Job(local='a.mkv',cloud='a.mkv',mode='rapid'))
                g.run(b,Job(local='a.mkv',cloud='b.mkv',mode='rapid'))
                self.assertEqual(s.page(state='duplicates')['total'],0)
                self.assertEqual(s.next_auto_release(g.auto_session,'a'*24),[a])
                self.assertEqual(s.auto_summary(g.auto_session),{'sent':1,'skipped':1})
                self.assertTrue(p.exists())  # only the cleanup service can unlink
            finally:g.close()
