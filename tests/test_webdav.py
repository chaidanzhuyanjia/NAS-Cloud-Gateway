import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.gateway import app, OpenList

class WebDAVTests(unittest.TestCase):
    def test_local_tree_and_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); media=root/'media';media.mkdir();(media/'TV').mkdir();(media/'TV'/'电影 & a.mkv').write_bytes(b'abcdef')
            with patch.dict(os.environ,{'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'test7','MEDIA_ROOT':str(media),'DB_PATH':str(root/'jobs.db')}),TestClient(app) as c:
                a=('admin','test7'); h={'Depth':'1'}
                self.assertEqual(c.request('PROPFIND','/dav/',headers=h).status_code,401)
                r=c.request('PROPFIND','/dav/',auth=a,headers=h);self.assertEqual(r.status_code,207);self.assertIn('/dav/local/',r.text);self.assertIn('/dav/cloud/',r.text)
                r=c.request('PROPFIND','/dav/local/TV/',auth=a,headers=h);self.assertIn('%E7%94%B5%E5%BD%B1%20%26%20a.mkv',r.text);self.assertIn('电影 &amp; a.mkv',r.text)
                self.assertEqual(c.request('PROPFIND','/dav/local/',auth=a,headers={'Depth':'infinity'}).status_code,403)
                r=c.get('/dav/local/TV/电影%20%26%20a.mkv',auth=a,headers={'Range':'bytes=1-3'}); self.assertEqual((r.status_code,r.content),(206,b'bcd'))
                self.assertEqual(c.put('/dav/local/TV/a',auth=a,content=b'x').status_code,405)
                self.assertEqual(c.delete('/dav/local/TV/电影%20%26%20a.mkv',auth=a).status_code,405)
                self.assertEqual(c.get('/api/traffic',auth=a).json()['days'][0]['local_bytes'],3)
    def test_cloud_listing_and_redirect(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/'media').mkdir()
            with patch.dict(os.environ,{'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'test7','MEDIA_ROOT':str(p/'media'),'DB_PATH':str(p/'jobs.db'),'CLOUD_PREFIX':'/115'}),TestClient(app,follow_redirects=False) as c:
                a=('admin','test7')
                with patch.object(OpenList,'listing',return_value={'total':1,'content':[{'name':'a.mkv','is_dir':False,'size':3}]}) as listing:
                    r=c.request('PROPFIND','/dav/cloud/',auth=a,headers={'Depth':'1'});self.assertEqual(r.status_code,207);self.assertIn('/dav/cloud/a.mkv',r.text);listing.assert_called_once_with('/115',1)
                with patch.object(OpenList,'link',return_value=('https://cloud.example/a?sign=x','cloud_candidate')) as link:
                    r=c.get('/dav/cloud/a.mkv',auth=a);self.assertEqual(r.status_code,302);link.assert_called_once_with('/115/a.mkv')
                self.assertEqual(c.get('/api/traffic',auth=a).json()['days'][0]['redirects'],1)
