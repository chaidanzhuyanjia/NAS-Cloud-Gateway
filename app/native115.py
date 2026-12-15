"""Native 115 Open Platform hash-only upload; never upload file content to OSS."""
import hashlib
import logging
import threading
import time
import re
from urllib.parse import urlsplit, parse_qsl
import httpx
from .pan_tokens import TokenUnavailable

API = 'https://proapi.115.com'
SHA = re.compile(r'[0-9a-fA-F]{40}')
PICK = re.compile(r'[A-Za-z0-9]{17}')


class RapidMiss(ValueError):
    pass


class APIError(ValueError):
    def __init__(self,code):
        self.code=code
        super().__init__('115开放平台请求失败或授权已失效（业务码 '+code+'）')


class DirectoryChanged(ValueError):
    """A read-only directory scan did not yield a consistent snapshot."""


DIRECTORY_RETRY_DELAYS = (1, 2, 4, 8)


class Native115:
    def __init__(self, token, root_cid, transport=None, tokens=None, refresh=""):
        if not (token or (tokens and refresh)) or not re.fullmatch(r'[0-9]+', root_cid):
            raise ValueError('请配置115开放平台 Access Token 和对应根目录 CID')
        self.token, self.cid, self.transport = token, root_cid, transport
        self.tokens, self.refresh = tokens, refresh
        self.bound_uid=None; self.checked_token=None
        self.preid_for=None; self._parents={}; self._parents_lock=threading.RLock()

    def request(self, method, path, **kwargs):
        token = self.tokens.access(self.token,self.refresh,transport=self.transport) if self.tokens else self.token
        def send(t):
            with httpx.Client(transport=self.transport, timeout=30, follow_redirects=False, trust_env=False) as c:
                headers={'Authorization':'Bearer '+t}
                if self.bound_uid and self.checked_token!=t:
                    check=c.get(API+'/open/user/info',headers=headers)
                    if check.status_code==401:return {'code':'401'},True
                    check.raise_for_status(); identity=check.json()
                    code=str(identity.get('code','')) if isinstance(identity,dict) else ''
                    if isinstance(identity,dict) and identity.get('state') is False and (code=='99' or code.startswith('401')):return identity,True
                    if not isinstance(identity,dict) or identity.get('state') is not True or str((identity.get('data') or {}).get('user_id',''))!=self.bound_uid:
                        raise TokenUnavailable('115令牌账户身份变化，已停止操作')
                    self.checked_token=t
                r = c.request(method, API+path, headers=headers, **kwargs)
                if r.status_code == 401: return {'code':'401'}, True
                r.raise_for_status(); d = r.json()
            code = str(d.get('code','')) if isinstance(d,dict) else ''
            return d, isinstance(d,dict) and d.get('state') is False and (code=='99' or code.startswith('401'))
        d, rejected = send(token)
        if rejected and self.tokens and self.refresh:
            new = self.tokens.access(self.token,self.refresh,rejected=token,transport=self.transport)
            # A write may have committed despite an invalid response; reconcile instead.
            if method != 'GET' and (method,path)!=('POST','/open/ufile/downurl'): raise ValueError('115写入响应未确认，已刷新授权，请重新查询目标')
            d, rejected = send(new)
        if rejected or not isinstance(d, dict) or d.get('state') is not True:
            code=str(d.get('code','')) if isinstance(d,dict) else ''
            if not re.fullmatch(r'[0-9]{1,12}',code):code='unknown'
            logging.getLogger('gateway').warning('115 API failure method=%s route=%s code=%s',method,path,code)
            raise APIError(code)
        return d

    def list_page(self,cid,offset):
        d=self.request('GET','/open/ufile/files',params={'cid':cid,'offset':offset,'limit':100,'cur':1,'show_dir':1,'o':'file_name','asc':1})
        total,rows=d.get('count'),d.get('data')
        if total==0 and rows is None:rows=[]
        if type(total) is not int or total<0 or str(d.get('cid'))!=cid or not isinstance(rows,list) or len(rows)!=min(100,max(0,total-offset)):
            raise ValueError('115目录分页响应不完整')
        names=set();ids=set()
        for x in rows:
            name=x.get('fn') if isinstance(x,dict) else None
            fid=str(x.get('fid','')) if isinstance(x,dict) else ''
            if not isinstance(name,str) or not name or '/' in name or name in names or not fid.isdecimal() or fid in ids or str(x.get('pid'))!=cid or str(x.get('fc')) not in ('0','1'):
                raise ValueError('115目录条目异常')
            names.add(name);ids.add(fid)
        return total,rows

    def entries(self,cid):
        # Retry only a read-only scan. Never replay mkdir/upload/init here.
        # Start again at offset zero, discard all partially collected rows.
        for attempt in range(len(DIRECTORY_RETRY_DELAYS)+1):
            try:return self._entries(cid)
            except DirectoryChanged:
                self.invalidate_paths()
                if attempt==len(DIRECTORY_RETRY_DELAYS):
                    raise DirectoryChanged('115目录持续变化，多次读取未取得一致结果；源文件保留，请稍后重新秒传或核验') from None
                delay=DIRECTORY_RETRY_DELAYS[attempt]
                logging.getLogger('gateway').info('115 directory scan conflict; retry=%s delay=%ss',attempt+1,delay)
                time.sleep(delay)

    def _entries(self, cid):
        rows, expected, ids = {}, None, set()
        for _ in range(10000):
            d = self.request('GET', '/open/ufile/files', params={'cid':cid,'offset':len(rows),'limit':100,'cur':1,'show_dir':1,'o':'file_name','asc':1})
            total, data = d.get('count'), d.get('data')
            if total==0 and data is None:data=[]
            if type(total) is not int or total < 0 or str(d.get('cid')) != cid or not isinstance(data, list):
                raise ValueError('115目录响应不完整')
            if expected is None: expected = total
            if total != expected or len(rows)+len(data)>total:
                logging.getLogger('gateway').info('115 directory count changed; offset=%s expected=%s reported=%s page_rows=%s',len(rows),expected,total,len(data))
                raise DirectoryChanged('115目录扫描期间变化')
            for x in data:
                if not isinstance(x,dict): raise ValueError('115目录条目异常')
                name, fid = x.get('fn'), str(x.get('fid',''))
                if not isinstance(name,str) or not name or '/' in name or not fid.isdecimal() or str(x.get('pid'))!=cid or str(x.get('fc')) not in ('0','1'):
                    raise ValueError('115目录条目异常')
                if name in rows or fid in ids:
                    raise DirectoryChanged('115目录条目或分页冲突')
                rows[name]=x; ids.add(fid)
            if len(rows)==total: return rows
            if not data: raise DirectoryChanged('115目录分页不完整')
        raise ValueError('115目录扫描超限')

    def invalidate_paths(self):
        with self._parents_lock:self._parents.clear()

    def remember_path(self,segments,cid):
        with self._parents_lock:
            if len(self._parents)>=2048:self._parents.clear()
            self._parents[tuple(segments)]=(time.monotonic()+30,cid)

    def parent(self, segments, *, cached=False):
        # Browsing only: a cached CID is not authority to write or delete.
        key=tuple(segments)
        if cached:
            with self._parents_lock:
                hit=self._parents.get(key)
                if hit and hit[0]>time.monotonic():return hit[1]
        cid=self.cid
        for part in segments:
            x=self.entries(cid).get(part)
            if not x or str(x.get('fc'))!='0': raise ValueError('115目标目录不存在，请先创建')
            cid=str(x['fid'])
        self.remember_path(key,cid)
        return cid

    def find(self, relative):
        from .gateway import parts
        seg=parts(relative)
        if not seg: raise ValueError('请选择云端文件')
        return self.entries(self.parent(seg[:-1])).get(seg[-1])

    def initialize(self, cid, name, p, fp, digest):
        from .gateway import fingerprint
        if fingerprint(p)!=fp or fp[2]<=0 or not SHA.fullmatch(digest): raise ValueError('本地文件状态或哈希异常')
        with p.open('rb') as f:
            pre=self.preid_for(p,fp) if self.preid_for else hashlib.sha1(f.read(128*1024)).hexdigest().upper()
            form={'file_name':name,'file_size':str(fp[2]),'target':'U_1_'+cid,'fileid':digest.upper(),'preid':pre,'topupload':'0'}
            def init():
                if fingerprint(p)!=fp: raise ValueError('本地文件已变化')
                data=self.request('POST','/open/upload/init',data=form).get('data')
                if not isinstance(data,dict): raise ValueError('115秒传响应异常')
                return data
            d=init()
            if d.get('status') in (6,7,8):
                check,key=d.get('sign_check'),d.get('sign_key')
                m=re.fullmatch(r'([0-9]+)-([0-9]+)',check) if isinstance(check,str) else None
                if not m or not isinstance(key,str) or not key: raise ValueError('115二次校验参数异常')
                start,end=map(int,m.groups())
                if not 0<=start<=end<fp[2]: raise ValueError('115二次校验区间越界')
                f.seek(start); remaining=end-start+1; h=hashlib.sha1()
                while remaining:
                    b=f.read(min(remaining,1024*1024))
                    if not b: raise ValueError('本地文件已变化')
                    h.update(b); remaining-=len(b)
                form.update(sign_key=key,sign_val=h.hexdigest().upper()); d=init()
        if fingerprint(p)!=fp: raise ValueError('本地文件已变化')
        if d.get('status') not in (1,2): raise ValueError('115上传状态未确认，不重传')
        return d

    def rapid(self,cid,name,p,fp,digest):
        return 'rapid_hit' if self.initialize(cid,name,p,fp,digest)['status']==2 else 'rapid_miss'


