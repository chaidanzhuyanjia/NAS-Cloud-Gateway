import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from urllib.parse import parse_qs
import httpx
from app.direct115 import NativeCloud,LimitedReader,endpoint_https,rate_bytes,callback_headers
from app.gateway import fingerprint,Gateway,Job,JobStore
from app.settings import DEFAULTS

class Direct115Tests(unittest.TestCase):
    def config(self):
        return {**DEFAULTS,'CLOUD_BACKEND':'115','PAN115_ACCESS_TOKEN':'test','PAN115_ROOT_CID':'0'}
    def test_direct_listing_and_rapid_without_openlist(self):
        payload=b'abcdef';digest=hashlib.sha1(payload).hexdigest();calls=[];rows=[]
        def handler(r):
            calls.append(r.url.path)
            if r.url.path=='/open/user/info':return httpx.Response(200,json={'state':True,'data':{'user_id':123}})
            if r.url.path=='/open/ufile/files':return httpx.Response(200,json={'state':True,'cid':0,'count':len(rows),'data':rows})
            if r.url.path=='/open/upload/init':
                self.assertEqual(parse_qs(r.content.decode())['fileid'],[digest.upper()])
                rows.append({'fn':'a.mkv','fid':'8','pid':'0','fc':'1','fta':'1','fs':6,'sha1':digest})
                return httpx.Response(200,json={'state':True,'data':{'status':2}})
            self.fail(str(r.url))
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);media=p/'media';media.mkdir();(media/'a.mkv').write_bytes(payload)
            cloud=NativeCloud(self.config(),transport=httpx.MockTransport(handler))
            g=Gateway(media,'/115',cloud,JobStore(p/'jobs.db'),True)
            try:
                g.settings=self.config()
                self.assertEqual(cloud.listing('/115')['total'],0)
                j=Job(local='a.mkv',cloud='a.mkv',mode='upload');i=g.store.add(j.local,j.cloud,j.mode);g.run(i,j)
                self.assertEqual(g.store.rows()[0]['state'],'verified',g.store.rows())
                self.assertIn('秒传命中',g.store.rows()[0]['detail'])
                self.assertEqual(g.evidence.lookup(i)['cloud_base'],'115-native://123/0')
                self.assertTrue((media/'a.mkv').exists())
                self.assertEqual(calls.count('/open/upload/init'),1)
            finally:g.pool.shutdown()
    def test_miss_rapid_only_never_uploads(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'a';p.write_bytes(b'abc');c=NativeCloud(self.config())
            c._uid='123';c.native=Mock();c.native.cid='0';c.native.parent.return_value='0';c.native.entries.return_value={}
            c.native.initialize.return_value={'status':1}
            with patch('app.direct115.OSSUpload') as upload:
                with self.assertRaisesRegex(ValueError,'未命中'):c.rapid_only('/115/a',p,fingerprint(p),hashlib.sha1(b'abc').hexdigest())
                upload.assert_not_called()
                c.transfer('/115/a',p,fingerprint(p),hashlib.sha1(b'abc').hexdigest(),lambda n:None)
                upload.return_value.upload.assert_called_once()
    def test_limiter_and_endpoint(self):
        import io
        delays=[];progress=[]
        r=LimitedReader(io.BytesIO(b'abcdef'),6,3,progress.append,sleep=delays.append)
        self.assertEqual(r.read(4),b'abcd');self.assertEqual(r.read(4),b'ef');self.assertEqual(r.read(),b'')
        self.assertEqual(progress,[4,6]);self.assertAlmostEqual(sum(delays),2)
        self.assertEqual(rate_bytes(1000000),112*1024)
        self.assertEqual(endpoint_https('http://oss-cn-shenzhen.aliyuncs.com'),'https://oss-cn-shenzhen.aliyuncs.com')
        for url in ('https://evil.example','http://oss-cn-shenzhen.aliyuncs.com.evil.example','https://u:p@oss-cn-shenzhen.aliyuncs.com','https://oss-cn-shenzhen.aliyuncs.com/path'):
            with self.assertRaises(ValueError):endpoint_https(url)
        self.assertIn('x-oss-callback',callback_headers({'callback':[{'callback':'{}','callback_var':'{}'}]}))
    def test_multipart_uses_sdk_and_checks_read_count(self):
        import sys
        from types import SimpleNamespace
        from app.direct115 import OSSUpload
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'a';p.write_bytes(b'abc');fp=fingerprint(p)
            native=Mock();u=OSSUpload(native,{'bucket':'bucket','object':'object','callback':{'callback':'{}','callback_var':'{}'}},100)
            b=Mock();b.init_multipart_upload.return_value.upload_id='id'
            def send(key,ident,num,reader):
                self.assertEqual(reader.read(2)+reader.read(2),b'abc')
                return SimpleNamespace(etag='etag',crc=1)
            b.upload_part.side_effect=send
            u.operation=lambda fn,seconds=30:fn(b)
            with patch.dict(sys.modules,{'oss2':SimpleNamespace(models=SimpleNamespace(PartInfo=Mock()))}),patch('app.direct115.time.sleep'):
                u.upload(p,fp,lambda n:None)
            b.complete_multipart_upload.assert_called_once()
