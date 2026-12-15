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
    def test_unstable_directory_never_replays_write_or_masks_conflict(self):
        from app.native115 import DirectoryChanged
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'a.mkv';p.write_bytes(b'abc')
            c=NativeCloud(self.config());c._uid='123'
            c.native=Mock();c.native.cid='0';c.native.parent.return_value='0'
            c.native.entries.side_effect=DirectoryChanged('115目录持续变化')
            with self.assertRaises(DirectoryChanged):c.preflight('/115/a.mkv',3,'rapid')
            c.native.entries.assert_called_once()
            c.native.request.assert_not_called()
            c.native.initialize.assert_not_called()
            with self.assertRaises(DirectoryChanged):c.rapid_only('/115/a.mkv',p,fingerprint(p),hashlib.sha1(b'abc').hexdigest())
            c.native.initialize.assert_not_called()
            with patch.object(c,'get',side_effect=DirectoryChanged('115目录持续变化')) as get,patch('app.direct115.time.sleep') as sleep:
                with self.assertRaises(DirectoryChanged):c.confirm('/115/a.mkv',3,hashlib.sha1(b'abc').hexdigest())
                get.assert_called_once()
                sleep.assert_not_called()
            self.assertTrue(p.exists())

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
    def test_rapid_miss_preserves_explicit_resume_identity(self):
        from app.pan_tokens import Tokens
        from app.native115 import RapidMiss
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'a';p.write_bytes(b'abc');fp=fingerprint(p);digest=hashlib.sha1(b'abc').hexdigest()
            c=NativeCloud(self.config(),tokens=Tokens(Path(t)/'tokens.json'));c._uid='123'
            c.native=Mock();c.native.cid='0';c.native.entries.return_value={}
            info={'status':1,'pick_code':'a'*17,'bucket':'bucket','object':'obj'}
            c.native.initialize.return_value=info
            with patch('app.direct115.OSSUpload') as upload:
                with self.assertRaises(RapidMiss):c.rapid_only('/115/a',p,fp,digest)
                upload.assert_not_called()
                self.assertEqual(c.journal('/115/a',fp,digest).data['phase'],'new')
                c.native.entries.return_value={'a':{'fc':'1','fta':'0','pc':'a'*17}}
                c.native.request.return_value={'data':info}
                c.transfer('/115/a',p,fp,digest,lambda n:None)
                upload.return_value.upload.assert_called_once()
                self.assertEqual(c.native.initialize.call_count,1)
    def test_upload_scheduler_id_is_not_playback_pickcode(self):
        from app.pan_tokens import Tokens
        from app.native115 import PICK,RapidMiss
        from app.direct115 import upload_identity
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'a';p.write_bytes(b'abc');fp=fingerprint(p);digest=hashlib.sha1(b'abc').hexdigest()
            c=NativeCloud(self.config(),tokens=Tokens(Path(t)/'tokens.json'));c._uid='123'
            c.native=Mock();c.native.cid='0';c.native.entries.return_value={}
            pc='upload-task-'+('a'*32)
            self.assertIsNone(PICK.fullmatch(pc))
            info={'status':1,'code':0,'pick_code':pc,'bucket':'bucket','object':'obj','target':'U_1_0'}
            c.native.initialize.return_value=info
            with patch('app.direct115.OSSUpload') as upload:
                with self.assertRaises(RapidMiss):
                    c.rapid_only('/115/a',p,fp,digest)
                upload.assert_not_called()
                self.assertEqual(c.journal('/115/a',fp,digest).data['pick_code'],pc)
                c.native.entries.return_value={'a':{'fc':'1','fta':'0','pc':pc}}
                c.native.request.return_value={'data':info}
                c.transfer('/115/a',p,fp,digest,lambda n:None)
                upload.return_value.upload.assert_called_once()
                self.assertEqual(c.native.request.call_args.kwargs['data']['pick_code'],pc)
                self.assertEqual(c.native.initialize.call_count,1)
                c.native.request.return_value={'data':dict(info,target='U_1_9')}
                with self.assertRaisesRegex(ValueError,'目标不一致'):
                    c.transfer('/115/a',p,fp,digest,lambda n:None)
                self.assertEqual(upload.return_value.upload.call_count,1)
            for changes,reason in [
                ({'pick_code':''},'未提供上传任务编号'),
                ({'pick_code':123},'编号格式异常'),
                ({'pick_code':'bad\ncode'},'编号格式异常'),
                ({'pick_code':'x'*257},'编号格式异常'),
                ({'bucket':''},'有效OSS上传对象'),
                ({'object':''},'有效OSS上传对象'),
                ({'target':'U_1_7'},'目标不一致'),
            ]:
                with self.subTest(changes=changes):
                    with self.assertRaisesRegex(ValueError,reason) as exc:
                        upload_identity(dict(info,**changes),'0')
                    self.assertNotIn(pc,str(exc.exception))
            with patch('app.direct115.OSSUpload') as upload:
                c.native.entries.return_value={}
                c.native.initialize.return_value=dict(info,pick_code='')
                with self.assertRaisesRegex(ValueError,'未提供上传任务编号'):
                    c.transfer('/115/b',p,fp,digest,lambda n:None)
                upload.assert_not_called()
                self.assertIsNone(c.journal('/115/b',fp,digest).data)

    def test_limiter_and_endpoint(self):
        import io
        delays=[];progress=[]
        r=LimitedReader(io.BytesIO(b'abcdef'),6,3,progress.append,sleep=delays.append,clock=lambda:0)
        self.assertEqual(r.read(4),b'abcd');self.assertEqual(r.read(4),b'ef');self.assertEqual(r.read(),b'')
        self.assertEqual(progress,[4,6]);self.assertAlmostEqual(sum(delays),2)
        self.assertEqual(rate_bytes(1000),112*1024)
        self.assertEqual(rate_bytes(2000),224*1024)
        self.assertIsNone(rate_bytes(1000,False))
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

    def test_resume_same_upload_id_after_part_failure(self):
        import sys
        from types import SimpleNamespace
        from app.direct115 import OSSUpload,UploadJournal
        import oss2
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);p=root/'a';p.write_bytes(b'a'*(2*1024*1024));fp=fingerprint(p)
            info={'bucket':'bucket','object':'object','callback':{'callback':'{}','callback_var':'{}'}}
            journal=UploadJournal(root/'journal','115-native://123/0','/115/a',fp,hashlib.sha1(p.read_bytes()).hexdigest())
            journal.write(phase='new',pick_code='a'*17,bucket='bucket',object='object',part_size=1024*1024)
            b=Mock();b.init_multipart_upload.return_value.upload_id='same-id';calls=[]
            def send(key,ident,num,reader):
                self.assertEqual(ident,'same-id');calls.append(num)
                while reader.read(64*1024):pass
                if num==2 and calls.count(2)==1:raise OSError('simulated lost connection')
                return SimpleNamespace(etag='etag'+str(num),crc=0)
            b.upload_part.side_effect=send
            def uploader():
                u=OSSUpload(Mock(),info,112*1024);u.operation=lambda fn,seconds=30:fn(b);return u
            with patch('app.direct115.time.sleep'):
                with self.assertRaises(OSError):uploader().upload(p,fp,lambda _:None,journal=journal)
                self.assertEqual(journal.data['phase'],'parts');self.assertEqual(len(journal.data['parts']),1)
                b.list_parts.return_value=SimpleNamespace(parts=[SimpleNamespace(part_number=1,etag='etag1',size=1024*1024)],is_truncated=False)
                j=UploadJournal(root/'journal','115-native://123/0','/115/a',fp,hashlib.sha1(p.read_bytes()).hexdigest())
                uploader().upload(p,fp,lambda _:None,journal=j)
                self.assertEqual(j.data['phase'],'awaiting_verification')
                self.assertEqual(calls,[1,2,2]);b.init_multipart_upload.assert_called_once();b.complete_multipart_upload.assert_called_once()
            with self.assertRaises(ValueError):UploadJournal(root/'journal','115-native://123/0','/115/a',fp,'b'*40)
            self.assertTrue(p.exists())

    def test_live_sts_expiration_case_and_conflict(self):
        import oss2
        from datetime import datetime,timedelta,timezone
        from app.direct115 import OSSUpload
        future=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
        info={'bucket':'test-bucket','object':'object','callback':{'callback':'{}','callback_var':'{}'}}
        credentials={'endpoint':'https://oss-cn-shenzhen.aliyuncs.com','AccessKeyId':'test-id','AccessKeySecret':'test-secret','SecurityToken':'test-sts'}
        for fields in ({'Expiration':future},{'expiration':future},{'Expiration':future,'expiration':future}):
            n=Mock();n.request.return_value={'data':dict(credentials,**fields)}
            u=OSSUpload(n,info,112*1024)
            try:
                u.refresh()
                self.assertGreater(u.expiry,datetime.now(timezone.utc).timestamp())
                self.assertIsNotNone(u.bucket)
            finally:
                if u.session is not None:u.session.session.close()
        for fields in ({},{'Expiration':''},{'Expiration':'invalid'},{'Expiration':future,'expiration':'2000-01-01T00:00:00Z'}):
            n=Mock();n.request.return_value={'data':dict(credentials,**fields)}
            u=OSSUpload(n,info,112*1024)
            with self.assertRaisesRegex(ValueError,'有效期'):u.refresh()
            self.assertIsNone(u.bucket)

    def test_sts_failure_keeps_new_but_uncertain_oss_init_blocks(self):
        from app.direct115 import OSSUpload,UploadJournal
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);p=root/'a';p.write_bytes(b'abc');fp=fingerprint(p);digest=hashlib.sha1(b'abc').hexdigest()
            info={'bucket':'test-bucket','object':'object','callback':{'callback':'{}','callback_var':'{}'}}
            j=UploadJournal(root/'journal','115-native://123/0','/115/a',fp,digest)
            j.write(phase='new',pick_code='a'*17,bucket='test-bucket',object='object')
            n=Mock();n.request.return_value={'data':{}}
            u=OSSUpload(n,info,112*1024)
            with self.assertRaisesRegex(ValueError,'凭证不完整'):u.upload(p,fp,lambda _:None,journal=j)
            self.assertEqual(j.data['phase'],'new')
            self.assertNotIn('upload_id',j.data)
            b=Mock();b.init_multipart_upload.side_effect=OSError('uncertain init')
            u=OSSUpload(n,info,112*1024);u.operation=lambda fn,seconds=30:fn(b)
            with self.assertRaises(OSError):u.upload(p,fp,lambda _:None,journal=j)
            self.assertEqual(j.data['phase'],'initializing')
            with self.assertRaisesRegex(ValueError,'禁止重复创建'):u.upload(p,fp,lambda _:None,journal=j)
            b.init_multipart_upload.assert_called_once()

    def test_actual_oss_sdk_signs_stream_and_callback(self):
        import io
        import requests
        from datetime import datetime,timedelta,timezone
        from app.direct115 import OSSUpload
        import oss2
        calls=[];payload=b'abcdef'*10000
        token={'endpoint':'http://oss-cn-shenzhen.aliyuncs.com','AccessKeyId':'test-id','AccessKeySecret':'test-secret','SecurityToken':'test-sts','expiration':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}
        n=Mock();n.request.return_value={'data':token}
        info={'bucket':'test-bucket','object':'object','callback':{'callback':'{}','callback_var':'{}'}}
        def response(method,url,**kw):
            self.assertTrue(url.startswith('https://test-bucket.oss-cn-shenzhen.aliyuncs.com/'))
            self.assertIs(kw['allow_redirects'],False)
            self.assertEqual(kw['headers']['x-oss-security-token'],'test-sts')
            self.assertTrue(kw['headers']['Authorization'].startswith('OSS test-id:'))
            params=kw['params'];calls.append((method,dict(params)))
            headers={};body=b''
            if 'uploads' in params:
                body=b'<InitiateMultipartUploadResult><Bucket>test-bucket</Bucket><Key>object</Key><UploadId>upload-1</UploadId></InitiateMultipartUploadResult>'
            elif method=='PUT':
                self.assertEqual(params['uploadId'],'upload-1')
                stream=kw['data'];data=b''.join(iter(lambda:stream.read(8192),b''))
                self.assertEqual(data,payload)
                crc=oss2.utils.Crc64();crc(data)
                headers={'ETag':'"etag1"','x-oss-hash-crc64ecma':str(crc.crc)}
            else:
                self.assertEqual(params['uploadId'],'upload-1')
                self.assertEqual(kw['headers']['x-oss-callback'],'e30=')
                self.assertIn(b'etag1',kw['data'])
                body=b'{"state":true}'
            r=requests.Response();r.status_code=200;r.headers.update(headers);r.headers['Content-Length']=str(len(body));r.raw=io.BytesIO(body)
            return r
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'a';p.write_bytes(payload)
            # A real monotonic clock includes SDK/CRC/file-read overhead, so
            # mocked sleep alone is not equal to the full payload budget.
            # Inject a deterministic reader-only clock without changing SDK time.
            elapsed=[0.0];delays=[]
            def sleep(seconds):
                delays.append(seconds);elapsed[0]+=seconds
            def reader(stream,size,rate,progress):
                return LimitedReader(stream,size,rate,progress,sleep=sleep,clock=lambda:elapsed[0])
            with patch('requests.sessions.Session.request',side_effect=response),patch('app.direct115.LimitedReader',side_effect=reader) as create_reader:
                OSSUpload(n,info,112*1024).upload(p,fingerprint(p),lambda _:None)
            self.assertEqual([x[0] for x in calls],['POST','PUT','POST'])
            create_reader.assert_called_once()
            self.assertAlmostEqual(sum(delays),len(payload)/(112*1024))
            self.assertAlmostEqual(elapsed[0],len(payload)/(112*1024))
            self.assertTrue(p.exists())

    def test_switch_to_direct_through_settings_and_real_api_queue(self):
        import os,time
        from fastapi.testclient import TestClient
        from app.gateway import app,make_cloud
        payload=b'abc';digest=hashlib.sha1(payload).hexdigest();rows=[];calls=[]
        def handler(r):
            calls.append(r.url.path)
            self.assertEqual(r.url.host,'proapi.115.com')
            if r.url.path=='/open/user/info':return httpx.Response(200,json={'state':True,'data':{'user_id':123}})
            if r.url.path=='/open/ufile/files':return httpx.Response(200,json={'state':True,'cid':0,'count':len(rows),'data':rows})
            if r.url.path=='/open/upload/init':
                rows.append({'fn':'a.mkv','fid':'8','pid':'0','fc':'1','fta':'1','fs':3,'sha1':digest})
                return httpx.Response(200,json={'state':True,'data':{'status':2}})
            self.fail(str(r.url))
        def factory(values,tokens=None):
            if values.get('CLOUD_BACKEND')=='115':return NativeCloud(values,tokens=tokens,transport=httpx.MockTransport(handler))
            return make_cloud(values,tokens)
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);media=p/'media';media.mkdir();(media/'a.mkv').write_bytes(payload)
            env={'MEDIA_ROOT':str(media),'DB_PATH':str(p/'jobs.sqlite'),'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'test','UPLOAD_ENABLED':'true','OPENLIST_UPLOAD_VERIFIED':'false'}
            with patch.dict(os.environ,env),patch('app.gateway.make_cloud',side_effect=factory),TestClient(app) as c:
                auth=('admin','test');headers={'X-Gateway-Action':'1'}
                settings=c.put('/api/settings',auth=auth,headers=headers,json={'CLOUD_BACKEND':'115','PAN115_ACCESS_TOKEN':'fake','PAN115_ROOT_CID':'0'})
                self.assertEqual(settings.status_code,200,settings.text)
                self.assertEqual(settings.json()['cloud_identity'],'115-native://123/0')
                self.assertTrue(settings.json()['upload_enabled'])
                self.assertNotIn('PAN115_ACCESS_TOKEN',settings.json()['values'])
                self.assertEqual(c.get('/api/list?source=cloud',auth=auth).json()['total'],0)
                data={'sources':['a.mkv'],'destination':'','mode':'upload'}
                plan=c.post('/api/migration/plan',auth=auth,headers=headers,json=data);self.assertEqual(plan.status_code,200,plan.text)
                submit=c.post('/api/migration/submit',auth=auth,headers=headers,json={**data,'revision':plan.json()['revision']})
                self.assertEqual(submit.status_code,202,submit.text)
                for _ in range(200):
                    jobs=c.get('/api/jobs',auth=auth).json()
                    if jobs and jobs[0]['state'] in ('verified','blocked'):break
                    time.sleep(.01)
                self.assertEqual(jobs[0]['state'],'verified',jobs)
                self.assertEqual(c.get('/api/egress',auth=auth).json()['scope'],'115-direct')
                self.assertTrue((media/'a.mkv').exists())
                self.assertIn('/open/upload/init',calls)

    def test_bound_account_rejects_different_refresh_account(self):
        from app.native115 import Native115
        manager=Mock();manager.access.return_value='new'
        calls=[]
        def handler(r):
            calls.append(r.url.path)
            return httpx.Response(200,json={'state':True,'data':{'user_id':999}})
        n=Native115('old','0',transport=httpx.MockTransport(handler),tokens=manager,refresh='refresh')
        n.bound_uid='123'
        with self.assertRaisesRegex(ValueError,'身份变化'):n.request('POST','/open/upload/init',data={})
        self.assertEqual(calls,['/open/user/info'])
