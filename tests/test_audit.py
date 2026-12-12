import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.audit import inspect_links, inspect_strm, cloud_diagnostic
from app.gateway import app, OpenList


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'media'
        self.root.mkdir()
        self.p = self.root / 'a.mkv'
        self.p.write_bytes(b'abc')
        self.strm = self.root / 'a.strm'
        self.base = 'https://files.example/d/115/'

    def tearDown(self):
        self.tmp.cleanup()

    def test_inode_scan(self):
        os.link(self.p, self.root / 'b.mkv')
        d = inspect_links(self.root, self.p)
        self.assertEqual(d['paths'], ['a.mkv', 'b.mkv'])
        self.assertTrue(d['all_links_located'])
        os.link(self.p, self.root.parent / 'outside.mkv')
        self.assertFalse(inspect_links(self.root, self.p)['all_links_located'])
        self.assertTrue(inspect_links(self.root, self.p, limit=1)['scan_truncated'])

    def test_strm_matching(self):
        self.strm.write_text(self.base + '%E7%94%B5%E5%BD%B1/a.mkv?sign=secret\n')
        result = inspect_strm(self.root, 'a.strm', '电影/a.mkv', self.base)
        self.assertEqual(result['state'], 'path_matched')
        self.assertNotIn('secret', str(result))
        self.assertEqual(inspect_strm(self.root, 'a.strm', '电影/b.mkv', self.base)['state'], 'unmatched')
        for url in [self.base+'电影%2Fa.mkv', self.base+'电影/a.mkv?pickcode=x', self.base+'电影/a.mkv?sign=x&sign=y', 'https://files.example.evil/d/115/电影/a.mkv', self.base+'电影/a.mkv\nhttps://example.org']:
            self.strm.write_text(url)
            self.assertEqual(inspect_strm(self.root, 'a.strm', '电影/a.mkv', self.base)['state'], 'unmatched')

    def test_strm_oversize_and_unconfigured(self):
        self.strm.write_bytes(b'x'*16385)
        with self.assertRaises(ValueError): inspect_strm(self.root, 'a.strm', 'a.mkv', self.base)
        self.assertEqual(inspect_strm(self.root, 'a.strm', 'a.mkv', '')['state'], 'unconfigured')

    def test_cloud_metadata_only(self):
        from types import SimpleNamespace
        ol = OpenList('http://openlist:5244', 'secret', '', ('cloud.example',))
        g = SimpleNamespace(prefix='/115', ol=ol)
        with patch.object(ol,'listing',return_value={'total':1,'content':[{}]}):
            self.assertEqual(cloud_diagnostic(g,'')['state'],'listing_ok')
        with patch.object(ol,'get',return_value={'raw_url':'https://cloud.example/a?sign=secret','size':3}) as get:
            result = cloud_diagnostic(g,'a.mkv')
            self.assertEqual(result['route'],'cloud_candidate')
            self.assertNotIn('secret',str(result))
            self.assertEqual(get.call_count,1)

    def test_endpoints_read_only_and_auth(self):
        with patch.dict(os.environ,{'GATEWAY_PASSWORD':'long-test-password','GATEWAY_USERNAME':'admin','MEDIA_ROOT':str(self.root),'DB_PATH':str(self.root.parent/'db.sqlite'),'STRM_URL_PREFIX':self.base}):
            with TestClient(app) as c:
                auth=('admin','long-test-password')
                self.strm.write_text(self.base+'a.mkv')
                self.assertEqual(c.get('/api/diagnostics/links?path=a.mkv').status_code,401)
                self.assertTrue(c.get('/api/diagnostics/links?path=a.mkv',auth=auth).json()['all_links_located'])
                self.assertEqual(c.get('/api/diagnostics/strm?strm=a.strm&cloud=a.mkv',auth=auth).json()['state'],'path_matched')
                self.assertFalse(c.get('/api/cleanup-preview?path=a.mkv',auth=auth).json()['can_delete'])
                self.assertTrue(self.p.exists())
