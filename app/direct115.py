"""Native 115 filesystem and OSS transfer; OpenList is not contacted in this mode."""
import base64
import hashlib
import logging
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .native115 import Native115, SHA, PICK, native_matches

PAYLOAD_CAP = 112 * 1024
PART_MIN = 8 * 1024 * 1024
PART_MAX = 5 * 1024 * 1024 * 1024

def rate_bytes(rate):
    return min(max(1,int(rate))*125, PAYLOAD_CAP)

class LimitedReader:
    """Return exactly the requested section length, with no accumulated idle burst."""
    def __init__(self, stream, size, rate, progress, sleep=time.sleep):
        self.stream, self.size, self.rate, self.progress = stream,size,rate,progress
        self.offset=0
        self.sleep=sleep
    @property
    def len(self):
        return self.size
    def read(self, amount=None):
        n=self.size-self.offset
        if amount is not None and amount>=0:n=min(n,amount)
        if not n:return b''
        if n>1024*1024: raise ValueError('OSS读取块过大，暂停上传以保护限速')
        b=self.stream.read(n)
        if len(b)!=n:raise ValueError('本地文件已变化或读取不完整')
        self.sleep(n/self.rate)
        self.offset+=n
        self.progress(self.offset)
        return b

def endpoint_https(raw):
    if not isinstance(raw,str):raise ValueError('OSS地址无效')
    u=urlsplit(raw if '://' in raw else 'https://'+raw)
    if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.port not in (None,443) or u.path not in ('','/') or u.query or u.fragment:
        raise ValueError('OSS地址无效')
    if not re.fullmatch(r'oss-[a-z0-9-]+\.aliyuncs\.com',u.hostname):
        raise ValueError('OSS上传主机不在允许范围')
    return 'https://'+u.hostname

def callback_headers(info):
    c=info.get('callback')
    if isinstance(c,list) and len(c)==1:c=c[0]
    if not isinstance(c,dict) or any(not isinstance(c.get(k),str) or not c[k] for k in ('callback','callback_var')):
        raise ValueError('115上传回调参数不完整')
    return {'x-oss-callback':base64.b64encode(c['callback'].encode()).decode(),
            'x-oss-callback-var':base64.b64encode(c['callback_var'].encode()).decode()}

