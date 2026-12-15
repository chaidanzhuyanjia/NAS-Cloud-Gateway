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

class ParallelSchedulerTests(unittest.TestCase):
    def test_two_workers_and_round_robin_between_batches(self):
        import threading,time
        from concurrent.futures import ThreadPoolExecutor
        from app.batch_scheduler import BatchScheduler
        lock=threading.Lock();started=[];release={i:threading.Event() for i in 'abcdeXYZ'}
        def work(i,j):
            with lock:started.append(i)
            if not release[i].wait(8):raise RuntimeError('test timed out')
        def until(test):
            end=time.monotonic()+5
            while not test():
                if time.monotonic()>end:self.fail('scheduler did not progress: '+str(started))
                time.sleep(.01)
        with ThreadPoolExecutor(max_workers=2) as pool:
            sched=BatchScheduler(pool,2,lambda:False,lambda i:True)
            try:
                sched.submit_batch(work,[(x,None) for x in 'abcde'])
                until(lambda:len(started)==2);self.assertEqual(set(started),{'a','b'})
                sched.submit_batch(work,[(x,None) for x in 'XYZ'])
                release['a'].set();until(lambda:'c' in started)
                release['b'].set();until(lambda:'X' in started)
                self.assertNotIn('d',started)
            finally:
                sched.close()
                for event in release.values():event.set()

    def test_parallel_auto_candidate_does_not_block_other_running_file(self):
        with tempfile.TemporaryDirectory() as t:
            s=JobStore(Path(t)/'db');session='a'*24;op='b'*24
            a,b=s.add_many([('a','a','rapid'),('b','b','rapid')],auto_session=session)
            s.claim(a);s.update(a,'verified');s.claim(b)
            self.assertEqual(s.next_auto_release(session,op,incremental=True,concurrent=True),[a])
            self.assertEqual(s.auto_summary(session),{'pending':1,'sent':1})

    def test_gateway_submits_and_runs_during_independent_cleanup(self):
        import hashlib,threading,time
        from app.maintenance import maintenance_lock
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve();s=JobStore(root/'jobs.db')
            events={i:threading.Event() for i in 'abc'}
            proceed={i:threading.Event() for i in 'abc'}
            for i in 'abc':(root/(i+'.mkv')).write_bytes(b'abc')
            class Cloud:
                base='115-native://123/0'
                def get(self,path):
                    i=Path(path).stem
                    events[i].set()
                    if not proceed[i].wait(8):raise ValueError('test timed out')
                    return {'is_dir':False,'size':3,'hash_info':{'sha1':hashlib.sha1(b'abc').hexdigest()}}
            g=Gateway(root,'/115',Cloud(),s,workers=2)
            def job(i):return Job(local=i+'.mkv',cloud=i+'.mkv')
            try:
                with maintenance_lock(s.path,create=True):
                    g.submit([job('a'),job('b')])
                    self.assertTrue(events['a'].wait(5))
                    self.assertTrue(events['b'].wait(5))
                    g.submit([job('c')])
                    self.assertFalse(events['c'].is_set())
                    proceed['a'].set()
                    self.assertTrue(events['c'].wait(5))
                    proceed['b'].set();proceed['c'].set()
                    end=time.monotonic()+5
                    while s.active_count() and time.monotonic()<end:time.sleep(.02)
                    self.assertEqual(s.page(state='verified')['total'],3)
            finally:
                for event in proceed.values():event.set()
                g.close();g.pool.shutdown(wait=True)
