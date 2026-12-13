"""SQLite-backed migration queue with atomic submission and explicit cancellation."""
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

MAX_BATCH = 5000
MAX_ACTIVE = 10000
ACTIVE = ('queued', 'hashing', 'uploading', 'verifying')


class JobStore:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self.db()) as c:
            c.execute('create table if not exists jobs(id text primary key, local text, cloud text, mode text, state text, done integer, total integer, detail text, updated real)')
            c.execute('create index if not exists jobs_state_cloud on jobs(state,cloud)')
            c.execute('create index if not exists jobs_updated on jobs(updated,id)')
            c.execute('create table if not exists media_hash_cache(fp text primary key, sha1 text not null, updated real not null)')
            # Never replay an upload automatically after uncertain shutdown.
            c.execute("update jobs set state='interrupted',detail='服务重启，请重新核验或预览后提交' where state in ('queued','hashing','uploading','verifying')")

    def db(self):
        c = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        c.row_factory = sqlite3.Row
        return c

    def add(self, local, cloud, mode):
        return self.add_many([(local, cloud, mode)])[0]

    def add_many(self, entries):
        entries = list(entries)
        if not 1 <= len(entries) <= MAX_BATCH:
            raise ValueError(f'每批支持1至{MAX_BATCH}个文件；未提交任务')
        targets = [cloud for _, cloud, _ in entries]
        if len(set(targets)) != len(targets):
            raise ValueError('本批存在重复云端目标；未提交任务')
        ids = [secrets.token_hex(12) for _ in entries]
        now = time.time()
        with closing(self.db()) as c:
            c.execute('begin immediate')
            try:
                active = c.execute("select cloud from jobs where state in ('queued','hashing','uploading','verifying')").fetchall()
                if len(active) + len(entries) > MAX_ACTIVE:
                    raise ValueError('运行及排队任务容量不足；未提交任务')
                if set(targets).intersection(r['cloud'] for r in active):
                    raise ValueError('目标已有排队或运行任务；未提交任务')
                c.executemany('insert into jobs values(?,?,?,?,?,?,?,?,?)', [(i, local, cloud, mode, 'queued', 0, 0, '', now) for i, (local, cloud, mode) in zip(ids, entries)])
                c.commit()
            except BaseException:
                c.rollback()
                raise
        return ids

    def claim(self, ident):
        with closing(self.db()) as c:
            return c.execute("update jobs set state='hashing',updated=? where id=? and state='queued'", (time.time(), ident)).rowcount == 1

    def cancel(self, ident):
        with closing(self.db()) as c:
            return c.execute("update jobs set state='cancelled',detail='用户取消排队任务；未开始处理',updated=? where id=? and state='queued'", (time.time(), ident)).rowcount == 1

    def cancel_queued(self):
        with closing(self.db()) as c:
            return c.execute("update jobs set state='cancelled',detail='用户批量取消排队；未开始处理',updated=? where state='queued'", (time.time(),)).rowcount

    def update(self, id, state, done=0, total=0, detail=''):
        with closing(self.db()) as c:
            c.execute("update jobs set state=?,done=?,total=?,detail=?,updated=? where id=? and state!='cancelled'", (state, done, total, detail, time.time(), id))

    def hash_lookup(self, key):
        with closing(self.db()) as c:
            row=c.execute('select sha1 from media_hash_cache where fp=?',(key,)).fetchone()
            return row['sha1'] if row else None

    def hash_save(self,key,digest):
        with closing(self.db()) as c:
            c.execute('insert or replace into media_hash_cache values(?,?,?)',(key,digest,time.time()))
            c.execute('delete from media_hash_cache where fp in (select fp from media_hash_cache order by updated desc limit -1 offset 20000)')

    def active_count(self):
        with closing(self.db()) as c:
            return c.execute("select count(*) from jobs where state in ('queued','hashing','uploading','verifying')").fetchone()[0]

    def active_upload_count(self):
        with closing(self.db()) as c:
            return c.execute("select count(*) from jobs where mode='upload' and state in ('queued','hashing','uploading','verifying')").fetchone()[0]

    def rows(self, limit=200, offset=0):
        with closing(self.db()) as c:
            return [dict(r) for r in c.execute('select * from jobs order by updated desc,id desc limit ? offset ?', (limit, offset))]

    def page(self, limit=50, offset=0, state=''):
        if not 1 <= limit <= 200 or offset < 0:
            raise ValueError('任务分页参数无效')
        with closing(self.db()) as c:
            c.execute('begin')
            counts = {r['state']: r['n'] for r in c.execute('select state,count(*) n from jobs group by state')}
            where = ' where state=?' if state else ''
            params = (state,) if state else ()
            total = counts.get(state, 0) if state else sum(counts.values())
            rows = [dict(r) for r in c.execute('select * from jobs'+where+' order by updated desc,id desc limit ? offset ?', (*params, limit, offset))]
            c.commit()
        return {'rows': rows, 'total': total, 'counts': counts, 'limit': limit, 'offset': offset}
