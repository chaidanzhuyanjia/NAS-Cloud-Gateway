import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from app.batch_scheduler import BatchScheduler
from app.load_governor import LoadGovernor,LOW_SAMPLES,DEFAULT_WORKERS,RECOVERY_SAMPLES

class FakeScheduler:
    workers=DEFAULT_WORKERS
    busy=True
    def resize(self,n):self.workers=n
    def demand(self):return self.busy

class GovernorTests(unittest.TestCase):
    def test_sustained_low_load_and_pressure(self):
        sched=FakeScheduler()
        sample={'cpu':.2,'io':.02,'load':.25,'memory':.6,'available_kb':6000000}
        gov=LoadGovernor(sched,lambda:sample)
        for _ in range(LOW_SAMPLES-1):gov.tick()
        self.assertEqual(sched.workers,4)
        gov.tick();self.assertEqual(sched.workers,6)
        for _ in range(LOW_SAMPLES):gov.tick()
        self.assertEqual(sched.workers,8)
        sample['io']=.26;gov.tick();self.assertEqual(sched.workers,2)
        self.assertEqual(gov.state['reason'],'pressure')
        sample['io']=.01
        for _ in range(RECOVERY_SAMPLES):gov.tick()
        self.assertEqual(sched.workers,4)
        sample['available_kb']=500000;gov.tick()
        self.assertEqual(sched.workers,2)
        self.assertEqual(gov.state['reason'],'memory')

    def test_io_hysteresis_and_recovery(self):
        sched=FakeScheduler()
        sample={'cpu':.2,'io':.159,'load':.4,'memory':.6,'available_kb':6000000}
        gov=LoadGovernor(sched,lambda:sample)
        for _ in range(12):gov.tick()
        self.assertEqual(sched.workers,4)
        sample['io']=.25;gov.tick();self.assertEqual(sched.workers,4)
        sample['io']=.251;gov.tick();self.assertEqual(sched.workers,2)
        for io in (.25,.20,.15):
            sample['io']=io
            for _ in range(RECOVERY_SAMPLES+1):gov.tick()
            self.assertEqual(sched.workers,2)
        sample['io']=.14
        for _ in range(RECOVERY_SAMPLES-1):gov.tick()
        self.assertEqual(sched.workers,2)
        sample['io']=.16;gov.tick()
        sample['io']=.14
        for _ in range(RECOVERY_SAMPLES-1):gov.tick()
        self.assertEqual(sched.workers,2)
        gov.tick();self.assertEqual(sched.workers,4)
        for _ in range(LOW_SAMPLES+1):gov.tick()
        self.assertEqual(sched.workers,4)
        sample['cpu']=.71;gov.tick();self.assertEqual(sched.workers,2)

    def test_idle_and_invalid_sample_do_not_accelerate(self):
        sched=FakeScheduler();sched.busy=False
        sample={'cpu':.1,'io':.01,'load':.1,'memory':.6,'available_kb':6000000}
        gov=LoadGovernor(sched,lambda:sample)
        for _ in range(20):gov.tick()
        self.assertEqual(sched.workers,4)
        gov.sampler=lambda:None;gov.tick()
        self.assertEqual(sched.workers,2)
        self.assertEqual(gov.state['reason'],'sample_unavailable')

    def test_resize_drains_without_interrupting_running_tasks(self):
        gate=threading.Event();lock=threading.Lock();started=[];finished=[]
        def run(i,j):
            with lock:started.append(i)
            gate.wait(4)
            with lock:finished.append(i)
        with ThreadPoolExecutor(max_workers=8) as pool:
            s=BatchScheduler(pool,4,lambda:False,lambda i:True)
            def until(f):
                end=time.monotonic()+3
                while not f() and time.monotonic()<end:time.sleep(.01)
                self.assertTrue(f())
            try:
                s.submit_batch(run,[(i,None) for i in range(12)])
                until(lambda:len(started)==4)
                s.resize(2);self.assertEqual(s.running,4)
                s.resize(8);until(lambda:len(started)==8)
                s.resize(2);self.assertEqual(s.running,8)
                self.assertEqual(len(finished),0)
                gate.set();until(lambda:len(finished)==12)
                self.assertEqual(set(finished),set(range(12)))
            finally:gate.set();s.close()

if __name__=='__main__':unittest.main()