def native_matches(row, size, digest):
    return bool(row and str(row.get('fc'))=='1' and str(row.get('aid','1'))=='1' and str(row.get('fta'))=='1' and str(row.get('fs'))==str(size) and isinstance(row.get('sha1'),str) and row['sha1'].lower()==digest.lower())


def client_from(g):
    cfg=getattr(g,'settings',{})
    return Native115(cfg.get('PAN115_ACCESS_TOKEN',''),cfg.get('PAN115_ROOT_CID',''),tokens=getattr(g,'pan_tokens',None),refresh=cfg.get('PAN115_REFRESH_TOKEN',''))


def run_rapid(g, relative, p, fp, digest):
    from .gateway import cloudpath
    return g.ol.rapid_only(cloudpath(g.prefix,relative),p,fp,digest)

def moviepilot_pickcode(raw, endpoint):
    """Exact configured redirect endpoint only; never request an STRM URL."""
    if not endpoint: return None
    try:
        a,b=urlsplit(raw),urlsplit(endpoint)
        if a.username or a.password or a.fragment or (a.scheme,a.netloc,a.path)!=(b.scheme,b.netloc,b.path): return None
        pairs=parse_qsl(a.query,keep_blank_values=True,strict_parsing=True,max_num_fields=8)
        if len(dict(pairs))!=len(pairs): return None
        params=dict(pairs); code=params.get('pickcode','')
        return code if PICK.fullmatch(code) else None
    except ValueError: return None
