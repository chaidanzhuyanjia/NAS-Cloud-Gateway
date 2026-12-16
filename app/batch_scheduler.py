"""Bounded round-robin dispatch across migration batches."""
from collections import deque
from threading import RLock

FIXED_WORKERS=2

class BatchScheduler:
    def __init__(self,pool,workers,paused,queued):
        if workers!=FIXED_WORKERS:raise ValueError('migration workers fixed at 2')
        self.pool=pool;self.workers=FIXED_WORKERS
        self.paused=paused;self.queued=queued
        self.lock=RLock();self.batches=deque()
        self.running=0;self.closed=False;self.active_ids=set()

    def submit_batch(self,fn,items):
        with self.lock:
            if self.closed:raise RuntimeError('scheduler closed')
            batch=deque((fn,i,j) for i,j in items)
            if batch:self.batches.append(batch)
            self._pump()

    def reconcile(self,repair):
        # Freeze admissions/completions while comparing the DB with owned slots.
        with self.lock:return repair(tuple(self.active_ids))

    def resume(self):
        with self.lock:self._pump()

    def _pump(self):
        # Never put an entire large batch in a FIFO executor.
        while not self.closed and self.running<self.workers and self.batches and not self.paused():
            batch=self.batches.popleft()
            fn,i,j=batch.popleft()
            if batch:self.batches.append(batch)
            if not self.queued(i):continue
            self.running+=1;self.active_ids.add(i)
            try:self.pool.submit(self._run,fn,i,j)
            except BaseException:
                self.active_ids.discard(i);self.running-=1
                self.batches.appendleft(deque([(fn,i,j)]))
                raise

    def _run(self,fn,i,j):
        try:fn(i,j)
        finally:
            with self.lock:
                self.active_ids.discard(i);self.running-=1
                self._pump()

    def close(self):
        with self.lock:
            self.closed=True;self.batches.clear()
