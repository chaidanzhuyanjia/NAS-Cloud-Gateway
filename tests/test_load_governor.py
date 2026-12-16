import threading
import time
import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from app.batch_scheduler import BatchScheduler,FIXED_WORKERS
from app.gateway import Gateway
from app.job_store import JobStore

class FixedWorkersTests(unittest.TestCase):
    def test_gateway_is_hard_limited(self):
        with tempfile.TemporaryDirectory() as t:
            s=JobStore(Path(t)/'jobs.db')
            with self.assertRaises(ValueError):Gateway(t,'/115',object(),s,workers=8)
            g=Gateway(t,'/115',object(),s)
            try:
                self.assertEqual(g.scheduler.workers,2)
                self.assertFalse(hasattr(g,'load_governor'))
                self.assertFalse(hasattr(g.scheduler,'resize'))
            finally:g.close();g.pool.shutdown(wait=True)

    def test_two_workers_across_batches(self):
        lock=threading.Lock();started=[];finished=[];active=0;peak=0
        gate=threading.Event()
        def work(i,j):
            nonlocal active,peak
            with lock:
                active+=1;peak=max(peak,active);started.append(i)
            gate.wait(4)
            with lock:active-=1;finished.append(i)
        def until(f):
            end=time.monotonic()+3
            while not f() and time.monotonic()<end:time.sleep(.01)
            self.assertTrue(f())
        with ThreadPoolExecutor(max_workers=8) as pool:
            for n in (1,4,6,8):
                with self.assertRaises(ValueError):BatchScheduler(pool,n,lambda:False,lambda i:True)
            s=BatchScheduler(pool,FIXED_WORKERS,lambda:False,lambda i:True)
            try:
                s.submit_batch(work,[(i,None) for i in range(20)])
                until(lambda:len(started)==2)
                s.submit_batch(work,[(i,None) for i in range(20,40)])
                self.assertEqual(s.running,2)
                gate.set();until(lambda:len(finished)==40)
                self.assertEqual(peak,2)
                self.assertEqual(set(finished),set(range(40)))
            finally:gate.set();s.close()

if __name__=='__main__':unittest.main()
