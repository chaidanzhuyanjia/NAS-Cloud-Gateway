import hashlib
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs
import httpx
from app.native115 import Native115, moviepilot_pickcode, native_matches
from app.gateway import fingerprint

class NativeTests(unittest.TestCase):
    def test_hash_only_hit_and_challenge(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'a'; p.write_bytes(b'abcdef'); fp=fingerprint(p); digest=hashlib.sha1(b'abcdef').hexdigest(); calls=[]
            def handler(r):
                self.assertEqual(str(r.url),'https://proapi.115.com/open/upload/init')
                self.assertEqual(r.headers['authorization'],'Bearer test'); form=parse_qs(r.content.decode()); calls.append(form)
                self.assertEqual(form['fileid'],[digest.upper()]); self.assertEqual(form['preid'],[digest.upper()]); self.assertEqual(form['target'],['U_1_1']); self.assertEqual(form['topupload'],['0'])
                if len(calls)==1: return httpx.Response(200,json={'state':True,'data':{'status':7,'sign_key':'k','sign_check':'1-3'}})
                self.assertEqual(form['sign_val'],[hashlib.sha1(b'bcd').hexdigest().upper()]); return httpx.Response(200,json={'state':True,'data':{'status':2}})
            n=Native115('test','1',httpx.MockTransport(handler)); self.assertEqual(n.rapid('1','a',p,fp,digest),'rapid_hit'); self.assertEqual(len(calls),2)
    def test_miss_invalid_range_no_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'a'; p.write_bytes(b'abc'); fp=fingerprint(p); digest=hashlib.sha1(b'abc').hexdigest()
            for data in ({'status':1},{'status':7,'sign_key':'k','sign_check':'0-9'},{'status':0}):
                calls=[]
                def handler(r):
                    calls.append(r.url.path); return httpx.Response(200,json={'state':True,'data':data})
                n=Native115('test','1',httpx.MockTransport(handler))
                if data['status']==1: self.assertEqual(n.rapid('1','a',p,fp,digest),'rapid_miss')
                else:
                    with self.assertRaises(ValueError): n.rapid('1','a',p,fp,digest)
                self.assertEqual(calls,['/open/upload/init'])
    def test_native_pagination_and_pickcode(self):
        def handler(r):
            self.assertEqual(r.url.path,'/open/ufile/files'); cid=r.url.params['cid']; offset=int(r.url.params['offset'])
            rows=[{'fn':str(i),'fid':str(i+10),'pid':cid,'fc':'1','fta':'1','fs':3,'sha1':'a'*40,'pc':'a'*17} for i in range(101)]
            return httpx.Response(200,json={'state':True,'cid':int(cid),'count':len(rows),'data':rows[offset:offset+100]})
        n=Native115('test','1',httpx.MockTransport(handler)); row=n.find('100'); self.assertTrue(native_matches(row,3,'a'*40))
        base='http://mp:3000/api/v1/plugin/P115StrmHelper/redirect_url'; raw=base+'?pickcode='+row['pc']+'&file_name=a.mkv'
        self.assertEqual(moviepilot_pickcode(raw,base),'a'*17)
        for bad in (raw.replace('mp:','evil:'),raw+'&pickcode='+'b'*17,raw.replace('redirect_url','other'),raw+'#fragment'):
            self.assertIsNone(moviepilot_pickcode(bad,base))

    def test_directory_count_conflict_recovers_with_delayed_full_rescan(self):
        from unittest.mock import patch
        calls=[]
        def handler(r):
            self.assertEqual(r.method,'GET')
            self.assertEqual(r.url.path,'/open/ufile/files')
            offset=int(r.url.params['offset']);calls.append(offset)
            total=101 if len(calls)==1 else 102
            rows=[{'fn':str(i),'fid':str(i+10),'pid':'1','fc':'1'} for i in range(total)]
            return httpx.Response(200,json={'state':True,'cid':1,'count':total,'data':rows[offset:offset+100]})
        n=Native115('test','1',httpx.MockTransport(handler))
        n.remember_path(['cached'],'9')
        with patch('app.native115.time.sleep') as sleep:
            rows=n.entries('1')
        self.assertEqual(calls,[0,100,0,100])
        self.assertEqual(len(rows),102)
        self.assertEqual(rows['101']['fid'],'111')
        sleep.assert_called_once_with(1)
        self.assertEqual(n._parents,{})

    def test_repeated_directory_conflict_is_bounded_and_never_returns_partial(self):
        from unittest.mock import patch,call
        from app.native115 import DirectoryChanged,DIRECTORY_RETRY_DELAYS
        calls=[]
        def handler(r):
            self.assertEqual(r.method,'GET')
            offset=int(r.url.params['offset']);calls.append(offset)
            total=101 if offset==0 else 102
            rows=[{'fn':str(i),'fid':str(i+10),'pid':'1','fc':'1'} for i in range(total)]
            return httpx.Response(200,json={'state':True,'cid':1,'count':total,'data':rows[offset:offset+100]})
        n=Native115('test','1',httpx.MockTransport(handler))
        with patch('app.native115.time.sleep') as sleep:
            with self.assertRaisesRegex(DirectoryChanged,'目录持续变化'):
                n.entries('1')
        self.assertEqual(calls,[0,100]*5)
        self.assertEqual(sleep.call_args_list,[call(x) for x in DIRECTORY_RETRY_DELAYS])

    def test_duplicate_page_and_empty_page_recover_without_partial_results(self):
        from unittest.mock import patch
        for bad in ('duplicate','empty'):
            with self.subTest(bad=bad):
                calls=[]
                rows=[{'fn':str(i),'fid':str(i+10),'pid':'1','fc':'1'} for i in range(101)]
                def handler(r):
                    offset=int(r.url.params['offset']);calls.append(offset)
                    page=rows[offset:offset+100]
                    if len(calls)==2:page=[rows[0]] if bad=='duplicate' else []
                    return httpx.Response(200,json={'state':True,'cid':1,'count':101,'data':page})
                n=Native115('test','1',httpx.MockTransport(handler))
                with patch('app.native115.time.sleep') as sleep:
                    self.assertEqual(len(n.entries('1')),101)
                sleep.assert_called_once_with(1)
                self.assertEqual(calls,[0,100,0,100])

    def test_invalid_directory_identity_not_retried_as_conflict(self):
        from unittest.mock import patch
        calls=[]
        def handler(r):
            calls.append(r.url.path)
            return httpx.Response(200,json={'state':True,'cid':1,'count':1,'data':[{'fn':'x','fid':'2','pid':'999','fc':'1'}]})
        n=Native115('test','1',httpx.MockTransport(handler))
        with patch('app.native115.time.sleep') as sleep:
            with self.assertRaisesRegex(ValueError,'目录条目异常'):n.entries('1')
        self.assertEqual(calls,['/open/ufile/files'])
        sleep.assert_not_called()

    def test_scan_conflict_visible_in_task_record(self):
        from unittest.mock import Mock
        from app.gateway import Gateway,Job,JobStore
        from app.native115 import DirectoryChanged
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'a.mkv').write_bytes(b'abc')
            cloud=Mock();cloud.direct=True;cloud.preflight.side_effect=DirectoryChanged('115目录持续变化；源文件保留')
            g=Gateway(root,'/115',cloud,JobStore(root/'db'))
            try:
                i=g.store.add('a.mkv','a.mkv','rapid')
                g.run(i,Job(local='a.mkv',cloud='a.mkv',mode='rapid'))
                row=g.store.page(state='failed')['rows'][0]
                self.assertIn('115目录持续变化',row['detail'])
                cloud.rapid_only.assert_not_called()
                self.assertTrue((root/'a.mkv').exists())
            finally:g.close()

    def test_queue_rapid_never_calls_put_and_reconciles(self):
        from unittest.mock import Mock
        from app.gateway import Gateway, Job, JobStore
        for outcome in ('rapid_hit','rapid_miss','uncertain','existing'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp); (p/'media').mkdir(); f=p/'media'/'a'; f.write_bytes(b'abc'); h=hashlib.sha1(b'abc').hexdigest()
                cloud=Mock(); cloud.direct=True; cloud.base='115-native://123/0'
                cloud.confirm.return_value={'size':3,'is_dir':False,'hash_info':{'sha1':h}}
                if outcome=='rapid_miss':cloud.rapid_only.side_effect=ValueError('115秒传未命中')
                else:cloud.rapid_only.return_value=outcome
                g=Gateway(p/'media','/115',cloud,JobStore(p/'db'),False)
                try:
                    ident=g.store.add('a','a','rapid')
                    g.run(ident,Job(local='a',cloud='a',mode='rapid'))
                    result=g.store.rows()[0]; self.assertEqual(result['state'],'blocked' if outcome=='rapid_miss' else 'verified')
                    cloud.put.assert_not_called(); cloud.transfer.assert_not_called(); cloud.rapid_only.assert_called_once()
                    self.assertTrue(f.exists())
                finally: g.pool.shutdown()

    def test_review_pickcode_requires_matching_metadata(self):
        from unittest.mock import Mock, patch
        from types import SimpleNamespace
        from app.cleanup_review import review
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp); (p/'STRM').mkdir(); (p/'a').write_bytes(b'abc'); h=hashlib.sha1(b'abc').hexdigest(); ep='http://mp:3000/api/v1/plugin/P115StrmHelper/redirect_url'
            (p/'STRM'/'renamed.strm').write_text(ep+'?pickcode='+'a'*17+'&file_name=a.mkv')
            (p/'STRM'/'other.strm').write_text(ep+'?pickcode='+'b'*17+'&file_name=a.mkv')
            ol=Mock(); ol.get.return_value={'size':3,'is_dir':False,'hash_info':{'sha1':h}}; native=Mock(); native.find.return_value={'fc':'1','fta':'1','fs':3,'sha1':h,'pc':'a'*17}
            ol.native=native
            g=SimpleNamespace(root=p,prefix='/115',ol=ol,settings={'MP_STRM_ENDPOINT':ep})
            with patch('app.native115.client_from',return_value=native),patch('app.gateway.qb_guard',return_value='test'):
                r=review(g,'a','a'); self.assertEqual(r['strm']['matches'],['STRM/renamed.strm']); self.assertFalse(r['can_delete']); self.assertNotIn('a'*17,str(r))
                native.find.return_value['sha1']='b'*40
                self.assertEqual(review(g,'a','a')['strm']['matches'],[])
