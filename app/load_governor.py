"""Conservative host-pressure feedback for file workers; never changes OSS rate."""
import os
import threading
from pathlib import Path

DEFAULT_WORKERS=4
MAX_WORKERS=8
MIN_WORKERS=2
INTERVAL=15
LOW_SAMPLES=8
RECOVERY_SAMPLES=3
IO_HIGH=0.25
IO_RECOVERY=0.15

class HostSampler:
    def __init__(self):
        self.previous=None

    def __call__(self):
        try:
            fields=Path('/proc/stat').read_text().splitlines()[0].split()
            if fields[0]!='cpu':return None
            ticks=tuple(map(int,fields[1:9]))
            if len(ticks)<5:return None
            mem={line.split(':',1)[0]:int(line.split()[1]) for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith(('MemTotal:','MemAvailable:'))}
            cpus=len(os.sched_getaffinity(0)) if hasattr(os,'sched_getaffinity') else (os.cpu_count() or 1)
            load=os.getloadavg()[0]/max(1,cpus)
            available=mem['MemAvailable']
            if mem['MemTotal']<=0 or available<0:return None
            sample={'load':load,'memory':available/mem['MemTotal'],'available_kb':available,'cpu':None,'io':None}
            old=self.previous;self.previous=ticks
            if old is not None:
                delta=[a-b for a,b in zip(ticks,old)]
                if min(delta)>=0 and sum(delta)>0:
                    total=sum(delta)
                    sample['io']=delta[4]/total
                    sample['cpu']=(total-delta[3]-delta[4])/total
            return sample
        except (OSError,ValueError,KeyError,IndexError,ZeroDivisionError):
            self.previous=None
            return None

class LoadGovernor:
    def __init__(self,scheduler,sampler=None):
        self.scheduler=scheduler
        self.sampler=sampler or HostSampler()
        self.stop_event=threading.Event()
        self.thread=None
        self.low=0
        self.recovery=0
        self.state={'reason':'default','default':DEFAULT_WORKERS,'maximum':MAX_WORKERS}

    def tick(self):
        s=self.sampler()
        n=self.scheduler.workers
        if s is None:
            self.low=self.recovery=0;target=MIN_WORKERS;reason='sample_unavailable'
        elif s['memory']<0.15 or s['available_kb']<1024*1024:
            self.low=self.recovery=0;target=MIN_WORKERS;reason='memory'
        elif s['load']>=0.8 or (s['cpu'] is not None and s['cpu']>=0.7) or (s['io'] is not None and s['io']>IO_HIGH):
            self.low=self.recovery=0;target=MIN_WORKERS;reason='pressure'
        elif n<DEFAULT_WORKERS:
            # Hysteresis: do not oscillate between 2 and 4 in the 15–25% band,
            # including when the queue is temporarily idle.
            self.low=0;target=n;reason='balanced'
            if s['io'] is not None and s['cpu'] is not None and s['io']<IO_RECOVERY and s['cpu']<0.7:
                self.recovery+=1
                if self.recovery>=RECOVERY_SAMPLES:
                    target=DEFAULT_WORKERS;self.recovery=0;reason='default'
            else:self.recovery=0
        elif not self.scheduler.demand():
            self.low=self.recovery=0;target=DEFAULT_WORKERS;reason='default'
        elif s['cpu'] is not None and s['io'] is not None and s['load']<0.5 and s['cpu']<0.35 and s['io']<0.05 and s['memory']>=0.30 and s['available_kb']>=2*1024*1024:
            self.recovery=0;self.low+=1;target=n;reason='observing'
            if self.low>=LOW_SAMPLES:
                target=min(MAX_WORKERS,n+2)
                self.low=0;reason='low_load'
        else:
            self.low=self.recovery=0;target=min(n,DEFAULT_WORKERS);reason='balanced'
        if target!=n:self.scheduler.resize(target)
        self.state={'reason':reason,'default':DEFAULT_WORKERS,'maximum':MAX_WORKERS}

    def start(self):
        self.tick()
        self.thread=threading.Thread(target=self._loop,name='migration-load-governor',daemon=True)
        self.thread.start()

    def _loop(self):
        while not self.stop_event.wait(INTERVAL):
            try:self.tick()
            except Exception:
                # No adaptive acceleration on a failed measurement.
                self.low=self.recovery=0
                self.scheduler.resize(MIN_WORKERS)
                self.state={'reason':'sample_unavailable','default':DEFAULT_WORKERS,'maximum':MAX_WORKERS}

    def close(self):
        self.stop_event.set()
        if self.thread:self.thread.join(timeout=2)
