import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from app.job_store import JobStore

class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.path=Path(self.tmp.name)/'jobs.db'; self.store=JobStore(self.path)
    def tearDown(self): self.tmp.cleanup()
    def test_large_batch_and_pages(self):
        ids=self.store.add_many([(str(i),f'cloud/{i}','verify') for i in range(1200)])
        self.assertEqual(len(ids),1200); self.assertEqual(self.store.active_count(),1200)
        a=self.store.page(100); b=self.store.page(100,100)
        self.assertEqual(a['total'],1200); self.assertFalse({r['id'] for r in a['rows']} & {r['id'] for r in b['rows']})
    def test_bulk_queue_over_both_limits_and_restart(self):
        from unittest.mock import patch
        items=[(str(i),'cloud/'+str(i),'upload') for i in range(10501)]
        with self.assertRaises(ValueError):self.store.add_many(items)
        with patch('app.job_store.WRITE_BATCH',256):
            ids=self.store.add_many(items,bulk=True,auto_session='session')
        self.assertEqual(len(ids),10501)
        self.assertEqual(self.store.active_count(),10501)
        self.assertEqual(self.store.auto_summary('session'),{'pending':10501})
        with self.assertRaises(ValueError):self.store.add_many([('new','new','verify'),('conflict','cloud/10500','verify')],bulk=True)
        self.assertEqual(self.store.active_count(),10501)
        self.assertEqual(self.store.cancel_queued(),10501)
        self.assertEqual(self.store.active_count(),0)
        ids=self.store.add_many(items,bulk=True)
        reopened=JobStore(self.path)
        self.assertEqual(len(reopened.failed_selection()),10501)
        self.assertEqual(len(reopened.selected_retry(ids,'upload',failed_only=True)),10501)

    def test_atomic_duplicate_rejection(self):
        self.store.add('a','x','verify')
        for items in [[('b','y','verify'),('c','x','verify')],[('b','y','verify'),('c','y','verify')]]:
            with self.assertRaises(ValueError): self.store.add_many(items)
            self.assertEqual(self.store.active_count(),1)
    def test_claim_cancel_exclusive(self):
        a=self.store.add('a','a','verify'); b=self.store.add('b','b','verify')
        self.assertTrue(self.store.cancel(a)); self.assertFalse(self.store.claim(a)); self.assertTrue(self.store.claim(b)); self.assertFalse(self.store.cancel(b)); self.assertFalse(self.store.claim(b))
        self.store.update(a,'verified'); self.assertEqual(self.store.page(state='cancelled')['total'],1)
    def test_restart_marks_uncertain_work(self):
        a=self.store.add('a','a','upload'); self.store.claim(a); self.store.update(a,'uploading'); self.store.add('b','b','verify')
        new=JobStore(self.path); self.assertEqual(new.active_count(),0); self.assertEqual(new.page(state='interrupted')['total'],2)
    def test_concurrent_duplicate_admission(self):
        def submit(i):
            try: self.store.add(str(i),'x','verify'); return True
            except ValueError: return False
        with ThreadPoolExecutor(max_workers=8) as pool: results=list(pool.map(submit,range(20)))
        self.assertEqual(sum(results),1); self.assertEqual(self.store.active_count(),1)
    def test_old_schema_preserved(self):
        i=self.store.add('old','x','verify'); self.store.claim(i); self.store.update(i,'verified',3,3,'ok')
        s=JobStore(self.path); self.assertEqual(s.rows()[0]['id'],i); self.assertEqual(s.rows()[0]['state'],'verified')

if __name__=='__main__': unittest.main()
