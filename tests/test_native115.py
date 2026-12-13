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
                self.assertEqual(form['fileid'],[digest.upper()]); self.assertEqual(form['preid'],[digest.upper()]); self.assertEqual(form['target'],['U_1_1'])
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

    def test_queue_rapid_never_calls_put_and_reconciles(self):
        from unittest.mock import Mock, patch
        from app.gateway import Gateway, Job, JobStore
        for outcome in ('rapid_hit','rapid_miss','uncertain','existing'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp); (p/'media').mkdir(); f=p/'media'/'a'; f.write_bytes(b'abc'); h=hashlib.sha1(b'abc').hexdigest()
                row={'fc':'1','fta':'1','fs':3,'sha1':h}; ol=Mock(); ol.base='http://openlist:5244'; native=Mock(); native.parent.return_value='1'
                old={'a':row} if outcome=='existing' else {}; native.entries.side_effect=[old,{'a':row}]
                ol.listing.return_value={'total':len(old),'content':[{'name':'a','is_dir':False}] if old else []}; ol.get.return_value={'size':3,'is_dir':False,'hash_info':{'sha1':h}}
                native.rapid.return_value=outcome
                if outcome=='uncertain': native.rapid.side_effect=httpx.ReadTimeout('secret')
                g=Gateway(p/'media','/115',ol,JobStore(p/'db'),False)
                try:
                    ident=g.store.add('a','a','rapid')
                    with patch('app.native115.client_from',return_value=native): g.run(ident,Job(local='a',cloud='a',mode='rapid'))
                    result=g.store.rows()[0]; self.assertEqual(result['state'],'blocked' if outcome=='rapid_miss' else 'verified'); ol.put.assert_not_called(); self.assertNotIn('secret',result['detail']); self.assertTrue(f.exists())
                    self.assertEqual(native.rapid.call_count,0 if outcome=='existing' else 1)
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
            g=SimpleNamespace(root=p,prefix='/115',ol=ol,settings={'MP_STRM_ENDPOINT':ep})
            with patch('app.native115.client_from',return_value=native),patch('app.gateway.qb_guard',return_value='test'):
                r=review(g,'a','a'); self.assertEqual(r['strm']['matches'],['STRM/renamed.strm']); self.assertFalse(r['can_delete']); self.assertNotIn('a'*17,str(r))
                native.find.return_value['sha1']='b'*40
                self.assertEqual(review(g,'a','a')['strm']['matches'],[])
