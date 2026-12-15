import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from app.job_store import JobStore
from app.maintenance import maintenance_lock
from app.web_cleanup_agent import Service
from app.isolation_release import release
from app.host_cleanup import CleanupBlocked

class WorkbenchTests(unittest.TestCase):
    def test_grouped_jobs_and_cleanup_status(self):
        with tempfile.TemporaryDirectory() as t:
            s=JobStore(Path(t)/'jobs.db')
            a=s.add('a','a','verify');s.claim(a);s.update(a,'verified',1,1)
            b=s.add('b','b','rapid')
            self.assertEqual(s.page(state='working')['total'],1)
            s.reconcile_cleanup({a:'isolated'})
            self.assertEqual(s.page(state='verified')['total'],0)
            s.reconcile_cleanup({a:'released'})
            self.assertEqual(s.page(state='history')['rows'][0]['state'],'released')
    def test_reconcile_multiple_manifests_is_idempotent(self):
        with tempfile.TemporaryDirectory() as t:
            s=JobStore(Path(t)/'jobs.db')
            a,b=s.add_many([('a','a','rapid'),('b','b','rapid')])
            for ident in (a,b):
                s.claim(ident);s.update(ident,'verified')
            s.reconcile_cleanup({a:'released',b:'isolated'})
            before=s.page()['rows']
            self.assertEqual(s.page()['counts'],{'released':1,'isolated':1})
            s.reconcile_cleanup({a:'released',b:'isolated'})
            self.assertEqual(s.page()['rows'],before)
            s.reconcile_cleanup({})
            self.assertEqual(s.page()['rows'],before)

    def test_bulk_scope_covers_all_pages_and_rejects_changed_scope(self):
        from app.batch_cleanup import verified_scope
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();control=root/'control';control.mkdir()
            s=JobStore(root/'db')
            ids=s.add_many([(str(i),str(i),'rapid') for i in range(187)])
            for ident in ids:
                s.claim(ident);s.update(ident,'verified')
            all_ids,digest=verified_scope(root/'db')
            self.assertEqual(set(ids),set(all_ids))
            self.assertEqual(len(all_ids),187)
            svc=Service(root,root/'db',control)
            try:
                with self.assertRaises(ValueError):svc.start({'action':'bulk_release','id':'a'*24,'scope_count':187,'scope_digest':digest,'writers_paused':True,'confirmed':False})
                s.update(ids[0],'blocked')
                with patch('app.qb_index.get') as qb,patch('app.web_cleanup_agent.move_batch') as move:
                    with self.assertRaises(CleanupBlocked):svc.bulk_release(None,{'id':'a'*24},{'scope_count':187,'scope_digest':digest})
                    qb.assert_not_called();move.assert_not_called()
            finally:svc.pool.shutdown()

    def test_seed_protection_is_persistent_and_not_pending(self):
        from app.batch_cleanup import SeedProtected,verified_scope
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();control=root/'control';control.mkdir()
            s=JobStore(root/'db');ident=s.add('movies/a.mkv','a','rapid');s.claim(ident);s.update(ident,'verified',3,3)
            svc=Service(root,root/'db',control);op='a'*24;svc.active=op
            ids,digest=verified_scope(root/'db')
            try:
                with patch('app.qb_index.get'),patch('app.web_cleanup_agent.move_batch',side_effect=SeedProtected('保留做种')),patch('app.web_cleanup_agent.release') as unlink:
                    row={'id':op,'action':'bulk_release','state':'running'}
                    svc.bulk_release(SimpleNamespace(settings={}),row,{'scope_count':1,'scope_digest':digest})
                unlink.assert_not_called();self.assertEqual(row['seed_protected'],1);self.assertEqual(row['retained'],0)
                s.reconcile_cleanup(svc.status()['job_states'])
                self.assertEqual(s.page(state='history')['rows'][0]['state'],'seed_protected')
                self.assertEqual(s.page(state='verified')['total'],0)
                self.assertEqual(verified_scope(root/'db')[0],[])
            finally:svc.pool.shutdown()

    def test_bulk_auth_failure_stops_remaining_files(self):
        from app.native115 import APIError
        from app.batch_cleanup import verified_scope
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();control=root/'control';control.mkdir()
            s=JobStore(root/'db');ids=s.add_many([('a','a','rapid'),('b','b','rapid')])
            for ident in ids:s.claim(ident);s.update(ident,'verified')
            _,digest=verified_scope(root/'db')
            svc=Service(root,root/'db',control);op='a'*24;svc.active=op
            row={'id':op,'action':'bulk_release','state':'running'}
            try:
                with patch('app.qb_index.get'),patch('app.web_cleanup_agent.move_batch',side_effect=APIError('40140125')) as move,patch('app.web_cleanup_agent.release') as release_file:
                    with self.assertRaisesRegex(CleanupBlocked,'40140125'):
                        svc.bulk_release(SimpleNamespace(settings={}),row,{'scope_count':2,'scope_digest':digest})
                    move.assert_called_once();release_file.assert_not_called()
                self.assertEqual(row['processed'],1)
                self.assertEqual(s.page(state='verified')['total'],2)
            finally:svc.pool.shutdown()

    def test_bulk_checks_each_file_and_keeps_failed(self):
        from app.batch_cleanup import verified_scope
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();control=root/'control';control.mkdir()
            s=JobStore(root/'db');ids=s.add_many([('a','a','rapid'),('b','b','verify')])
            for ident in ids:s.claim(ident);s.update(ident,'verified')
            ordered,digest=verified_scope(root/'db')
            svc=Service(root,root/'db',control);op='a'*24;svc.active=op
            row={'id':op,'action':'bulk_release','state':'running'}
            try:
                with patch('app.qb_index.get'),patch('app.web_cleanup_agent.move_batch',side_effect=[CleanupBlocked('QB仍引用该inode'),{}]),patch('app.web_cleanup_agent.release') as release_file:
                    result=svc.bulk_release(SimpleNamespace(settings={}),row,{'scope_count':2,'scope_digest':digest})
                self.assertEqual([x['state'] for x in result['rows']],['blocked','released'])
                self.assertEqual(row['processed'],2);self.assertEqual(row['retained'],1);self.assertEqual(row['released'],1)
                self.assertEqual(svc.read(op)['reasons'],{'QB仍引用该inode':1})
                release_file.assert_called_once()
                self.assertEqual(release_file.call_args.args[1],ordered[1])
            finally:svc.pool.shutdown()

    def test_bulk_scope_does_not_expand_when_new_migration_finishes(self):
        from app.batch_cleanup import verified_scope
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();control=root/'control';control.mkdir()
            s=JobStore(root/'db');a=s.add('movies/a','a','rapid')
            s.claim(a);s.update(a,'verified')
            ids,digest=verified_scope(root/'db')
            svc=Service(root,root/'db',control);op='b'*24;svc.active=op
            row={'id':op,'action':'bulk_release','state':'running','scope_ids':ids}
            b=s.add('movies/b','b','rapid');s.claim(b);s.update(b,'verified')
            try:
                with patch('app.qb_index.get'),patch('app.web_cleanup_agent.move_batch') as move,patch('app.web_cleanup_agent.release',return_value={'state':'released'}):
                    result=svc.bulk_release(SimpleNamespace(settings={}),row,{'scope_count':1,'scope_digest':digest})
                self.assertEqual(row['processed'],1)
                self.assertEqual([x['id'] for x in result['rows']],[a])
                self.assertEqual(move.call_args.args[1],[a])
            finally:svc.pool.shutdown()

    def test_precheck_reports_missing_evidence_and_qb_error(self):
        from app.batch_cleanup import preview
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);s=JobStore(root/'db')
            ident=s.add('a','a','rapid');s.claim(ident);s.update(ident,'verified')
            import sqlite3
            from app.evidence import Evidence
            Evidence(root/'db')
            g=SimpleNamespace(root=root,settings={})
            with patch('app.qb_index.get',return_value={'inodes':set()}):
                result=preview(g,[ident],root/'db')
                self.assertIn('缺少有效核验证据',result[0]['detail'])
            with patch('app.qb_index.get',side_effect=CleanupBlocked('QB认证失败')):
                with self.assertRaisesRegex(CleanupBlocked,'QB认证失败'):preview(g,[ident],root/'db')

    def test_failed_selection_crosses_pages_and_retries_latest_only(self):
        with tempfile.TemporaryDirectory() as t:
            s=JobStore(Path(t)/'db')
            ids=s.add_many([(f'file{i}',f'cloud{i}','rapid') for i in range(66)])
            for i,ident in enumerate(ids):
                s.claim(ident);s.update(ident,'blocked' if i%2 else 'interrupted')
            self.assertEqual(len(s.page(limit=12,state='failed')['rows']),12)
            self.assertEqual(set(s.failed_selection()),set(ids))
            self.assertEqual(len(s.selected_retry(ids,'rapid',failed_only=True)),66)
            with self.assertRaises(ValueError):s.selected_retry(ids,'rapid')
            latest=s.add('file0','cloud0','rapid');s.claim(latest);s.update(latest,'verified')
            rows=s.selected_retry(ids,'rapid',failed_only=True)
            self.assertEqual(len(rows),65)
            self.assertNotIn(ids[0],[r['id'] for r in rows])
            self.assertEqual(s.remove_records(ids=ids),66)
            self.assertEqual(s.page(state='failed')['total'],0)
            self.assertEqual(s.page(state='verified')['total'],1)

    def test_large_delete_rolls_back_all_chunks_on_changed_state(self):
        with tempfile.TemporaryDirectory() as t:
            s=JobStore(Path(t)/'db')
            ids=s.add_many([(str(i),str(i),'rapid') for i in range(201)])
            for ident in ids:s.claim(ident);s.update(ident,'blocked')
            s.update(ids[-1],'verified')
            with self.assertRaises(ValueError):s.remove_records(ids=ids)
            self.assertEqual(s.page(state='failed')['total'],200)
            self.assertEqual(s.page(state='verified')['total'],1)

    def test_selected_retry_is_not_automatic_upload(self):
        with tempfile.TemporaryDirectory() as t:
            s=JobStore(Path(t)/'jobs.db')
            a=s.add('a','a','rapid');s.claim(a);s.update(a,'missed')
            self.assertEqual(s.selected_retry([a],'upload')[0]['id'],a)
            b=s.add('a','a','verify');s.claim(b);s.update(b,'verified')
            with self.assertRaises(ValueError):s.selected_retry([a],'upload')
            with self.assertRaises(ValueError):s.selected_retry([b],'upload')
    @unittest.skipUnless(os.name=='posix','Linux flock required')
    def test_maintenance_interlock(self):
        with tempfile.TemporaryDirectory() as t:
            db=Path(t)/'jobs.db'
            with maintenance_lock(db,create=True):
                with self.assertRaises(ValueError):
                    with maintenance_lock(db,exclusive=True):pass
    def test_no_arbitrary_paths_and_confirmation(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();control=root/'control';control.mkdir()
            svc=Service(root,root/'jobs.db',control)
            try:
                with self.assertRaises(ValueError):svc.start({'action':'release','id':'a'*24,'batch':'../../movies','writers_paused':True,'playback_confirmed':True,'confirmed':True})
                with self.assertRaises(ValueError):svc.start({'action':'release','id':'a'*24,'batch':'b'*24,'writers_paused':True,'playback_confirmed':True,'confirmed':False})
                with self.assertRaises(ValueError):svc.start({'action':'preview','id':'a'*24,'ids':['/etc/passwd']})
            finally:svc.pool.shutdown()
    def test_release_requires_isolation_and_all_confirmations(self):
        g=SimpleNamespace(root=Path('/missing'))
        with self.assertRaises(CleanupBlocked):release(g,'a'*24,writers_paused=True,playback_confirmed=True,confirmed=False)
    def test_three_navigation_entries_and_no_legacy_ui(self):
        html=Path(__file__).resolve().parents[1]/'app/index.html'
        s=html.read_text(encoding='utf-8')
        self.assertEqual(s.count('data-tab='),3)
        self.assertNotIn('manualBatch',s)
        self.assertNotIn('cleanupExecute',s)
        self.assertNotIn('migration-ui.js',s)

@unittest.skipUnless(os.name=='posix','Linux file operations required')
class IsolatedReleaseTests(unittest.TestCase):
    def test_release_requires_fresh_cloud_and_preserves_unrelated(self):
        import hashlib
        from app.batch_cleanup import move_batch
        from app.isolation_release import load_manifest
        from app.gateway import fingerprint
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve()
            for d in ('movies','TV'): (root/d).mkdir()
            a=root/'movies'/'a.mkv';alias=root/'TV'/'alias.mkv';a.write_bytes(b'abc');os.link(a,alias)
            untouched=root/'movies'/'other.mkv';untouched.write_bytes(b'other')
            fp=fingerprint(a);sha=hashlib.sha1(b'abc').hexdigest()
            row={'id':'a'*24,'local':'movies/a.mkv','cloud':'a.mkv','fp':list(fp),'paths':['movies/a.mkv','TV/alias.mkv'],
                 'strm':['STRM/a.strm'],'bytes':3,'state':'candidate','sha1':sha,'cloud_base':'115-native://123/0','cloud_path':'/115/a.mkv'}
            cloud=SimpleNamespace(base='115-native://123/0',get=lambda _: {'is_dir':False,'size':3,'hash_info':{'sha1':sha}})
            g=SimpleNamespace(root=root,prefix='/115',ol=cloud,settings={'STRM_SCAN_DIR':'STRM'})
            JobStore(root/'jobs.db')
            with patch('app.batch_cleanup.preview',return_value=[row]),patch('app.qb_index.get',return_value={'inodes':set()}),patch('app.batch_cleanup.host_open_handles',return_value=[]):
                ident=move_batch(g,[row['id']],root/'jobs.db',writers_paused=True,playback_confirmed=True)['id']
            folder,_,_=load_manifest(root,ident)
            with patch('app.qb_index.get',return_value={'inodes':set()}),patch('app.isolation_release.host_open_handles',return_value=[]),patch('app.cleanup_review.associate',return_value={'complete':True,'matches':['a.strm']}),patch('app.isolation_release.check_ranges',side_effect=CleanupBlocked('range failed')):
                with self.assertRaises(CleanupBlocked):release(g,ident,writers_paused=True,playback_confirmed=True,confirmed=True)
            self.assertTrue((folder/'files/movies/a.mkv').exists())
            with patch('app.qb_index.get',return_value={'inodes':set()}),patch('app.isolation_release.host_open_handles',return_value=[]),patch('app.cleanup_review.associate',return_value={'complete':True,'matches':['a.strm']}),patch('app.isolation_release.check_ranges'):
                result=release(g,ident,writers_paused=True,playback_confirmed=True,confirmed=True)
            self.assertEqual(result['state'],'released')
            self.assertFalse((folder/'files/movies/a.mkv').exists())
            self.assertFalse((folder/'files/TV/alias.mkv').exists())
            self.assertEqual(untouched.read_bytes(),b'other')

class TaskRemovalTests(unittest.TestCase):
    def test_remove_selected_and_group_without_touching_media(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);source=root/'a.mkv';source.write_bytes(b'media')
            s=JobStore(root/'jobs.db')
            a=s.add(str(source),'a','rapid');s.claim(a);s.update(a,'blocked')
            b=s.add(str(source),'b','rapid');s.claim(b);s.update(b,'interrupted')
            c=s.add(str(source),'c','rapid');s.claim(c);s.update(c,'verified')
            d=s.add(str(source),'d','rapid')
            with self.assertRaises(ValueError):s.remove_records(ids=[a,c])
            self.assertEqual(s.page(state='failed')['total'],2)
            self.assertEqual(s.remove_records(ids=[a]),1)
            self.assertEqual(s.page(state='failed')['total'],1)
            self.assertEqual(s.remove_records(group='failed'),1)
            self.assertEqual(s.page(state='failed')['total'],0)
            self.assertEqual(s.page(state='verified')['total'],1)
            self.assertEqual(s.page(state='working')['total'],1)
            self.assertEqual(source.read_bytes(),b'media')
            with self.assertRaises(ValueError):s.remove_records(ids=[d])
            from contextlib import closing
            with closing(s.db()) as db:self.assertEqual(db.execute('select count(*) from jobs_archive').fetchone()[0],2)
    def test_delete_requires_explicit_scope(self):
        with tempfile.TemporaryDirectory() as t:
            s=JobStore(Path(t)/'jobs.db')
            for args in ({},{'group':'verified'},{'ids':[]},{'ids':['a'*24],'group':'failed'}):
                with self.assertRaises(ValueError):s.remove_records(**args)

    def test_retry_replaces_old_failed_record_atomically(self):
        with tempfile.TemporaryDirectory() as t:
            s=JobStore(Path(t)/'jobs.db')
            a=s.add('a','a','rapid');s.claim(a);s.update(a,'blocked')
            b=s.add('b','b','rapid')
            with self.assertRaises(ValueError):s.add_many([('a','a','rapid'),('b','b','rapid')],replaces=[a])
            self.assertEqual(s.page(state='failed')['total'],1)
            new=s.add_many([('a','a','rapid')],replaces=[a])
            self.assertEqual(s.page(state='failed')['total'],0)
            self.assertEqual(s.page(state='working')['total'],2)
            self.assertNotEqual(new,[a])
            from contextlib import closing
            with closing(s.db()) as c:self.assertEqual(c.execute('select count(*) from jobs_archive where id=?',(a,)).fetchone()[0],1)