class OSSUpload:
    """Sequential multipart via official SDK. Refresh only explicit rejected STS operations."""
    def __init__(self,native,info,rate):
        self.native,self.info,self.rate=native,info,rate
        self.key=info.get('object');self.name=info.get('bucket')
        if not isinstance(self.key,str) or not self.key or any(ord(c)<32 for c in self.key) or not isinstance(self.name,str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,61}[a-z0-9]',self.name):
            raise ValueError('115返回的OSS对象无效')
        self.headers=callback_headers(info);self.bucket=None;self.expiry=0;self.session=None
    def refresh(self):
        import oss2
        from oss2.http import Session
        logging.getLogger('oss2').setLevel(logging.WARNING)
        d=self.native.request('GET','/open/upload/get_token').get('data')
        if not isinstance(d,dict) or any(not isinstance(d.get(k),str) or not d[k] for k in ('endpoint','AccessKeyId','AccessKeySecret','SecurityToken','expiration')):
            raise ValueError('115上传凭证不完整')
        try:
            dt=datetime.fromisoformat(d['expiration'].replace('Z','+00:00'))
            if dt.tzinfo is None:dt=dt.replace(tzinfo=timezone.utc)
            expiry=dt.timestamp()
        except ValueError:raise ValueError('OSS凭证有效期格式异常') from None
        if expiry<=time.time()+30:raise ValueError('OSS上传凭证即将过期')
        # Never forward temporary credentials to redirect destinations or environment proxies.
        sess=Session();sess.session.trust_env=False
        request=sess.session.request
        def no_redirect(*a,**kw):
            kw['allow_redirects']=False
            return request(*a,**kw)
        sess.session.request=no_redirect
        if self.session is not None:self.session.session.close()
        self.session=sess
        self.bucket=oss2.Bucket(oss2.StsAuth(d['AccessKeyId'],d['AccessKeySecret'],d['SecurityToken']),endpoint_https(d['endpoint']),self.name,session=sess,connect_timeout=30,enable_crc=True)
        self.expiry=expiry
    def operation(self,fn,seconds=30):
        if self.bucket is None or time.time()+seconds+30>=self.expiry:self.refresh()
        try:return fn(self.bucket)
        except Exception as e:
            if getattr(e,'code',None)!='SecurityTokenExpired':raise
        self.refresh()
        return fn(self.bucket)
    def upload(self,p,fp,progress):
        from .gateway import fingerprint
        import oss2
        size=fp[2]
        if not size:raise ValueError('空文件不支持此上传协议')
        part=max(PART_MIN,((size+9999)//10000+1024*1024-1)//(1024*1024)*(1024*1024))
        if part>PART_MAX:raise ValueError('文件超过OSS分片限制')
        if fingerprint(p)!=fp:raise ValueError('本地文件已变化')
        try:
            upload_id=self.operation(lambda b:b.init_multipart_upload(self.key)).upload_id
            if not isinstance(upload_id,str) or not upload_id:raise ValueError('OSS分片初始化未确认')
            parts=[];offset=0
            with p.open('rb') as f:
                while offset<size:
                    if fingerprint(p)!=fp:raise ValueError('本地文件已变化')
                    n=min(part,size-offset);number=len(parts)+1
                    def send(bucket):
                        f.seek(offset)
                        reader=LimitedReader(f,n,self.rate,lambda x:progress(offset+x))
                        result=bucket.upload_part(self.key,upload_id,number,reader)
                        if reader.offset!=n or not result.etag:raise ValueError('OSS分片未完整确认')
                        return result
                    result=self.operation(send,seconds=n/self.rate)
                    parts.append(oss2.models.PartInfo(number,result.etag,size=n,part_crc=result.crc))
                    offset+=n
            if fingerprint(p)!=fp:raise ValueError('本地文件已变化')
            self.operation(lambda b:b.complete_multipart_upload(self.key,upload_id,parts,headers=self.headers))
            progress(size)
        finally:
            if self.session is not None:self.session.session.close()

class NativeCloud:
    """Adapter exposes the existing filesystem contract without an OpenList server."""
    direct=True
    public=''
    def __init__(self,values,tokens=None,transport=None):
        self.values=values;self.prefix=values['CLOUD_PREFIX']
        self.hosts=tuple(x.strip().lower() for x in values.get('CLOUD_HOSTS','').split(',') if x.strip())
        self.token=bool(values.get('PAN115_ACCESS_TOKEN') or (tokens and values.get('PAN115_REFRESH_TOKEN')))
        self.native=Native115(values.get('PAN115_ACCESS_TOKEN',''),values.get('PAN115_ROOT_CID',''),tokens=tokens,refresh=values.get('PAN115_REFRESH_TOKEN',''),transport=transport) if self.token and values.get('PAN115_ROOT_CID') else None
        self._uid=None;self._lock=threading.RLock()
    @property
    def base(self):
        with self._lock:
            if self.native is None:raise ValueError('请先配置115独立授权及根目录')
            if self._uid is None:
                d=self.native.request('GET','/open/user/info').get('data')
                uid=str(d.get('user_id','')) if isinstance(d,dict) else ''
                if not re.fullmatch(r'[1-9][0-9]*',uid):raise ValueError('无法确认115账户身份')
                self.native.bound_uid=uid;self._uid=uid
            return '115-native://'+self._uid+'/'+self.native.cid
    def ready(self):
        try:
            import oss2
            return bool(self.base)
        except Exception:return False
    def relative(self,path):
        from .gateway import parts
        prefix=parts(self.prefix);value=parts(path)
        if value[:len(prefix)]!=prefix:raise ValueError('云端路径越界')
        _=self.base
        return value[len(prefix):]
    @staticmethod
    def row(x):
        if str(x.get('aid','1'))!='1':raise ValueError('115文件不在正常状态')
        is_dir=str(x['fc'])=='0'
        if is_dir:return {'name':x['fn'],'is_dir':True,'size':0,'id':str(x['fid'])}
        size=x.get('fs')
        if type(size) is not int or size<0:raise ValueError('115文件大小无效')
        h=x.get('sha1','')
        return {'name':x['fn'],'is_dir':False,'size':size,'id':str(x['fid']),'pickcode':x.get('pc',''),
                'hash_info':{'sha1':h.lower()} if str(x.get('fta'))=='1' and isinstance(h,str) and SHA.fullmatch(h) else {}}
    def listing(self,path,page=1):
        cid=self.native.parent(self.relative(path))
        total,rows=self.native.list_page(cid,(page-1)*100)
        return {'total':total,'content':[self.row(x) for x in rows]}
    def get(self,path):
        seg=self.relative(path)
        if not seg:return {'is_dir':True,'size':0}
        row=self.native.entries(self.native.parent(seg[:-1])).get(seg[-1])
        if row is None:raise ValueError('115目标文件不存在')
        return self.row(row)
    def api(self,endpoint,body):
        if endpoint!='mkdir':raise ValueError('不支持的115操作')
        seg=self.relative(body['path'])
        if not seg:raise ValueError('无法创建根目录')
        cid=self.native.parent(seg[:-1])
        if seg[-1] in self.native.entries(cid):raise ValueError('115同名对象已存在')
        self.native.request('POST','/open/folder/add',data={'pid':cid,'file_name':seg[-1]})
        return {}
    def transfer(self,path,p,fp,digest,progress,rapid_only=False,rate=PAYLOAD_CAP):
        from .gateway import fingerprint
        seg=self.relative(path)
        if not seg:raise ValueError('115目标文件不能为空')
        cid=self.native.parent(seg[:-1]);name=seg[-1]
        old=self.native.entries(cid).get(name)
        if old is not None:
            if not native_matches(old,fp[2],digest):raise ValueError('115同名对象不同或未完成，禁止覆盖')
            return '115已有文件，完整性核验'
        info=self.native.initialize(cid,name,p,fp,digest)
        if info.get('status')==2:return '115原生秒传命中（未传文件内容）'
        if info.get('status')!=1:raise ValueError('115上传初始化状态未确认')
        if rapid_only:raise ValueError('115秒传未命中，未传文件内容')
        OSSUpload(self.native,info,min(rate,PAYLOAD_CAP)).upload(p,fp,progress)
        if fingerprint(p)!=fp:raise ValueError('本地文件已变化')
        return '115 OSS直连上传返回成功'
    def put(self,path,p,digest,progress,rate=PAYLOAD_CAP):
        from .gateway import fingerprint
        return self.transfer(path,p,fingerprint(p),digest,progress,rate=rate)
    def rapid_only(self,path,p,fp,digest):
        return self.transfer(path,p,fp,digest,lambda _:None,rapid_only=True)
    def link(self,path,metadata=None):
        # Existing cleanup uses a bounded HTTPS range comparison; no OpenList fallback.
        d=self.get(path) if metadata is None else metadata
        pc=d.get('pickcode')
        if d.get('is_dir') or not isinstance(pc,str) or not PICK.fullmatch(pc):raise ValueError('115文件提取码未确认')
        _=self.base
        raw=self.native.request('POST','/open/ufile/downurl',data={'pick_code':pc}).get('data')
        row=raw.get(d['id']) if isinstance(raw,dict) else None
        if not isinstance(row,dict) or row.get('pick_code')!=pc or row.get('file_size')!=d['size'] or str(row.get('sha1','')).lower()!=d.get('hash_info',{}).get('sha1'):
            raise ValueError('115下载文件身份未确认')
        link=row.get('url');url=link.get('url') if isinstance(link,dict) else None
        if not isinstance(url,str):raise ValueError('115未返回直链')
        u=urlsplit(url)
        if u.scheme!='https' or not u.hostname or u.username or u.password or u.fragment or not any(u.hostname==h or u.hostname.endswith('.'+h) for h in self.hosts):
            raise ValueError('115直链主机未授权')
        return url,'cloud_candidate'
