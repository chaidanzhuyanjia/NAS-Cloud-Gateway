import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.gateway import app
from app.account import basic_credentials

class AccountTests(unittest.TestCase):
    def test_change_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'media').mkdir()
            with patch.dict(os.environ,{'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'old','MEDIA_ROOT':str(root/'media'),'DB_PATH':str(root/'jobs.db')}):
                with TestClient(app) as c:
                    auth=('admin','old'); payload={'username':'mine','password':'7'}
                    self.assertEqual(c.get('/api/account').status_code,401)
                    self.assertEqual(c.put('/api/account',auth=auth,json=payload).status_code,403)
                    self.assertEqual(c.put('/api/account',auth=auth,headers={'X-Gateway-Action':'1'},json=payload).status_code,200)
                    self.assertEqual(c.get('/api/account',auth=auth).status_code,401)
                    self.assertEqual(c.get('/api/account',auth=('mine','7')).json(),{'username':'mine'})
                    path=root/'account.json'; self.assertEqual(path.stat().st_mode & 0o777,0o600)
                    self.assertNotIn('password',path.read_text()); self.assertNotIn('"7"',path.read_text())
                with TestClient(app) as c:
                    self.assertEqual(c.get('/api/account',auth=('admin','old')).status_code,401)
                    self.assertEqual(c.get('/api/account',auth=('mine','7')).status_code,200)
    def test_basic_utf8_and_colon(self):
        import base64
        raw='用户:密码:7'.encode('utf-8')
        self.assertEqual(basic_credentials('Basic '+base64.b64encode(raw).decode()),('用户','密码:7'))
        for h in ('','Basic invalid','Bearer x'):
            self.assertEqual(basic_credentials(h),('',''))

    def test_strm_directory_visual_setting_migrates_legacy(self):
        from app import settings
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); media=root/'media'; media.mkdir(); (media/'STRM2').mkdir()
            with patch.dict(os.environ,{'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'old','MEDIA_ROOT':str(media),'DB_PATH':str(root/'jobs.db')}):
                p=root/'service-settings.json'; old=settings.load(p); old.pop('STRM_SCAN_DIR'); settings.save(p,old)
                with TestClient(app) as c:
                    auth=('admin','old'); h={'X-Gateway-Action':'1'}
                    self.assertEqual(c.get('/api/settings',auth=auth).json()['values']['STRM_SCAN_DIR'],'STRM')
                    for value in ('../outside','/absolute','missing'):
                        self.assertEqual(c.put('/api/settings',auth=auth,headers=h,json={'STRM_SCAN_DIR':value}).status_code,400)
                    # Network-isolated regression: simulate the current native
                    # cloud root validation, not a real unauthenticated 115 call.
                    with patch('app.direct115.NativeCloud.listing',return_value={'total':0,'content':[]}) as listing:
                        self.assertEqual(c.put('/api/settings',auth=auth,headers=h,json={'STRM_SCAN_DIR':'STRM2'}).status_code,200)
                        listing.assert_called_once()
                self.assertEqual(settings.load(p)['STRM_SCAN_DIR'],'STRM2')

    def test_settings_snapshot_available_without_cloud_or_cleanup(self):
        from app import settings
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);p=root/'service-settings.json'
            with patch.dict(os.environ,{'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'old','MEDIA_ROOT':t,'DB_PATH':str(root/'jobs.db')}):
                values=settings.load(p)
                values.update(QB_URL='http://example.test:8085',QB_USERNAME='qb',QB_PASSWORD='private',CLOUD_HOSTS='cdn.example.test')
                settings.save(p,values)
                with TestClient(app) as a,patch('app.gateway.cloud_identity',side_effect=AssertionError('network forbidden')),patch('app.gateway.Gateway.upload_enabled',side_effect=AssertionError('network forbidden')),patch('app.web_cleanup.call',side_effect=AssertionError('socket forbidden')):
                    h={'X-Gateway-Browser':'1','X-Gateway-Action':'1'}
                    self.assertEqual(a.get('/api/settings/snapshot',headers=h).status_code,401)
                    for _ in range(2):
                        a.cookies.clear()
                        self.assertEqual(a.post('/api/login',headers=h,json={'username':'admin','password':'old'}).status_code,200)
                        d=a.get('/api/settings/snapshot',headers=h).json()
                        self.assertEqual(d['values']['QB_URL'],'http://example.test:8085')
                        self.assertEqual(d['values']['CLOUD_HOSTS'],'cdn.example.test')
                        self.assertTrue(d['values']['QB_PASSWORD_SET'])
                        self.assertNotIn('QB_PASSWORD',d['values'])
                        self.assertEqual(d['username'],'admin')
                        self.assertIn('egress',d)
