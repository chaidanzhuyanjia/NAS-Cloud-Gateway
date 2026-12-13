import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from app.job_store import JobStore
from app.recovery import recovery_target

class RecoveryTests(unittest.TestCase):
    def test_never_replays_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=JobStore(Path(tmp)/'jobs.db')
            i=s.add('a','TV/a','upload')
            s=JobStore(s.path)
            g=SimpleNamespace(store=s,prefix='/115')
            self.assertEqual(recovery_target(g,i,'/115'),{'local':'a','cloud':'TV/a','mode':'verify'})
            with self.assertRaises(ValueError): recovery_target(g,i,'/other')
            self.assertEqual(s.rows()[0]['state'],'interrupted')
    def test_active_and_missing_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=JobStore(Path(tmp)/'jobs.db'); i=s.add('a','a','verify')
            g=SimpleNamespace(store=s,prefix='/115')
            for ident in (i,'missing'):
                with self.assertRaises(ValueError): recovery_target(g,ident,'/115')
            self.assertTrue(s.cancel(i))
            self.assertEqual(recovery_target(g,i,'/115')['mode'],'verify')
