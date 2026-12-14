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
