"""Record migration verification evidence; never authorize or perform deletion."""
import json
import sqlite3
import time
from contextlib import closing


class Evidence:
    def __init__(self, path):
        self.path = str(path)
        with closing(self.db()) as c:
            c.execute('create table if not exists evidence(job_id text primary key, local_path text not null, cloud_path text not null, cloud_base text not null, local_fp text not null, sha1 text not null, checked_at real not null)')
            c.commit()

    def db(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    def record(self, job_id, local, cloud, base, fp, sha1):
        with closing(self.db()) as c:
            c.execute('insert or replace into evidence values(?,?,?,?,?,?,?)', (job_id,local,cloud,base,json.dumps(fp),sha1,time.time()))
            c.commit()

    def lookup(self, job_id):
        with closing(self.db()) as c:
            row = c.execute('select * from evidence where job_id=?',(job_id,)).fetchone()
        return dict(row) if row else None

    def assess(self, job_id, local, cloud, base, fp):
        row = self.lookup(job_id)
        if row is None:
            return {'state':'missing','detail':'没有持久化核验记录，请重新核验'}
        if (row['local_path'],row['cloud_path'],row['cloud_base']) != (local,cloud,base):
            return {'state':'changed','detail':'当前文件或云端配置与核验记录不同，请重新核验'}
        if json.loads(row['local_fp']) != list(fp):
            return {'state':'changed','detail':'本地文件状态已变化，请重新核验'}
        return {'state':'record_matches','sha1':row['sha1'],'checked_at':row['checked_at'],
                'detail':'核验记录与当前本地文件状态及云端配置匹配；仍需重新查询云端并验证真实播放'}
