import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

import httpx
from app.job_store import JobStore
from app.direct115 import LimitedReader
from app.native115 import Native115,RapidMiss
from app.gateway import Gateway,Job,fingerprint
from app.pan_tokens import Tokens
from app import qb_index,batch_cleanup

class QueueTests(unittest.TestCase):
    def test_pause_archive_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'jobs.db';s=JobStore(path)
            a=s.add('a','a','rapid');s.cancel(a)
            b=s.add('a','a','rapid');s.claim(b);s.update(b,'missed')
            self.assertEqual([x['id'] for x in s.retry_rows('missed')],[b])
            self.assertFalse(s.retry_rows('cancelled'))
            self.assertEqual(s.clear_records('missed'),1)
            self.assertFalse(s.retry_rows('cancelled'))
            s.set_paused(True)
            self.assertTrue(JobStore(path).paused())
            self.assertEqual(s.clear_records('cancelled'),1)
            with self.assertRaises(ValueError):s.clear_records('verified')
    def test_rapid_miss_and_preid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'a.mkv';p.write_bytes(b'abc')
            class Cloud:
                direct=True
                def preflight(self,*a):pass
            g=Gateway(root,'/115',Cloud(),JobStore(root/'jobs.db'))
            try:
                digest=g.cached_preid(p,fingerprint(p))
                self.assertEqual(digest,hashlib.sha1(b'abc').hexdigest().upper())
                with patch.object(Path,'open',side_effect=AssertionError('unexpected read')):
                    self.assertEqual(g.cached_preid(p,fingerprint(p)),digest)
                j=Job(local='a.mkv',cloud='a.mkv',mode='rapid');i=g.store.add(j.local,j.cloud,j.mode)
                with patch('app.gateway.run_rapid',side_effect=RapidMiss()):
                    g.run(i,j)
                self.assertEqual(g.store.rows()[0]['state'],'missed')
                self.assertTrue(p.exists())
            finally:g.close()

class NetworkTests(unittest.TestCase):
    def test_pacing_uses_elapsed_without_idle_credit(self):
        t=[0.0];delays=[]
        def sleep(s):delays.append(s);t[0]+=s
        r=LimitedReader(io.BytesIO(b'abcdefgh'),8,2,lambda n:None,sleep=sleep,clock=lambda:t[0])
        self.assertEqual(r.read(2),b'ab');t[0]+=.25
        self.assertEqual(r.read(2),b'cd');t[0]+=50
        self.assertEqual(r.read(2),b'ef')
        self.assertEqual(r.read(2),b'gh')
        self.assertEqual(delays,[1,.75,1])
    def test_readonly_cid_cache(self):
        n=Native115('test','0')
        with patch.object(n,'entries',return_value={'a':{'fc':'0','fid':'2'}}) as e:
            self.assertEqual(n.parent(['a'],cached=True),'2')
            self.assertEqual(n.parent(['a'],cached=True),'2')
            self.assertEqual(e.call_count,1)
            n.parent(['a']);self.assertEqual(e.call_count,2)
            n.invalidate_paths();n.parent(['a'],cached=True);self.assertEqual(e.call_count,3)
    def test_refresh_uncertainty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'tokens.json'
            for exc,pending in ((httpx.ConnectTimeout('connect'),False),(httpx.ReadTimeout('read'),True)):
                path.unlink(missing_ok=True);tokens=Tokens(path)
                def fail(req):raise exc
                with self.assertRaises(ValueError):tokens.access('','r',transport=httpx.MockTransport(fail))
                self.assertEqual(tokens.state('','r')['pending'],pending)

