import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from app.job_store import JobStore
from app.web_cleanup_agent import Service
from app.batch_cleanup import move_batch
from app.isolation_release import release
from app.host_cleanup import CleanupBlocked
from app.gateway import fingerprint

class AutoReleaseIntentTests(unittest.TestCase):
    def test_opt_in_verified_only_and_no_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'db';s=JobStore(path);session='a'*24;op='b'*24
            old=s.add('old','old','rapid');s.claim(old);s.update(old,'verified')
            a,b,c,d=s.add_many([('a','a','rapid'),('b','b','upload'),('c','c','verify'),('d','d','rapid')],auto_session=session)
            for ident,state in ((a,'verified'),(b,'missed'),(c,'verified')):
                s.claim(ident);s.update(ident,state)
            self.assertEqual(s.next_auto_release(session,op),[])
            s.cancel(d);s.set_paused(True)
            self.assertEqual(s.next_auto_release(session,op),[])
            s.set_paused(False)
            self.assertEqual(s.next_auto_release(session,op),[a])
            self.assertEqual(s.next_auto_release(session,'c'*24),[])
            self.assertEqual(s.auto_summary(session),{'sent':1,'skipped':2})
            JobStore(path)
            self.assertEqual(s.auto_summary(session),{'interrupted':1,'skipped':2})
            self.assertEqual(s.next_auto_release(session,'d'*24),[])
    def test_incremental_release_keeps_future_intents_and_source_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=JobStore(Path(tmp)/'db');session='a'*24
            a,b,c=s.add_many([('same','a','rapid'),('same','b','rapid'),('other','c','rapid')],auto_session=session)
            s.claim(a);s.update(a,'verified')
            self.assertEqual(s.next_auto_release(session,'b'*24,incremental=True),[])
            self.assertEqual(s.auto_summary(session),{'pending':3})
            s.claim(c);s.update(c,'verifying')
            self.assertEqual(s.next_auto_release(session,'c'*24,incremental=True),[])
            s.verified_transfer(c,3,'ok')
            self.assertEqual(s.next_auto_release(session,'d'*24,incremental=True),[c])
            self.assertEqual(s.auto_summary(session),{'pending':2,'sent':1})
            s.claim(b);s.update(b,'missed')
            self.assertEqual(s.next_auto_release(session,'e'*24),[])
            self.assertEqual(s.auto_summary(session),{'blocked':1,'sent':1,'skipped':1})

    def test_agent_only_allows_queued_jobs_for_auto_and_rechecks_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();control=root/'control';control.mkdir()
            s=JobStore(root/'db');session='a'*24;op='b'*24
            a=s.add_many([('a','a','rapid')],auto_session=session)[0]
            s.claim(a);s.update(a,'verified')
            self.assertEqual(s.next_auto_release(session,op,incremental=True),[a])
            svc=Service(root,root/'db',control)
            try:
                other=s.add('a','b','rapid')
                svc.require_idle(allow_queued=True)
                with self.assertRaises(CleanupBlocked):svc.require_idle()
                with self.assertRaises(CleanupBlocked):svc.check_one_auto_intent(op,a)
                s.cancel(other)
                svc.check_one_auto_intent(op,a)
            finally:svc.pool.shutdown()

    def test_duplicate_only_authorization_is_not_general_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=JobStore(Path(tmp)/'db');session='a'*24;op='b'*24
            a,b,c,d=s.add_many([('a','a','rapid'),('b','b','upload'),('c','c','rapid'),('d','d','rapid')],auto_session=session,duplicate_only=True)
            self.assertEqual(s.auto_summary(session),{'pending':4})
            for ident in (a,b,c,d):
                s.claim(ident);s.update(ident,'verifying')
            s.verified_transfer(a,3,'已有文件',existing_duplicate=True)
            s.verified_transfer(b,3,'新上传',existing_duplicate=False)
            s.update(c,'verified')  # no explicit duplicate evidence
            s.update(d,'blocked')
            self.assertEqual(s.next_auto_release(session,op),[a])
            self.assertEqual(s.auto_summary(session),{'sent':1,'skipped':3})
    def test_duplicate_only_cancel_and_restart_do_not_promote(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'db';s=JobStore(path);session='a'*24
            a=s.add_many([('a','a','rapid')],auto_session=session,duplicate_only=True)[0]
            s.claim(a);s.update(a,'verifying')
            self.assertEqual(s.cancel_auto_release(session),1)
            s.verified_transfer(a,3,'已有文件',existing_duplicate=True)
            self.assertEqual(s.next_auto_release(session,'b'*24),[])
            self.assertEqual(s.auto_summary(session),{'cancelled':1})
            b=s.add_many([('b','b','rapid')],auto_session=session,duplicate_only=True)[0]
            JobStore(path)
            self.assertEqual(s.auto_summary(session),{'cancelled':1,'interrupted':1})

    def test_cancel_and_failed_release_preserve_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=JobStore(Path(tmp)/'db');session='a'*24;op='b'*24
            a=s.add_many([('a','a','upload')],auto_session=session)[0]
            s.claim(a);s.update(a,'verified')
            self.assertEqual(s.next_auto_release(session,op),[a])
            s.finish_auto_release(op,[{'id':a,'state':'blocked','detail':'正在做种'}],'')
            self.assertEqual(s.page(state='verified')['total'],1)
            self.assertIn('正在做种',s.page(state='verified')['rows'][0]['detail'])
            b=s.add_many([('b','b','rapid')],auto_session=session)[0]
            s.claim(b);s.update(b,'verified')
            self.assertEqual(s.cancel_auto_release(session),1)
            self.assertEqual(s.next_auto_release(session,'c'*24),[])
    def test_socket_requires_dispatch_and_revokes_on_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();control=root/'control';control.mkdir()
            s=JobStore(root/'db');session='a'*24;op='b'*24
            ident=s.add_many([('a','a','rapid')],auto_session=session)[0]
            s.claim(ident);s.update(ident,'verified')
            svc=Service(root,root/'db',control)
            m={'action':'auto_release','id':op,'ids':[ident]}
            try:
                with self.assertRaises(ValueError):svc.check_auto_intents(m)
                self.assertEqual(s.next_auto_release(session,op),[ident])
                svc.check_auto_intents(m);svc.check_one_auto_intent(op,ident)
                with self.assertRaises(ValueError):svc.check_auto_intents({**m,'ids':['f'*24]})
                JobStore(root/'db')
                with self.assertRaises(CleanupBlocked):svc.check_one_auto_intent(op,ident)
            finally:svc.pool.shutdown()
    def test_only_verify_and_unconfirmed_plan_blocked(self):
        from app.migration_plan import PlanRequest, build_plan, SubmitRequest
        with self.assertRaises(ValueError):build_plan(None,PlanRequest(sources=['a'],mode='verify',auto_release=True))
        req=SubmitRequest(sources=['a'],mode='upload',auto_release=True,revision='a'*64)
        self.assertFalse(req.release_confirmed);self.assertFalse(req.writers_paused)

@unittest.skipUnless(os.name=='posix','Linux file operations required')
class AutoReleaseFileTests(unittest.TestCase):
    def fixture(self,root,linked=False):
        (root/'movies').mkdir();(root/'TV').mkdir()
        JobStore(root/'db')
        p=root/'movies'/'a.mkv';p.write_bytes(b'abc')
        paths=['movies/a.mkv']
        if linked:
            os.link(p,root/'TV'/'b.mkv');paths.append('TV/b.mkv')
        fp=fingerprint(p);sha=hashlib.sha1(b'abc').hexdigest()
        row={'id':'a'*24,'local':'movies/a.mkv','cloud':'a.mkv','fp':list(fp),'paths':paths,'strm':['STRM/a.strm'],'bytes':3,'state':'candidate','sha1':sha,'cloud_base':'115-native://123/0','cloud_path':'/115/a.mkv'}
        g=SimpleNamespace(root=root,prefix='/115',ol=SimpleNamespace(base='115-native://123/0',get=lambda _: {'is_dir':False,'size':3,'hash_info':{'sha1':sha}}),settings={'STRM_SCAN_DIR':'STRM'})
        return g,row,p
    def test_automatic_rejects_incomplete_hardlink_list_before_move(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();g,row,p=self.fixture(root,True)
            row['paths']=['movies/a.mkv']
            with patch('app.batch_cleanup.preview',return_value=[row]):
                with self.assertRaisesRegex(CleanupBlocked,'硬链接'):
                    move_batch(g,[row['id']],root/'db',writers_paused=True,playback_confirmed=False,automated=True,authorization_check=lambda:None)
            self.assertTrue(p.exists());self.assertTrue((root/'TV'/'b.mkv').exists())
    def test_cross_directory_aliases_protect_qb_and_release_nonseeding(self):
        import json
        from app.batch_cleanup import check,SeedProtected
        from app.evidence import Evidence
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();g,row,p=self.fixture(root)
            (root/'downloads').mkdir()
            alias=root/'downloads'/'a.mkv';os.link(p,alias)
            fp=fingerprint(p)
            db=root/'db';s=JobStore(db);ident=s.add('movies/a.mkv','a.mkv','rapid');s.claim(ident);s.update(ident,'verified',3,3)
            Evidence(db).record(ident,'movies/a.mkv','/115/a.mkv',g.ol.base,fp,row['sha1'])
            row.update(id=ident,local_fp=json.dumps(fp));g.db=db
            clean={'inodes':set()}
            with patch('app.cleanup_review.associate',return_value={'complete':True,'matches':['a.strm']}):
                found=check(g,row,['movies','TV'],clean)
                self.assertEqual(set(found['paths']),{'movies/a.mkv','downloads/a.mkv'})
                with self.assertRaises(SeedProtected):
                    check(g,row,['movies','TV'],{'inodes':{fp[:2]}})
                with self.assertRaises(SeedProtected):
                    check(g,row,['movies','TV'],{'inodes':set(),'paths':{str(alias)}})
            self.assertTrue(p.exists());self.assertTrue(alias.exists())
            other=s.add('downloads/a.mkv','other.mkv','rapid')
            args=dict(writers_paused=True,playback_confirmed=False,automated=True,authorization_check=lambda:None)
            with patch('app.qb_index.get',return_value=clean),patch('app.batch_cleanup.host_open_handles',return_value=[]),patch('app.isolation_release.host_open_handles',return_value=[]),patch('app.cleanup_review.associate',return_value={'complete':True,'matches':['a.strm']}),patch('app.isolation_release.check_ranges'):
                with self.assertRaisesRegex(CleanupBlocked,'另有任务'):
                    move_batch(g,[ident],db,**args)
                self.assertTrue(p.exists());self.assertTrue(alias.exists())
                s.cancel(other)
                batch=move_batch(g,[ident],db,**args)['id']
                result=release(g,batch,**args,confirmed=True)
                self.assertEqual(result['state'],'released')
                self.assertEqual(result['logical_bytes'],3)
            self.assertFalse(p.exists());self.assertFalse(alias.exists())

    def test_automatic_checks_range_before_move_and_releases_single_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();g,row,p=self.fixture(root)
            args=dict(writers_paused=True,playback_confirmed=False,automated=True,authorization_check=lambda:None)
            with patch('app.batch_cleanup.preview',return_value=[row]),patch('app.qb_index.get',return_value={'inodes':set()}),patch('app.batch_cleanup.host_open_handles',return_value=[]),patch('app.isolation_release.check_ranges',side_effect=CleanupBlocked('读取失败')):
                with self.assertRaises(CleanupBlocked):move_batch(g,[row['id']],root/'db',**args)
            self.assertTrue(p.exists())
            with patch('app.batch_cleanup.preview',return_value=[row]),patch('app.qb_index.get',return_value={'inodes':set()}),patch('app.batch_cleanup.host_open_handles',return_value=[]),patch('app.isolation_release.host_open_handles',return_value=[]),patch('app.cleanup_review.associate',return_value={'complete':True,'matches':['a.strm']}),patch('app.isolation_release.check_ranges') as read:
                ident=move_batch(g,[row['id']],root/'db',**args)['id']
                with self.assertRaises(CleanupBlocked):
                    release(g,ident,**{**args,'authorization_check':lambda:(_ for _ in ()).throw(CleanupBlocked('授权失效'))},confirmed=True)
                self.assertTrue((root/'.nas115-isolation'/ident/'files/movies/a.mkv').exists())
                result=release(g,ident,**args,confirmed=True)
                self.assertEqual(result['state'],'released')
                self.assertEqual(read.call_count,2)
            self.assertFalse(p.exists())
            self.assertFalse((root/'.nas115-isolation'/ident/'files/movies/a.mkv').exists())

class CleanupTokenTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='posix','requires Unix socket')
    def test_cleanup_reuses_gateway_rotation_after_40140125(self):
        import httpx
        from app.native115 import Native115
        from app.pan_tokens import Tokens,REFRESH_URL
        from app.token_broker import ReadOnlyTokens,RefreshBroker,refresh_current
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'tokens.json';calls=[]
            values={'PAN115_ACCESS_TOKEN':'a1','PAN115_REFRESH_TOKEN':'r1'}
            def handler(req):
                calls.append(str(req.url))
                if str(req.url)==REFRESH_URL:
                    return httpx.Response(200,json={'code':0,'data':{'access_token':'a2','refresh_token':'r2','expires_in':3600}})
                if req.headers['Authorization']=='Bearer a1':return httpx.Response(200,json={'state':False,'code':40140125})
                self.assertEqual(req.headers['Authorization'],'Bearer a2')
                return httpx.Response(200,json={'state':True})
            transport=httpx.MockTransport(handler);manager=Tokens(p)
            broker=RefreshBroker(p,lambda seed,rejected:refresh_current(manager,values,seed,rejected,transport=transport))
            try:
                client=Native115('a1','0',transport,ReadOnlyTokens(p),'r1')
                client.request('GET','/open/ufile/files')
                client.request('GET','/open/ufile/files')
                client.request('POST','/open/ufile/downurl',data={'pick_code':'test'})
                self.assertEqual(calls.count(REFRESH_URL),1)
                self.assertEqual(manager.state('a1','r1')['refresh'],'r2')
                self.assertEqual(broker.path.stat().st_mode & 0o777,0o600)
            finally:broker.close()

    @unittest.skipUnless(os.name=='posix','requires Unix socket')
    def test_missing_broker_fails_closed_without_refresh(self):
        from app.pan_tokens import TokenUnavailable
        from app.token_broker import ReadOnlyTokens
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'tokens.json'
            with self.assertRaises(TokenUnavailable):ReadOnlyTokens(p).access('a1','r1',rejected='a1')
            self.assertFalse(p.exists())

class ConcurrentCleanupTests(unittest.TestCase):
    def test_active_unrelated_job_does_not_invalidate_intent(self):
        from app.batch_cleanup import ensure_aliases_unused
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();control=root/'control';control.mkdir()
            s=JobStore(root/'db');session='a'*24;op='b'*24
            a=s.add_many([('movies/a.mkv','a.mkv','rapid')],auto_session=session)[0]
            s.claim(a);s.update(a,'verified')
            b=s.add('movies/b.mkv','b.mkv','rapid');s.claim(b)
            self.assertEqual(s.next_auto_release(session,op,incremental=True,concurrent=True),[a])
            svc=Service(root,root/'db',control)
            try:
                svc.check_one_auto_intent(op,a)
                ensure_aliases_unused(root/'db',a,['movies/a.mkv'],'a.mkv')
                c=s.add('movies/a.mkv','c.mkv','rapid')
                with self.assertRaises(CleanupBlocked):svc.check_one_auto_intent(op,a)
                with self.assertRaises(CleanupBlocked):ensure_aliases_unused(root/'db',a,['movies/a.mkv'],'a.mkv')
                s.cancel(c)
                s.add('movies/c.mkv','a.mkv','rapid')
                with self.assertRaises(CleanupBlocked):ensure_aliases_unused(root/'db',a,['movies/a.mkv'],'a.mkv')
            finally:svc.pool.shutdown()

    @unittest.skipUnless(os.name=='posix','requires flock')
    def test_final_mutation_gate_excludes_admission(self):
        from app.maintenance import admission_lock,maintenance_lock
        with tempfile.TemporaryDirectory() as t:
            db=Path(t)/'db'
            with maintenance_lock(db,create=True),admission_lock(db,create=True):pass
            with maintenance_lock(db,create=True):
                with maintenance_lock(db),admission_lock(db,exclusive=True):
                    with self.assertRaises(ValueError):
                        with admission_lock(db):pass
                with admission_lock(db):pass
                with self.assertRaises(ValueError):
                    with maintenance_lock(db,exclusive=True):pass

    def test_new_admission_after_preview_prevents_move(self):
        from contextlib import contextmanager
        from app.batch_cleanup import move_batch
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();(root/'movies').mkdir()
            p=root/'movies'/'a.mkv';p.write_bytes(b'abc')
            s=JobStore(root/'db');a=s.add('movies/a.mkv','a.mkv','rapid')
            s.claim(a);s.update(a,'verified')
            row={'id':a,'local':'movies/a.mkv','cloud':'a.mkv','fp':list(fingerprint(p)),'paths':['movies/a.mkv'],'state':'candidate'}
            @contextmanager
            def gate():
                s.add('movies/a.mkv','other.mkv','verify')
                yield
            g=SimpleNamespace(root=root,settings={},admission_guard=gate)
            with patch('app.batch_cleanup.preview',return_value=[row]),patch('app.qb_index.get',return_value={'inodes':set()}):
                with self.assertRaisesRegex(CleanupBlocked,'另有任务'):
                    move_batch(g,[a],root/'db',writers_paused=True,playback_confirmed=True)
            self.assertEqual(p.read_bytes(),b'abc')
            self.assertFalse((root/'.nas115-isolation').exists())
