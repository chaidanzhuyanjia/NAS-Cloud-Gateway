import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import httpx
from app.playback import observe
from app.gateway import qb_guard


class PlaybackTests(unittest.TestCase):
    def test_matching_session_advances_and_other_source_does_not(self):
        cfg={'EMBY_API_URL':'http://emby:8096/emby','EMBY_API_KEY':'test-key','EMBY_STRM_PATH_PREFIX':'/media/STRM','STRM_SCAN_DIR':'STRM'}
        g=SimpleNamespace(settings=cfg)
        for same in (True,False):
            calls=[]
            def handler(r):
                self.assertEqual(r.headers['x-emby-token'],'test-key')
                self.assertEqual(r.url.path,'/emby/Sessions')
                calls.append(1)
                return httpx.Response(200,json=[{'Id':'s','NowPlayingItem':{'Id':'i','Path':'/media/STRM/a.strm'},'PlayState':{'IsPaused':False,'PositionTicks':len(calls)*100,'MediaSourceId':'m' if same or len(calls)==1 else 'other','PlayMethod':'DirectPlay'}}])
            with patch('app.cleanup_review.associate',return_value={'matches':['STRM/a.strm']}):
                d=observe(g,'a',httpx.MockTransport(handler),lambda _:None)
            self.assertEqual(d['state'],'progress_observed' if same else 'not_observed');self.assertEqual(len(calls),2);self.assertNotIn('test-key',str(d))

    def test_qb_checks_other_hardlink_even_when_paused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'a.mkv';p.write_bytes(b'x');os.link(p,root/'b.mkv')
            cfg={'QB_URL':'http://qb:8080','QB_PATH_PREFIX':'/downloads','QB_MOUNT_PREFIX':tmp,'QB_USERNAME':'u','QB_PASSWORD':'p'}
            def handler(r):
                if r.url.path.endswith('/login'):return httpx.Response(200,text='Ok.')
                if r.url.path.endswith('/info'):return httpx.Response(200,json=[{'hash':'h','save_path':'/downloads','content_path':'/downloads/b.mkv','state':'pausedUP'}])
                return httpx.Response(200,json=[{'name':'b.mkv'}])
            client=httpx.Client(transport=httpx.MockTransport(handler))
            with patch('app.gateway.httpx.Client',return_value=client):
                self.assertIn('仍引用该文件',qb_guard(p,cfg))
