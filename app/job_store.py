"""SQLite-backed migration queue with atomic submission and explicit cancellation."""
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

MAX_BATCH = 5000
MAX_ACTIVE = 10000
WRITE_BATCH = 500
ACTIVE = ('queued', 'hashing', 'uploading', 'verifying')
DUPLICATE_NOTICE = '云端已有相同文件；等待选择是否清理本地。'


class JobStore:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self.db()) as c:
            c.execute('create table if not exists jobs(id text primary key, local text, cloud text, mode text, state text, done integer, total integer, detail text, updated real)')
            c.execute('create index if not exists jobs_state_cloud on jobs(state,cloud)')
            c.execute('create index if not exists jobs_updated on jobs(updated,id)')
            c.execute('create index if not exists jobs_cloud_updated on jobs(cloud,updated,id)')
            c.execute('create table if not exists jobs_archive as select * from jobs where 0')
            c.execute('create unique index if not exists archive_id on jobs_archive(id)')
            c.execute('create index if not exists archive_cloud on jobs_archive(cloud,updated,id)')
            c.execute('create table if not exists media_hash_cache(fp text primary key, sha1 text not null, updated real not null)')
            c.execute('create table if not exists preid_cache(fp text primary key, sha1 text not null, updated real not null)')
            c.execute("create table if not exists auto_release(job_id text primary key, session text not null, state text not null, operation text, detail text not null default '')")
            c.execute("update auto_release set state='interrupted',detail='服务重启，不自动继续释放' where state in ('pending','pending_duplicate','sent')")
            c.execute('create table if not exists queue_control(id integer primary key check(id=1), paused integer not null)')
            c.execute('insert or ignore into queue_control values(1,0)')
            # Never replay an upload automatically after uncertain shutdown.
            c.execute("update jobs set state='interrupted',detail='服务重启，请重新核验或预览后提交' where state in ('queued','hashing','uploading','verifying')")

    def db(self):
        c = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        c.row_factory = sqlite3.Row
        return c

    def add(self, local, cloud, mode):
        return self.add_many([(local, cloud, mode)])[0]

    def add_many(self, entries, *, replaces=(), auto_session=None, duplicate_only=False, bulk=False):
        entries = list(entries)
        replaces=tuple(replaces)
        if not entries or (not bulk and len(entries)>MAX_BATCH):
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
                if not bulk and len(active) + len(entries) > MAX_ACTIVE:
                    raise ValueError('运行及排队任务容量不足；未提交任务')
                if set(targets).intersection(r['cloud'] for r in active):
                    raise ValueError('目标已有排队或运行任务；未提交任务')
                # Archive selected failed attempts only when their replacements
                # can be queued in the same transaction. Keep evidence/checkpoints.
                if len(set(replaces))!=len(replaces):raise ValueError('重试记录重复')
                target_pairs={(local,cloud) for local,cloud,_ in entries}
                for ident in replaces:
                    old=c.execute('select * from jobs where id=?',(ident,)).fetchone()
                    if old is None or old['state'] not in ('blocked','interrupted','missed','cancelled') or (old['local'],old['cloud']) not in target_pairs:
                        raise ValueError('原重试记录已变化，请刷新')
                    c.execute('insert into jobs_archive select * from jobs where id=?',(ident,))
                    c.execute('delete from jobs where id=?',(ident,))
                # Persist every accepted file in bounded SQL blocks, atomically.
                # Queued rows are also the cleanup protection and restart ledger.
                for start in range(0,len(entries),WRITE_BATCH):
                    block=list(zip(ids[start:start+WRITE_BATCH],entries[start:start+WRITE_BATCH]))
                    c.executemany('insert into jobs values(?,?,?,?,?,?,?,?,?)', ((i,local,cloud,mode,'queued',0,0,'',now) for i,(local,cloud,mode) in block))
                    if auto_session:
                        c.executemany("insert into auto_release(job_id,session,state) values(?,?,?)",((i,auto_session,'pending_duplicate' if duplicate_only else 'pending') for i,(local,cloud,mode) in block if mode in ('rapid','upload')))
                c.commit()
            except BaseException:
                c.rollback()
                raise
        return ids

    def next_auto_release(self,session,operation,*,incremental=False,concurrent=False):
        # Legacy callers require idle transfers. The parallel dispatcher may
        # reserve independent verified sources while other files are active.
        with closing(self.db()) as c:
            c.execute('begin immediate')
            try:
                running=c.execute("select 1 from jobs where state in ('hashing','uploading','verifying') limit 1").fetchone()
                queued=c.execute("select 1 from jobs where state='queued' limit 1").fetchone()
                if (not concurrent and (running or (queued and not incremental))) or c.execute('select paused from queue_control where id=1').fetchone()[0]:
                    c.rollback();return []
                # Do not discard authorizations belonging to still-queued files.
                c.execute("""update auto_release set state='skipped',detail='迁移未成功或记录已取消'
                    where session=? and state='pending' and not exists(select 1 from jobs j where j.id=auto_release.job_id and j.state in ('queued','hashing','uploading','verifying','verified'))""",(session,))
                c.execute("""update auto_release set state='skipped',detail='未确认目标已有相同影片'
                    where session=? and state='pending_duplicate' and not exists(select 1 from jobs j where j.id=auto_release.job_id and j.state in ('queued','hashing','uploading','verifying'))""",(session,))
                # Another unfinished/retryable job may still need this source.
                # Hardlink aliases are separately rejected by the cleanup agent.
                conflict="""exists(select 1 from jobs other where (other.local=j.local or other.cloud=j.cloud) and other.id!=j.id
                    and other.state in ('queued','hashing','uploading','verifying','missed','blocked','interrupted'))"""
                ids=[x[0] for x in c.execute("""select a.job_id from auto_release a join jobs j on j.id=a.job_id
                    where a.session=? and a.state='pending' and j.state='verified' and not """+conflict+
                    " order by j.updated,j.id limit ?",(session,1 if incremental else 24))]
                if not queued and not running and not ids:
                    held=[x[0] for x in c.execute("""select a.job_id from auto_release a join jobs j on j.id=a.job_id
                        where a.session=? and a.state='pending' and j.state='verified' and """+conflict,(session,))]
                    for ident in held:
                        c.execute("update auto_release set state='blocked',detail='其他未完成任务仍需同一本地文件' where job_id=?",(ident,))
                        c.execute("update jobs set detail=detail||'；自动释放：其他未完成任务仍需同一本地文件' where id=? and state='verified'",(ident,))
                c.executemany("update auto_release set state='sent',operation=? where job_id=?",[(operation,x) for x in ids])
                c.commit();return ids
            except BaseException:
                c.rollback();raise

    def finish_auto_release(self,operation,rows,detail):
        result={x['id']:x for x in rows}
        with closing(self.db()) as c:
            c.execute('begin immediate')
            try:
                for a in c.execute("select job_id from auto_release where operation=? and state='sent'",(operation,)).fetchall():
                    ident=a[0];row=result.get(ident,{})
                    state=row.get('state','blocked')
                    if state not in ('released','isolated','cleanup_review','blocked','seed_protected'):state='blocked'
                    message=row.get('detail') or detail or '自动释放未确认，请手动检查'
                    c.execute("update auto_release set state=?,detail=? where job_id=?",(state,message,ident))
                    # Only a confirmed completed isolation manifest may produce released.
                    if state=='released':
                        c.execute("update jobs set state='released',detail=?,updated=? where id=? and state in ('verified','isolated','cleanup_review')",(message,time.time(),ident))
                    elif state in ('isolated','cleanup_review','seed_protected'):
                        c.execute("update jobs set state=?,detail=?,updated=? where id=? and state='verified'",(state,message,time.time(),ident))
                    else:
                        c.execute("update jobs set detail=detail||'；自动释放：'||? where id=? and state='verified'",(message,ident))
                c.commit()
            except BaseException:
                c.rollback();raise

    def cancel_auto_release(self,session):
        with closing(self.db()) as c:
            return c.execute("update auto_release set state='cancelled',detail='用户取消自动释放' where session=? and state in ('pending','pending_duplicate')",(session,)).rowcount

    def auto_summary(self,session):
        with closing(self.db()) as c:
            return {r[0]:r[1] for r in c.execute("select case when state='pending_duplicate' then 'pending' else state end as display_state,count(*) from auto_release where session=? group by display_state",(session,))}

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

    def interrupt_unfinished(self,ident):
        return self._interrupt_running((ident,))

    def reconcile_orphaned(self,owned):
        # Only call under the scheduler lock, with sole gateway ownership.
        # No time-based guessing: a slow hash remains active indefinitely.
        owned=set(owned)
        with closing(self.db()) as c:
            ids=[r[0] for r in c.execute("select id from jobs where state in ('hashing','uploading','verifying')") if r[0] not in owned]
        return self._interrupt_running(ids)

    def _interrupt_running(self,ids):
        if not ids:return 0
        detail='执行线程已退出，结果未确认；请重新核验或秒传，本地文件保留'
        with closing(self.db()) as c:
            c.execute('begin immediate')
            try:
                n=0
                for ident in ids:
                    changed=c.execute("update jobs set state='interrupted',detail=?,updated=? where id=? and state in ('hashing','uploading','verifying')",(detail,time.time(),ident)).rowcount
                    if changed:
                        n+=changed
                        c.execute("update auto_release set state='interrupted',detail='迁移未确认，不自动释放' where job_id=? and state in ('pending','pending_duplicate')",(ident,))
                c.commit();return n
            except BaseException:
                c.rollback();raise

    def verified_transfer(self, ident, size, detail, *, existing_duplicate=False):
        # Record the result and promote a duplicate-only deletion intent in
        # the same transaction. Revoked/expired intentions cannot be promoted.
        with closing(self.db()) as c:
            c.execute('begin immediate')
            try:
                n=c.execute("update jobs set state='verified',done=?,total=?,detail=?,updated=? where id=? and state='verifying'",(size,size,detail,time.time(),ident)).rowcount
                if n!=1:raise ValueError('任务状态已变化')
                c.execute("update auto_release set state=?,detail=? where job_id=? and state='pending_duplicate'",
                          ('pending' if existing_duplicate else 'skipped','云端已有相同影片，已核验，等待自动释放' if existing_duplicate else '非已有重复影片；保留本地',ident))
                c.commit()
            except BaseException:
                c.rollback();raise

    def verified_duplicate(self, ident, size, detail):
        # Manual duplicate choice overrides automatic deletion for this job.
        with closing(self.db()) as c:
            c.execute('begin immediate')
            try:
                n=c.execute("update jobs set state='verified',done=?,total=?,detail=?,updated=? where id=? and state='verifying'",(size,size,DUPLICATE_NOTICE+detail,time.time(),ident)).rowcount
                if n!=1:raise ValueError('任务状态已变化')
                c.execute("update auto_release set state='skipped',detail='云端已有相同文件，等待用户选择' where job_id=? and state in ('pending','pending_duplicate')",(ident,))
                c.commit()
            except BaseException:
                c.rollback();raise

    def keep_duplicate(self, ident):
        with closing(self.db()) as c:
            n=c.execute("update jobs set detail=?,updated=? where id=? and state='verified' and detail like ?",('云端已有相同文件；用户选择保留本地，未删除文件',time.time(),ident,DUPLICATE_NOTICE+'%')).rowcount
            if n!=1:raise ValueError('重复文件提示已变化，请刷新')

    def hash_lookup(self, key):
        with closing(self.db()) as c:
            row=c.execute('select sha1 from media_hash_cache where fp=?',(key,)).fetchone()
            return row['sha1'] if row else None

    def hash_save(self,key,digest):
        with closing(self.db()) as c:
            c.execute('insert or replace into media_hash_cache values(?,?,?)',(key,digest,time.time()))
            c.execute('delete from media_hash_cache where fp in (select fp from media_hash_cache order by updated desc limit -1 offset 20000)')

    def preid_lookup(self,key):
        with closing(self.db()) as c:
            row=c.execute('select sha1 from preid_cache where fp=?',(key,)).fetchone()
            return row['sha1'] if row else None

    def preid_save(self,key,digest):
        with closing(self.db()) as c:
            c.execute('insert or replace into preid_cache values(?,?,?)',(key,digest,time.time()))
            c.execute('delete from preid_cache where fp in (select fp from preid_cache order by updated desc limit -1 offset 20000)')

    def is_queued(self,ident):
        with closing(self.db()) as c:
            return c.execute("select 1 from jobs where id=? and state='queued'",(ident,)).fetchone() is not None

    def paused(self):
        with closing(self.db()) as c:
            return bool(c.execute('select paused from queue_control where id=1').fetchone()[0])

    def set_paused(self,paused):
        with closing(self.db()) as c:
            c.execute('update queue_control set paused=? where id=1',(int(paused),))

    def retry_rows(self,state):
        if state not in ('blocked','interrupted','cancelled','missed'):raise ValueError('请选择可重试的状态')
        with closing(self.db()) as c:
            # Only the newest attempt per target, never replay a superseded result.
            rows=c.execute("""select j.* from jobs j where j.state=?
                and not exists(select 1 from jobs n where n.cloud=j.cloud
                 and (n.updated>j.updated or (n.updated=j.updated and n.id>j.id)))
                and not exists(select 1 from jobs_archive n where n.cloud=j.cloud
                 and (n.updated>j.updated or (n.updated=j.updated and n.id>j.id)))
                order by j.updated,j.id""",(state,)).fetchall()
        return [dict(x) for x in rows]

    def active_migrations(self):
        with closing(self.db()) as c:
            return {r['cloud']:dict(r) for r in c.execute("select id,local,cloud from jobs where state in ('queued','hashing','uploading','verifying')")}

    def protected_migrations(self,base):
        """Only the latest target record with matching persisted verification."""
        with closing(self.db()) as c:
            rows=c.execute("""with history as (
                select id,local,cloud,state,updated from jobs
                union all select id,local,cloud,state,updated from jobs_archive
            ), ranked as (
                select *,row_number() over(partition by cloud order by updated desc,id desc) as rank
                from history
            )
            select j.id,j.local,j.cloud,e.local_path,e.cloud_path,e.local_fp,e.sha1
            from ranked j join evidence e on e.job_id=j.id
            where j.rank=1 and j.state='seed_protected' and e.cloud_base=? and e.local_path=j.local
            """,(base,)).fetchall()
        return {(row['local'],row['cloud']):dict(row) for row in rows}

    def failed_selection(self):
        # A snapshot of explicit record IDs, independent of pagination/search.
        with closing(self.db()) as c:
            rows=c.execute("select id from jobs where state in ('blocked','interrupted') order by updated,id").fetchall()
        return [row['id'] for row in rows]

    def selected_retry(self,ids,mode,*,failed_only=False):
        if not ids or (not failed_only and len(ids)>50) or len(set(ids))!=len(ids):raise ValueError('请选择不同任务')
        with closing(self.db()) as c:
            rows=[]
            c.execute('begin')
            for ident in ids:
                row=c.execute('select * from jobs where id=?',(ident,)).fetchone()
                if row is None or row['state'] not in ('missed','blocked','interrupted','cancelled','verified'):raise ValueError('任务状态已变化，请刷新')
                if row['state']=='verified' and mode!='verify':raise ValueError('已核验任务只允许重新核验')
                if failed_only and row['state'] not in ('blocked','interrupted'):raise ValueError('部分失败任务状态已变化，请刷新重新选择')
                newer=any(c.execute('select 1 from '+table+' where cloud=? and (updated>? or (updated=? and id>?)) limit 1',(row['cloud'],row['updated'],row['updated'],row['id'])).fetchone() for table in ('jobs','jobs_archive'))
                if newer:
                    if failed_only:continue
                    raise ValueError('存在更新的目标任务，请选择最新记录')
                rows.append(dict(row))
            c.commit()
            return rows

    def reconcile_cleanup(self,states):
        if not states:return
        # One transaction rather than a separate SQLite journal commit for
        # every manifest entry on each status request.
        with closing(self.db()) as c:
            c.execute('begin immediate')
            try:
                for ident,state in states.items():
                    if state=='released':
                        c.execute("update jobs set state='released',detail='已确认释放隔离文件',updated=? where id=? and state in ('verified','isolated','cleanup_review')",(time.time(),ident))
                    elif state=='seed_protected':
                        c.execute("update jobs set state='seed_protected',detail='已迁移·QB引用保护；本地文件保留，不影响做种',updated=? where id=? and state='verified'",(time.time(),ident))
                    elif state=='isolated':
                        c.execute("update jobs set state='isolated',detail='已隔离，尚未释放空间',updated=? where id=? and state in ('verified','cleanup_review')",(time.time(),ident))
                    elif state=='restored':
                        c.execute("update jobs set state='blocked',detail='已恢复到原目录，请重新核验',updated=? where id=? and state in ('isolated','cleanup_review','verified')",(time.time(),ident))
                    else:
                        c.execute("update jobs set state='cleanup_review',detail='清理状态需核对；请在隔离区处理',updated=? where id=? and state in ('verified','isolated')",(time.time(),ident))
                c.commit()
            except BaseException:
                c.rollback();raise

    def remove_records(self, *, ids=None, group=None):
        # UI deletion hides records, not media or upload checkpoints. A tombstone
        # remains in the archive to prevent accidental replay of older attempts.
        removable=('blocked','interrupted','missed','cancelled')
        groups={'failed':('blocked','interrupted'),'missed':('missed',),'history':('cancelled',)}
        if (ids is None)==(group is None):raise ValueError('请选择明确的删除范围')
        if ids is not None:
            if not ids or len(set(ids))!=len(ids):raise ValueError('请选择不同任务记录')
            if any(not isinstance(x,str) or len(x)!=24 or any(c not in '0123456789abcdef' for c in x) for x in ids):raise ValueError('任务编号无效')
            # Stay below SQLite's legacy parameter limit, but commit once.
            scopes=[('id in ('+','.join('?' for _ in ids[i:i+200])+')',tuple(ids[i:i+200])) for i in range(0,len(ids),200)]
        else:
            if group not in groups:raise ValueError('该分类不允许批量删除')
            params=groups[group];scopes=[('state in ('+','.join('?' for _ in params)+')',params)]
        with closing(self.db()) as c:
            c.execute('begin immediate')
            try:
                n=0
                for where,params in scopes:
                    rows=c.execute('select id,state from jobs where '+where,params).fetchall()
                    if ids is not None and len(rows)!=len(params):raise ValueError('部分任务已变化，请刷新')
                    if any(x['state'] not in removable for x in rows):raise ValueError('正在迁移、已核验或隔离记录不可删除')
                    if ids is not None and len(ids)>50 and any(x['state'] not in groups['failed'] for x in rows):raise ValueError('跨页大批量删除仅支持失败记录')
                    c.execute('insert into jobs_archive select * from jobs where '+where,params)
                    n+=c.execute('delete from jobs where '+where,params).rowcount
                c.commit();return n
            except BaseException:
                c.rollback();raise

    def clear_records(self,state):
        if state not in ('cancelled','blocked','interrupted','missed'):
            raise ValueError('只能归档非活动且未核验的记录')
        with closing(self.db()) as c:
            c.execute('begin immediate')
            try:
                # Preserve historical rows, journals and evidence; remove from the active list only.
                c.execute('insert into jobs_archive select * from jobs where state=?',(state,))
                n=c.execute('delete from jobs where state=?',(state,)).rowcount
                c.commit()
                return n
            except BaseException:
                c.rollback()
                raise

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
            groups={'working':ACTIVE,'failed':('blocked','interrupted'),'history':('released','cancelled','seed_protected')}
            states=groups.get(state,(state,)) if state else ()
            where=' where state in ('+','.join('?' for _ in states)+')' if states else ''
            params=states
            duplicates=c.execute("select count(*) from jobs where state='verified' and detail like ?",(DUPLICATE_NOTICE+'%',)).fetchone()[0]
            if state=='duplicates':
                where=" where state='verified' and detail like ?";params=(DUPLICATE_NOTICE+'%',);total=duplicates
            else:total=sum(counts.get(x,0) for x in states) if states else sum(counts.values())
            rows = [dict(r) for r in c.execute('select * from jobs'+where+' order by updated desc,id desc limit ? offset ?', (*params, limit, offset))]
            for row in rows:row['duplicate_notice']=row['state']=='verified' and row['detail'].startswith(DUPLICATE_NOTICE)
            c.commit()
        return {'rows': rows, 'total': total, 'counts': counts, 'limit': limit, 'offset': offset, 'duplicate_count':duplicates}
