import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.gateway import app, OpenList
from app import settings


class SettingsTests(unittest.TestCase):
    def test_save_reload_and_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'media').mkdir()
            with patch.dict(os.environ,{'GATEWAY_PASSWORD':'test7','MEDIA_ROOT':str(root/'media'),'DB_PATH':str(root/'jobs.sqlite'),'OPENLIST_URL':'http://host.docker.internal:5244','OPENLIST_TOKEN':'secret-initial','UPLOAD_ENABLED':'false'}):
                auth=('admin','test7')
                with TestClient(app) as c:
                    self.assertEqual(c.get('/api/settings').status_code,401)
                    before=c.get('/api/settings',auth=auth).json()
                    self.assertTrue(before['values']['OPENLIST_TOKEN_SET'])
                    self.assertNotIn('secret-initial',str(before))
                    headers={'X-Gateway-Action':'1'}
                    self.assertEqual(c.put('/api/settings',auth=auth,json={'CLOUD_PREFIX':'/115/media'}).status_code,403)
                    self.assertEqual(c.put('/api/settings',auth=auth,headers=headers,json={'UPLOAD_ENABLED':'true'}).status_code,400)
                    self.assertEqual(c.put('/api/settings',auth=auth,headers=headers,json={'OPENLIST_URL':'http://different:5244'}).status_code,400)
                    result=c.put('/api/settings',auth=auth,headers=headers,json={'CLOUD_PREFIX':'/115/media','OPENLIST_TOKEN':'new-secret'})
                    self.assertEqual(result.status_code,200)
                    self.assertNotIn('new-secret',result.text)
                    self.assertEqual(app.state.g.prefix,'/115/media')
                    self.assertEqual(app.state.g.ol.token,'new-secret')
                    self.assertEqual((root/'service-settings.json').stat().st_mode & 0o777,0o600)
                    with patch.object(OpenList,'listing',return_value={'content':[],'total':0}) as listing:
                        self.assertEqual(c.get('/api/diagnostics/cloud',auth=auth).status_code,200)
                        listing.assert_called_once_with('/115/media',1)
                with TestClient(app) as c:
                    self.assertEqual(c.get('/api/settings',auth=auth).json()['values']['CLOUD_PREFIX'],'/115/media')
                    self.assertEqual(app.state.g.ol.token,'new-secret')
                    self.assertFalse(app.state.g.allow_upload)
