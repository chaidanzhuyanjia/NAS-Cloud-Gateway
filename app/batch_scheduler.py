"""Bounded round-robin dispatch across migration batches."""
from collections import deque
from threading import RLock

class BatchScheduler:
    def __init__(self,pool,workers,paused,queued):
        self.pool=pool;self.workers=workers
        self.paused=paused;self.queued=queued
        self.lock=RLock();self.batches=deque()
        self.running=0;self.closed=False

    def submit_batch(self,fn,items):
        with self.lock:
            if self.closed:raise RuntimeError('scheduler closed')
            batch=deque((fn,i,j) for i,j in items)
            if batch:self.batches.append(batch)
            self._pump()

    def resize(self,workers):
        if not 1<=workers<=8:raise ValueError('invalid worker limit')
        with self.lock:
            if self.closed:return
            self.workers=workers
            # Lowering the limit only stops new admissions, never kills a task.
            self._pump()

    def demand(self):
        with self.lock:
            return self.running>=self.workers and bool(self.batches) and not self.paused()

    def resume(self):
        with self.lock:self._pump()

    def _pump(self):
        # Never put an entire large batch in a FIFO executor.
        while not self.closed and self.running<self.workers and self.batches and not self.paused():
            batch=self.batches.popleft()
            fn,i,j=batch.popleft()
            if batch:self.batches.append(batch)
            if not self.queued(i):continue
            self.running+=1
            try:self.pool.submit(self._run,fn,i,j)
            except BaseException:
                self.running-=1
                self.batches.appendleft(deque([(fn,i,j)]))
                raise

    def _run(self,fn,i,j):
        try:fn(i,j)
        finally:
            with self.lock:
                self.running-=1
                self._pump()

    def close(self):
        with self.lock:
            self.closed=True;self.batches.clear()
