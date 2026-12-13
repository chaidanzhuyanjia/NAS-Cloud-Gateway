import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs
import httpx
from app.native115 import Native115
from app.pan_tokens import Tokens, REFRESH_URL


class TokenTests(unittest.TestCase):
    def test_rotation_persistence_and_read_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'tokens.json'; calls=[]
            def handler(r):
                calls.append(str(r.url))
                if str(r.url)==REFRESH_URL:
                    self.assertEqual(parse_qs(r.content.decode()),{'refresh_token':['r1']})
                    return httpx.Response(200,json={'code':0,'data':{'access_token':'a2','refresh_token':'r2','expires_in':3600}})
                if r.headers['Authorization']=='Bearer a1':return httpx.Response(200,json={'state':False,'code':401010})
                self.assertEqual(r.headers['Authorization'],'Bearer a2');return httpx.Response(200,json={'state':True})
            t=httpx.MockTransport(handler)
            n=Native115('a1','0',t,Tokens(path),'r1');n.request('GET','/open/user/info')
            Native115('a1','0',t,Tokens(path),'r1').request('GET','/open/user/info')
            self.assertEqual(calls.count(REFRESH_URL),1);self.assertEqual(path.stat().st_mode & 0o777,0o600)
    def test_uncertain_refresh_never_repeated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'tokens.json'; calls=[]
            def handler(r):calls.append(str(r.url));raise httpx.ReadTimeout('secret')
            t=httpx.MockTransport(handler)
            for _ in range(2):
                with self.assertRaisesRegex(ValueError,'重新授权'):Tokens(path).access('','r',transport=t)
            self.assertEqual(calls,[REFRESH_URL])
    def test_write_not_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[]
            def handler(r):
                calls.append(str(r.url))
                if str(r.url)==REFRESH_URL:return httpx.Response(200,json={'code':0,'data':{'access_token':'a2','refresh_token':'r2','expires_in':3600}})
                return httpx.Response(401)
            n=Native115('a1','0',httpx.MockTransport(handler),Tokens(Path(tmp)/'state'),'r1')
            with self.assertRaisesRegex(ValueError,'未确认'):n.request('POST','/open/upload/init',data={'file_name':'a'})
            self.assertEqual(len(calls),2)
