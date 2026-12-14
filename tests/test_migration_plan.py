import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from app.migration_plan import PlanRequest, build_plan, mount_status


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root/'TV'/'Show').mkdir(parents=True)
        (self.root/'TV'/'Show'/'ep.mkv').write_bytes(b'123')
        (self.root/'TV'/'Show'/'@eaDir').mkdir()
        (self.root/'TV'/'Show'/'@eaDir'/'meta').write_bytes(b'ignored')
        self.g = SimpleNamespace(root=self.root, prefix='/115', ol=SimpleNamespace(base='http://openlist:5244'), allow_upload=False)

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self, sources, dest='Films', mode='verify'):
        return build_plan(self.g, PlanRequest(sources=sources, destination=dest, mode=mode))

    def test_directory_and_revision(self):
        p = self.plan(['TV/Show'])
        self.assertEqual(p['rows'], [{'local':'TV/Show/ep.mkv','cloud':'Films/Show/ep.mkv','size':3}])
        self.assertEqual(p['logical_bytes'], 3)
        self.assertEqual(p['skipped'], 1)
        self.assertEqual(p['revision'], self.plan(['TV/Show'])['revision'])
        (self.root/'TV'/'Show'/'ep.mkv').write_bytes(b'1234')
        self.assertNotEqual(p['revision'], self.plan(['TV/Show'])['revision'])

    def test_collision_overlap_and_path(self):
        (self.root/'movies').mkdir()
        (self.root/'movies'/'ep.mkv').write_bytes(b'abc')
        for paths in [['TV/Show/ep.mkv','movies/ep.mkv'], ['TV/Show','TV/Show/ep.mkv'], ['../escape'], ['']]:
            with self.assertRaises(ValueError): self.plan(paths)
        with self.assertRaises(ValueError): self.plan(['TV/Show'], '../bad')

    def test_upload_disabled_and_symlink(self):
        with self.assertRaises(ValueError): self.plan(['TV/Show'], mode='upload')
        (self.root/'TV'/'Show'/'outside').symlink_to(self.root.parent)
        self.assertEqual(self.plan(['TV/Show'])['skipped'], 2)
        with self.assertRaises(ValueError): self.plan(['TV/Show/outside'])

    def test_queue_capacity_no_truncation(self):
        for i in range(100): (self.root/'TV'/'Show'/(str(i)+'.mkv')).touch()
        from unittest.mock import patch
        with patch('app.migration_plan.MAX_JOBS',100):
            with self.assertRaisesRegex(ValueError, '100'): self.plan(['TV/Show'])

    def test_media_filter(self):
        (self.root/'TV'/'Show'/'poster.jpg').write_bytes(b'jpg')
        (self.root/'TV'/'Show'/'ep.srt').write_bytes(b'sub')
        self.assertEqual(self.plan(['TV/Show'])['count'],1)
        p=build_plan(self.g,PlanRequest(sources=['TV/Show'],destination='Films',include_extras=True))
        self.assertEqual(p['count'],3)
        self.assertNotEqual(p['revision'],self.plan(['TV/Show'])['revision'])
        prompt=build_plan(self.g,PlanRequest(sources=['TV/Show'],destination='Films',prompt_duplicate=True))
        self.assertTrue(prompt['prompt_duplicate'])
        self.assertNotEqual(prompt['revision'],self.plan(['TV/Show'])['revision'])
        with self.assertRaises(ValueError):build_plan(self.g,PlanRequest(sources=['TV/Show'],destination='Films',mode='verify',auto_duplicate=True))

    def test_mount_readability(self):
        self.assertEqual(mount_status(self.root)[0]['name'], 'TV')
        self.assertTrue(mount_status(self.root)[0]['readable'])


class EndpointTests(unittest.TestCase):
    def test_preview_submit_and_stale_revision(self):
        import threading
        from fastapi import FastAPI, HTTPException, Header
        from fastapi.responses import JSONResponse
        from fastapi.testclient import TestClient
        from app.migration_plan import install
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'a.mkv').write_bytes(b'abc')
            sent = []
            g = SimpleNamespace(root=root, prefix='/115', ol=SimpleNamespace(base='http://openlist:5244', listing=lambda p,n: {'content':None, 'total':0}), allow_upload=False, submit=lambda jobs: sent.extend(jobs) or ['id'])
            app = FastAPI()
            app.state.g = g
            app.state.config_lock = threading.Lock()
            def auth(x_auth: str = Header(default='')):
                if x_auth != 'ok': raise HTTPException(401)
            def mutation(x_gateway_action: str = Header(default='')):
                if x_gateway_action != '1': raise HTTPException(403)
            @app.exception_handler(ValueError)
            async def value_error(req, exc): return JSONResponse({'detail':str(exc)},400)
            install(app, auth, mutation)
            with TestClient(app) as c:
                data = {'sources':['a.mkv'], 'destination':'movies'}
                self.assertEqual(c.post('/api/migration/plan',json=data).status_code,401)
                self.assertEqual(c.post('/api/migration/plan',headers={'X-Auth':'ok'},json=data).status_code,403)
                headers={'X-Auth':'ok','X-Gateway-Action':'1'}
                r=c.post('/api/migration/plan',headers=headers,json=data)
                self.assertEqual(r.status_code,200)
                self.assertFalse(sent)
                data['revision']=r.json()['revision']
                self.assertEqual(c.post('/api/migration/submit',headers=headers,json=data).status_code,202)
                self.assertEqual(sent[0].cloud,'movies/a.mkv')
                (root/'a.mkv').write_bytes(b'changed')
                self.assertEqual(c.post('/api/migration/submit',headers=headers,json=data).status_code,409)
                self.assertEqual(len(sent),1)


if __name__ == '__main__': unittest.main()
