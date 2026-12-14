import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app import settings
from app.direct115 import rate_bytes, configured_rate, LimitedReader
from app.native_upload_limit import install
import threading

class UploadSwitchTests(unittest.TestCase):
    def test_rate_scales_and_old_settings_default(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'settings.json'
            settings.save(p,{'UPLOAD_RATE_KBPS':'3000'})
            values=settings.load(p)
            self.assertEqual(values['UPLOAD_LIMIT_ENABLED'],'true')
            self.assertEqual(configured_rate(values),3*112*1024)
        self.assertEqual(rate_bytes(1000),112*1024)
        self.assertEqual(rate_bytes(5000),5*112*1024)
        self.assertIsNone(rate_bytes(1000,False))
    def test_off_has_no_pacing_delay(self):
        delays=[]
        r=LimitedReader(io.BytesIO(b'abc'),3,None,lambda n:None,sleep=delays.append)
        self.assertEqual(r.read(3),b'abc')
        self.assertEqual(delays,[])
    def test_independent_persistence(self):
        with tempfile.TemporaryDirectory() as t:
            path=Path(t)/'settings.json'
            a=FastAPI()
            cloud=object()
            a.state.g=SimpleNamespace(settings=settings.DEFAULTS.copy(),allow_upload=True,ol=cloud)
            a.state.config_lock=threading.Lock();a.state.settings_path=path
            install(a,lambda:None,lambda:None)
            with TestClient(a) as c:
                self.assertTrue(c.get('/api/egress').json()['enabled'])
                self.assertEqual(c.put('/api/egress',json={'enabled':False,'rate_kbps':2500}).status_code,200)
                self.assertFalse(c.get('/api/egress').json()['enabled'])
                self.assertEqual(settings.load(path)['UPLOAD_RATE_KBPS'],'2500')
                self.assertEqual(settings.load(path)['UPLOAD_LIMIT_ENABLED'],'false')
                self.assertIs(a.state.g.ol,cloud)
                self.assertEqual(c.put('/api/egress',json={'enabled':True,'rate_kbps':0}).status_code,422)
                self.assertEqual(c.put('/api/egress',json={'enabled':True,'rate_kbps':5000,'allow_upload':False}).json()['rate_kib'],560)
                self.assertFalse(a.state.g.allow_upload)
                self.assertEqual(settings.load(path)['UPLOAD_ALLOWED'],'false')
