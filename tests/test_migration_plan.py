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

    def test_large_plan_no_truncation_and_progress(self):
        for i in range(5200): (self.root/'TV'/'Show'/(str(i)+'.mkv')).touch()
        updates=[]
        result=build_plan(self.g,PlanRequest(sources=['TV/Show'],destination='Films'),lambda *x:updates.append(x))
        self.assertEqual(result['count'],5201)
        self.assertEqual(len(result['rows']),5201)
        self.assertGreater(len(updates),10)
        self.assertEqual(updates[-1][1],5201)

    def test_skip_exact_active_target_but_reject_other_source(self):
        from app.job_store import JobStore
        from app.evidence import Evidence
        self.g.store=store=JobStore(self.root/'jobs.sqlite');self.g.allow_upload=True
        Evidence(self.root/'jobs.sqlite')
        store.add('TV/Show/ep.mkv','Films/Show/ep.mkv','upload')
        result=self.plan(['TV/Show'],mode='upload')
        self.assertEqual(result['count'],0);self.assertEqual(result['active_skipped'],1)
        self.assertEqual(self.plan(['TV/Show'],mode='verify')['count'],1)
        store.add('other.mkv','Other/Show/ep.mkv','upload')
        with self.assertRaisesRegex(ValueError,'另一迁移'):self.plan(['TV/Show'],dest='Other',mode='upload')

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

    def test_seed_protected_skip_requires_exact_identity_path_and_fingerprint(self):
        from app.job_store import JobStore
        from app.evidence import Evidence
        from app.gateway import fingerprint
        p=self.root/'TV/Show/ep.mkv'
        db=self.root/'jobs.sqlite'
        store=JobStore(db);evidence=Evidence(db)
        self.g.store=store;self.g.allow_upload=True
        ident=store.add('TV/Show/ep.mkv','Films/Show/ep.mkv','upload')
        store.claim(ident);store.update(ident,'verified')
        evidence.record(ident,'TV/Show/ep.mkv','/115/Films/Show/ep.mkv',self.g.ol.base,fingerprint(p),'a'*40)
        store.reconcile_cleanup({ident:'seed_protected'})
        skipped=self.plan(['TV/Show'],mode='upload')
        self.assertEqual(skipped['count'],0)
        self.assertEqual(skipped['seed_skipped'],1)
        self.assertEqual(skipped['revision'],self.plan(['TV/Show'],mode='upload')['revision'])
        self.assertEqual(self.plan(['TV/Show'],mode='verify')['count'],1)
        self.assertEqual(self.plan(['TV/Show'],dest='Other',mode='upload')['count'],1)
        self.assertEqual(self.plan(['TV/Show/ep.mkv'],mode='upload')['count'],1)
        (self.root/'TV/Show/new.mkv').write_bytes(b'new')
        mixed=self.plan(['TV/Show'],mode='upload')
        self.assertEqual(mixed['seed_skipped'],1)
        self.assertEqual([x['local'] for x in mixed['rows']],['TV/Show/new.mkv'])
        self.g.ol.base='115-native://another/0'
        self.assertEqual(self.plan(['TV/Show'],mode='upload')['count'],2)
        self.g.ol.base='http://openlist:5244'
        p.write_bytes(b'changed')
        self.assertEqual(self.plan(['TV/Show'],mode='upload')['count'],2)

    def test_bulk_sources_skip_only_exact_verified_seed_targets(self):
        from app.job_store import JobStore
        from app.evidence import Evidence
        from app.gateway import fingerprint
        self.g.allow_upload=True
        db=self.root/'jobs.sqlite';self.g.store=store=JobStore(db)
        evidence=Evidence(db)
        choices=[]
        for i in range(61):
            directory=self.root/'TV'/('Film%02d'%i);directory.mkdir()
            f=directory/'movie.mkv';f.write_bytes(b'abc')
            source=directory.relative_to(self.root).as_posix();choices.append(source)
            if i<30:
                local=source+'/movie.mkv';cloud='Films/'+directory.name+'/movie.mkv'
                j=store.add(local,cloud,'upload');store.claim(j);store.update(j,'verified')
                evidence.record(j,local,'/115/'+cloud,self.g.ol.base,fingerprint(f),'a'*40)
                store.reconcile_cleanup({j:'seed_protected'})
        plan=self.plan(choices,mode='upload')
        self.assertEqual(plan['count'],31)
        self.assertEqual(plan['seed_skipped'],30)
        self.assertEqual(len(store.rows()),30)
        single=self.plan(['TV/Film00/movie.mkv'],dest='Films/Film00',mode='upload')
        self.assertEqual(single['count'],0);self.assertEqual(single['seed_skipped'],1)
        self.assertEqual(self.plan(choices,mode='verify')['count'],61)
        self.assertEqual(self.plan(choices,dest='Other',mode='upload')['count'],61)

    def test_newer_failed_target_does_not_reuse_old_seed_record(self):
        from app.job_store import JobStore
        from app.evidence import Evidence
        from app.gateway import fingerprint
        db=self.root/'jobs.sqlite';self.g.store=store=JobStore(db);self.g.allow_upload=True
        p=self.root/'TV/Show/ep.mkv';local='TV/Show/ep.mkv';cloud='Films/Show/ep.mkv'
        old=store.add(local,cloud,'upload');store.claim(old);store.update(old,'verified')
        Evidence(db).record(old,local,'/115/'+cloud,self.g.ol.base,fingerprint(p),'a'*40)
        store.reconcile_cleanup({old:'seed_protected'})
        self.assertEqual(self.plan(['TV/Show'],mode='upload')['seed_skipped'],1)
        newer=store.add(local,cloud,'verify');store.claim(newer);store.update(newer,'blocked')
        self.assertEqual(self.plan(['TV/Show'],mode='upload')['seed_skipped'],0)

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
            g = SimpleNamespace(root=root, prefix='/115', ol=SimpleNamespace(base='http://openlist:5244', listing=lambda p,n: {'content':None, 'total':0}), allow_upload=False, submit=lambda jobs,**kwargs: sent.extend(jobs) or ['id'])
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
                data.pop('revision')
                ticket=c.post('/api/migration/plan/start',headers=headers,json=data)
                self.assertEqual(ticket.status_code,202)
                url='/api/migration/work/'+ticket.json()['id']
                self.assertEqual(c.get(url).status_code,401)
                status=c.get(url,headers=headers).json()
                self.assertEqual(status['state'],'complete')
                data['revision']=status['result']['revision']
                ticket=c.post('/api/migration/submit/start',headers=headers,json=data)
                self.assertEqual(ticket.status_code,202)
                status=c.get('/api/migration/work/'+ticket.json()['id'],headers=headers).json()
                self.assertEqual(status['state'],'complete')
                self.assertEqual(status['result']['ids'],['id'])
                self.assertEqual(len(sent),2)


if __name__ == '__main__': unittest.main()