@unittest.skipUnless(os.name=='posix','Linux host filesystem semantics required')
class IsolationTests(unittest.TestCase):
    def test_qb_index_ignores_unrelated_and_matches_inode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'a.mkv';p.write_bytes(b'a')
            cfg={'QB_URL':'http://qb','QB_USERNAME':'u','QB_PASSWORD':'p','QB_PATH_PREFIX':'/downloads','QB_MOUNT_PREFIX':tmp}
            def handler(req):
                if req.url.path.endswith('/login'):return httpx.Response(200,text='Ok.')
                if req.url.path.endswith('/info'):
                    return httpx.Response(200,json=[{'save_path':'/other','content_path':'/other/x','hash':'x'},{'save_path':'/downloads','content_path':'/downloads/a.mkv','hash':'a'}])
                self.assertEqual(req.url.params['hash'],'a')
                return httpx.Response(200,json=[{'name':'a.mkv'}])
            d=qb_index.build(cfg,transport=httpx.MockTransport(handler))
            self.assertIn(fingerprint(p)[:2],d['inodes']);self.assertEqual(d['ignored'],1)
    def test_qb_missing_and_partial_paths_protected_without_global_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();(root/'movies').mkdir();(root/'TV').mkdir()
            partial=root/'movies'/'partial.mkv.!qB';partial.write_bytes(b'p')
            complete=root/'movies'/'ok.mkv';complete.write_bytes(b'a')
            unrelated=root/'TV'/'free.mkv';unrelated.write_bytes(b'f')
            cfg={'QB_URL':'http://qb','QB_USERNAME':'u','QB_PASSWORD':'p','QB_PATH_PREFIX':'/downloads','QB_MOUNT_PREFIX':str(root)}
            names=['movies/missing.mkv','movies/partial.mkv','movies/ok.mkv']
            def handler(req):
                if req.url.path.endswith('/login'):return httpx.Response(200,text='Ok.')
                if req.url.path.endswith('/info'):return httpx.Response(200,json=[{'save_path':'/downloads','content_path':'/downloads','hash':'a'}])
                return httpx.Response(200,json=[{'name':n} for n in names])
            data=qb_index.build(cfg,transport=httpx.MockTransport(handler))
            self.assertEqual(data['missing'],1)
            self.assertTrue(qb_index.references(data,fingerprint(partial)[:2],[partial]))
            self.assertTrue(qb_index.references(data,fingerprint(complete)[:2],[complete]))
            self.assertTrue(qb_index.references(data,(0,0),[root/'movies'/'missing.mkv']))
            self.assertFalse(qb_index.references(data,fingerprint(unrelated)[:2],[unrelated]))
            # A newly appeared expected path must remain protected.
            missing=root/'movies'/'missing.mkv';missing.write_bytes(b'm')
            self.assertTrue(qb_index.references(data,fingerprint(missing)[:2],[missing]))

    def test_qb_content_scope_and_invalid_mapping_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();(root/'renamed').mkdir()
            p=root/'renamed'/'actual.mkv';p.write_bytes(b'a')
            cfg={'QB_URL':'http://qb','QB_USERNAME':'u','QB_PASSWORD':'p','QB_PATH_PREFIX':'/downloads','QB_MOUNT_PREFIX':str(root)}
            def handler(req):
                if req.url.path.endswith('/login'):return httpx.Response(200,text='Ok.')
                if req.url.path.endswith('/info'):return httpx.Response(200,json=[{'save_path':'/downloads','content_path':'/downloads/renamed','hash':'a'}])
                return httpx.Response(200,json=[{'name':'old/actual.mkv'}])
            data=qb_index.build(cfg,transport=httpx.MockTransport(handler))
            self.assertTrue(qb_index.references(data,fingerprint(p)[:2],[p]))
            with self.assertRaises((ValueError,OSError)):
                qb_index.build({**cfg,'QB_MOUNT_PREFIX':str(root/'absent')},transport=httpx.MockTransport(handler))

    def test_isolate_and_restore_hardlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();(root/'movies').mkdir();(root/'TV').mkdir()
            a=root/'movies'/'a.mkv';b=root/'TV'/'b.mkv';a.write_bytes(b'abc');os.link(a,b)
            row={'id':'a'*24,'local':'movies/a.mkv','cloud':'a.mkv','fp':list(fingerprint(a)),
                'paths':['movies/a.mkv','TV/b.mkv'],'strm':['STRM/a.strm'],'bytes':3,'state':'candidate'}
            g=SimpleNamespace(root=root,settings={})
            JobStore(root/'db')
            with patch.object(batch_cleanup,'preview',return_value=[row]),patch.object(qb_index,'get',return_value={'inodes':set()}),patch.object(batch_cleanup,'host_open_handles',return_value=[]):
                result=batch_cleanup.move_batch(g,[row['id']],root/'db',writers_paused=True,playback_confirmed=True)
            self.assertFalse(a.exists());self.assertFalse(b.exists())
            self.assertEqual(result['released_bytes'],0)
            batch_cleanup.restore(root,result['id'],writers_paused=True)
            self.assertEqual(a.read_bytes(),b'abc');self.assertTrue(a.samefile(b))
    def test_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=Path(tmp)/'a';b=Path(tmp)/'b';a.write_bytes(b'a');b.write_bytes(b'b')
            with self.assertRaises(OSError):batch_cleanup.rename_no_replace(a,b)
            self.assertEqual(a.read_bytes(),b'a');self.assertEqual(b.read_bytes(),b'b')
