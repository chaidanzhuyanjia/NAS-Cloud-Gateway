import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from app.cleanup_review import find_strm, review


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)/'media'
        self.root.mkdir(); (self.root/'STRM'/'TV').mkdir(parents=True)
        self.prefix='https://files.example/d/115/'
        self.p=self.root/'file.mkv'; self.p.write_bytes(b'a'*8192)
    def tearDown(self): self.tmp.cleanup()
    def test_exact_match_and_no_secret(self):
        d=self.root/'STRM'/'TV'
        (d/'renamed.strm').write_text(self.prefix+'TV/%E7%94%B5%E5%BD%B1.mkv?sign=private')
        (d/'电影.strm').write_text(self.prefix+'Other/%E7%94%B5%E5%BD%B1.mkv')
        (d/'other.strm').write_text('https://evil.example/d/115/TV/电影.mkv')
        (d/'link.strm').symlink_to(d/'renamed.strm')
        r=find_strm(self.root,'TV/电影.mkv',self.prefix)
        self.assertEqual(r['matches'],['STRM/TV/renamed.strm']); self.assertTrue(r['complete']); self.assertNotIn('private',str(r))
    def test_incomplete_and_unknown(self):
        (self.root/'STRM'/'TV'/'bad.strm').write_bytes(b'x'*17000)
        self.assertFalse(find_strm(self.root,'a',self.prefix,limit=1)['complete'])
        self.assertFalse(find_strm(self.root,'a',self.prefix)['complete'])
        self.assertEqual(find_strm(self.root,'a','')['state'],'unconfigured')
        with self.assertRaises(ValueError): find_strm(self.root,'a',self.prefix,'../outside')
    def test_hardlink_estimate_never_claims_release(self):
        g=SimpleNamespace(root=self.root,settings={'STRM_URL_PREFIX':self.prefix})
        os.link(self.p,self.root/'other.mkv')
        with patch('app.gateway.qb_guard',return_value='test'):
            r=review(g,'file.mkv','file.mkv'); self.assertTrue(r['links']['all_links_located']); self.assertGreater(r['potential_bytes'],0); self.assertIsNone(r['released_bytes']); self.assertFalse(r['can_delete'])
            os.link(self.p,self.root.parent/'outside.mkv')
            r=review(g,'file.mkv','file.mkv'); self.assertFalse(r['links']['all_links_located']); self.assertEqual(r['potential_bytes'],0); self.assertFalse(r['can_delete'])
