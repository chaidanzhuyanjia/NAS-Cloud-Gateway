import tempfile
import unittest
from pathlib import Path
from fastapi import FastAPI
from fastapi.responses import Response, RedirectResponse
from fastapi.testclient import TestClient
from app.traffic import Traffic, TrafficMiddleware

class TrafficTests(unittest.TestCase):
    def test_payload_and_redirect_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'traffic.db'
            app = FastAPI()
            app.state.traffic = Traffic(path)
            app.add_middleware(TrafficMiddleware)
            @app.api_route('/download', methods=['GET','HEAD'])
            def download(mode: str='local'):
                if mode=='redirect': return RedirectResponse('https://example.org',302)
                if mode=='error': return Response('error',status_code=400)
                return Response(b'abc',status_code=206)
            @app.get('/other')
            def other(): return Response(b'not measured')
            with TestClient(app,follow_redirects=False) as c:
                c.get('/download'); c.head('/download'); c.get('/other'); c.get('/download?mode=error'); c.get('/download?mode=redirect')
            row=Traffic(path).history()[0]
            self.assertEqual((row['local_bytes'],row['local_responses'],row['redirects']),(3,1,1))

    def test_accumulate(self):
        with tempfile.TemporaryDirectory() as tmp:
            t=Traffic(Path(tmp)/'traffic.db')
            t.record(100,1,0); t.record(20,1,0); t.record(0,0,1)
            r=t.history()[0]
            self.assertEqual((r['local_bytes'],r['local_responses'],r['redirects']),(120,2,1))
