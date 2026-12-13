"""Measure gateway HTTP response payloads, not NAS/WAN interface throughput."""
import sqlite3
import time
from contextlib import closing
from threading import Lock


class Traffic:
    def __init__(self, path):
        self.path = str(path)
        self.lock = Lock()
        with closing(self.db()) as c:
            c.execute('create table if not exists traffic(day text primary key, local_bytes integer not null, local_responses integer not null, redirects integer not null)')
            c.commit()

    def db(self):
        return sqlite3.connect(self.path, timeout=5)

    def record(self, size=0, local=0, redirects=0):
        day = time.strftime('%Y-%m-%d', time.gmtime())
        with self.lock, closing(self.db()) as c:
            c.execute('insert into traffic values(?,?,?,?) on conflict(day) do update set local_bytes=local_bytes+excluded.local_bytes,local_responses=local_responses+excluded.local_responses,redirects=redirects+excluded.redirects', (day,size,local,redirects))
            c.commit()

    def history(self):
        with self.lock, closing(self.db()) as c:
            c.row_factory = sqlite3.Row
            return [dict(r) for r in c.execute('select * from traffic order by day desc limit 30')]


class TrafficMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not (scope.get('path') == '/download' or scope.get('path','').startswith('/dav/')):
            return await self.app(scope, receive, send)
        size = status = 0
        method = scope.get('method')
        async def measure(message):
            nonlocal size, status
            await send(message)
            if message['type'] == 'http.response.start':
                status = message['status']
            elif message['type'] == 'http.response.body' and method == 'GET' and status in (200,206):
                size += len(message.get('body', b''))
        try:
            await self.app(scope, receive, measure)
        finally:
            if method == 'GET' and status in (200,206,302):
                # ASGI accepted payload, not confirmed delivery to the end client.
                from starlette.concurrency import run_in_threadpool
                try:
                    await run_in_threadpool(scope['app'].state.traffic.record, size, int(status in (200,206)), int(status == 302))
                except Exception:
                    import logging
                    logging.getLogger('gateway').warning('Traffic accounting failed')
