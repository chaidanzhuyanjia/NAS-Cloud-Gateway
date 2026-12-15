"""Native 115 filesystem and OSS transfer; OpenList is not contacted in this mode."""
import base64
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading
from functools import wraps
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .native115 import Native115, SHA, PICK, native_matches, RapidMiss, DirectoryChanged
from .settings import save

PAYLOAD_CAP = 112 * 1024  # Default 1 Mbps target, not a global ceiling.
PART_MIN = 8 * 1024 * 1024
PART_MAX = 5 * 1024 * 1024 * 1024

def rate_bytes(rate, enabled=True):
    """Scale the previous 1 Mbps payload budget, leaving protocol headroom."""
    if not enabled:return None
    n=int(rate)
    if not 1<=n<=1000000:raise ValueError('上传限速须为1至1000000 kbps')
    return n*PAYLOAD_CAP//1000

def configured_rate(values):
    return rate_bytes(values.get('UPLOAD_RATE_KBPS','1000'),values.get('UPLOAD_LIMIT_ENABLED','true')=='true')

class LimitedReader:
    """Return exactly the requested section length, with no accumulated idle burst."""
    def __init__(self, stream, size, rate, progress, sleep=None, clock=None):
        self.stream, self.size, self.rate, self.progress = stream,size,rate,progress
        self.offset=0
        self.sleep=sleep or time.sleep
        self.clock=clock or time.monotonic
        self.last=self.clock()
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
        if self.rate is not None:
            delay=max(0,n/self.rate-(self.clock()-self.last))
            if delay:self.sleep(delay)
        self.last=self.clock()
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

def upload_task_code(value):
    """Upload scheduling ID is opaque, not the 17-character playback pickcode."""
    return isinstance(value,str) and re.fullmatch(r'[!-~]{1,256}',value) is not None

def upload_identity(info,cid):
    """Validate scheduling identity, never log or display returned credentials."""
    pc,bucket,obj=info.get('pick_code'),info.get('bucket'),info.get('object')
    code=info.get('code')
    code=str(code) if type(code) is int and 0<=code<=999999999999 else 'unknown'
    suffix='（115调度码 '+code+'）'
    if info.get('target') not in (None,'','U_1_'+cid):
        raise ValueError('115上传调度目标不一致，禁止上传'+suffix)
    if pc is None or pc=='':
        raise ValueError('115未提供上传任务编号；请检查会员单文件限制、剩余容量或上传权限'+suffix)
    if not upload_task_code(pc):
        raise ValueError('115上传任务编号格式异常'+suffix)
    if not isinstance(bucket,str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,61}[a-z0-9]',bucket) or not isinstance(obj,str) or not obj or any(ord(c)<32 for c in obj):
        raise ValueError('115未提供有效OSS上传对象；未发送文件内容'+suffix)
    return pc,bucket,obj

class UploadJournal:
    """One checkpoint per account/root/target; refuse a changed local source."""
    def __init__(self,directory,identity,path,fp,digest):
        directory=Path(directory);directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        key=hashlib.sha256(json.dumps([identity,path],ensure_ascii=False).encode()).hexdigest()
        self.path=directory/(key+'.json')
        self.expected={'version':1,'identity':identity,'target':path,'fp':list(fp),'sha1':digest}
        self.data=None
        if self.path.exists():
            self.data=json.loads(self.path.read_text(encoding='utf-8'))
            if not isinstance(self.data,dict) or any(self.data.get(k)!=v for k,v in self.expected.items()):
                raise ValueError('该目标存在其他源文件的未完成上传记录，禁止覆盖')
    def write(self,**fields):
        self.data={**self.expected,**(self.data or {}),**fields}
        save(self.path,self.data)
        if hasattr(os,'O_DIRECTORY'):
            fd=os.open(self.path.parent,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
    def clear(self):
        self.path.unlink(missing_ok=True)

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
        if not isinstance(d,dict) or any(not isinstance(d.get(k),str) or not d[k] for k in ('endpoint','AccessKeyId','AccessKeySecret','SecurityToken')):
            raise ValueError('115上传凭证不完整')
        # The live 115 endpoint returns Expiration; older SDK fixtures use expiration.
        expiry_fields=[d[k] for k in ('Expiration','expiration') if k in d]
        if not expiry_fields or any(not isinstance(x,str) or not x for x in expiry_fields):
            raise ValueError('115上传凭证缺少有效期')
        try:
            expiries=[]
            for raw in expiry_fields:
                dt=datetime.fromisoformat(raw.replace('Z','+00:00'))
                if dt.tzinfo is None:dt=dt.replace(tzinfo=timezone.utc)
                expiries.append(dt.timestamp())
            if len(set(expiries))!=1:raise ValueError('conflicting expiration')
            expiry=expiries[0]
        except (ValueError,OverflowError,OSError):raise ValueError('OSS凭证有效期格式异常或不一致') from None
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
        if time.time()+seconds+15>=self.expiry:raise ValueError('当前分片预计耗时超过临时凭证有效期')
        try:return fn(self.bucket)
        except Exception as e:
            if getattr(e,'code',None)!='SecurityTokenExpired':raise
        self.refresh()
        if time.time()+seconds+15>=self.expiry:raise ValueError('当前分片预计耗时超过临时凭证有效期')
        return fn(self.bucket)
    def remote_parts(self,upload_id):
        rows={};marker=''
        for _ in range(11):
            result=self.operation(lambda b:b.list_parts(self.key,upload_id,marker=marker,max_parts=1000))
            for x in result.parts:
                if type(x.part_number) is not int or not 1<=x.part_number<=10000 or x.part_number in rows:
                    raise ValueError('OSS分片列表异常')
                rows[x.part_number]=x
            if not result.is_truncated:return rows
            next_marker=str(result.next_marker)
            if not next_marker.isdecimal() or int(next_marker)<=int(marker or '0'):
                raise ValueError('OSS分片分页异常')
            marker=next_marker
        raise ValueError('OSS分片列表超限')
    def upload(self,p,fp,progress,journal=None):
        from .gateway import fingerprint
        import oss2
        size=fp[2]
        if not size:raise ValueError('空文件不支持此上传协议')
        # Prefer 8 MiB, bounded by 10,000 parts; lower rates use smaller parts where possible.
        preferred=PART_MIN if self.rate is None else min(PART_MIN,max(1024*1024,self.rate*120))
        part=max(preferred,((size+9999)//10000+1024*1024-1)//(1024*1024)*(1024*1024))
        record=journal.data if journal else None
        if record and record.get('part_size'):part=record['part_size']
        if type(part) is not int or not 100*1024<=part<=PART_MAX or (size+part-1)//part>10000:
            raise ValueError('文件超过OSS分片限制')
        if fingerprint(p)!=fp:raise ValueError('本地文件已变化')
        try:
            if record and record.get('phase')=='parts':
                upload_id=record.get('upload_id')
                if not isinstance(upload_id,str) or not upload_id:raise ValueError('OSS续传编号无效')
                confirmed=record.get('parts')
                if not isinstance(confirmed,list):raise ValueError('OSS续传记录异常')
                remote=self.remote_parts(upload_id)
                offset=0;parts=[]
                for i,x in enumerate(confirmed,1):
                    r=remote.get(i);n=min(part,size-offset)
                    if n<=0 or x.get('number')!=i or x.get('size')!=n or not r or r.etag!=x.get('etag') or r.size!=n:
                        raise ValueError('OSS已上传分片与本地记录不一致，未重传')
                    parts.append(oss2.models.PartInfo(i,r.etag,size=n,part_crc=x.get('crc')))
                    offset+=n
                # An unjournaled next part can be overwritten under the same upload ID.
                if set(remote)-set(range(1,len(parts)+2)):
                    raise ValueError('OSS存在无法解释的分片，停止续传')
                progress(offset)
            else:
                if record and record.get('phase')!='new':raise ValueError('此前分片初始化结果不明确，禁止重复创建')
                def initialize_parts(bucket):
                    # operation obtains valid STS before this callback. A credential
                    # failure must leave phase=new; only an actual init attempt is uncertain.
                    if journal:journal.write(phase='initializing',part_size=part,parts=[])
                    return bucket.init_multipart_upload(self.key)
                upload_id=self.operation(initialize_parts).upload_id
                if not isinstance(upload_id,str) or not upload_id:raise ValueError('OSS分片初始化未确认')
                if journal:journal.write(phase='parts',upload_id=upload_id,parts=[])
                confirmed=[];parts=[];offset=0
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
                    result=self.operation(send,seconds=120 if self.rate is None else max(30,n/self.rate))
                    parts.append(oss2.models.PartInfo(number,result.etag,size=n,part_crc=result.crc))
                    confirmed.append({'number':number,'etag':result.etag,'size':n,'crc':result.crc})
                    if journal:journal.write(parts=confirmed)
                    offset+=n
            if fingerprint(p)!=fp:raise ValueError('本地文件已变化')
            if journal:journal.write(phase='completing')
            self.operation(lambda b:b.complete_multipart_upload(self.key,upload_id,parts,headers=self.headers))
            if journal:journal.write(phase='awaiting_verification')
            progress(size)
        finally:
            if self.session is not None:self.session.session.close()

def namespace_serialized(fn):
    @wraps(fn)
    def guarded(self,*args,**kwargs):
        with self._namespace_lock:return fn(self,*args,**kwargs)
    return guarded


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
        self._namespace_lock=threading.RLock();self._upload_lock=threading.Lock()
        self.journal_dir=tokens.path.with_name('direct-uploads') if tokens is not None else None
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
            _=self.base
            d=self.native.request('GET','/open/user/info').get('data')
            return isinstance(d,dict) and str(d.get('user_id',''))==self._uid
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
    @namespace_serialized
    def listing(self,path,page=1):
        seg=self.relative(path)
        cid=self.native.parent(seg,cached=True)
        try:total,rows=self.native.list_page(cid,(page-1)*100)
        except (ValueError,OSError):
            self.native.invalidate_paths()
            cid=self.native.parent(seg)
            total,rows=self.native.list_page(cid,(page-1)*100)
        return {'total':total,'content':[self.row(x) for x in rows]}
    @namespace_serialized
    def get(self,path):
        seg=self.relative(path)
        if not seg:return {'is_dir':True,'size':0}
        row=self.native.entries(self.native.parent(seg[:-1])).get(seg[-1])
        if row is None:raise ValueError('115目标文件不存在')
        return self.row(row)
    @namespace_serialized
    def api(self,endpoint,body):
        if endpoint!='mkdir':raise ValueError('不支持的115操作')
        seg=self.relative(body['path'])
        if not seg:raise ValueError('无法创建根目录')
        cid=self.native.parent(seg[:-1])
        if seg[-1] in self.native.entries(cid):raise ValueError('115同名对象已存在')
        self.native.invalidate_paths()
        self.native.request('POST','/open/folder/add',data={'pid':cid,'file_name':seg[-1]})
        return {}
    @namespace_serialized
    def ensure_parent(self,segments):
        cid=self.native.cid
        for name in segments:
            rows=self.native.entries(cid)
            if name not in rows:
                self.native.invalidate_paths()
                self.native.request('POST','/open/folder/add',data={'pid':cid,'file_name':name})
                rows=self.native.entries(cid)
            row=rows.get(name)
            if not row or str(row.get('fc'))!='0' or str(row.get('aid','1'))!='1':
                raise ValueError('无法确认目标文件夹')
            cid=str(row['fid'])
        self.native.remember_path(segments,cid)
        return cid
    @namespace_serialized
    def preflight(self,path,size,mode):
        seg=self.relative(path)
        if not seg:raise ValueError('115目标文件不能为空')
        if mode=='verify':
            d=self.get(path)
            if d.get('is_dir') or d.get('size')!=size:raise ValueError('云端大小不符或不是文件')
        else:
            try:cid=self.native.parent(seg[:-1],cached=True)
            except ValueError as exc:
                if str(exc)!='115目标目录不存在，请先创建':raise
                cid=self.ensure_parent(seg[:-1])
            def conflict(row):
                return row and (str(row.get('fc'))!='1' or (str(row.get('fta'))=='1' and row.get('fs')!=size))
            try:old=self.native.entries(cid).get(seg[-1])
            except DirectoryChanged:
                # entries() already exhausted the read-only retry budget.
                # Do not turn an inconclusive scan into a directory creation.
                raise
            except ValueError:
                self.native.invalidate_paths()
                cid=self.ensure_parent(seg[:-1])
                old=self.native.entries(cid).get(seg[-1])
            if conflict(old):
                # Cached directory may have moved; never block on a stale CID alone.
                cid=self.ensure_parent(seg[:-1])
                if conflict(self.native.entries(cid).get(seg[-1])):
                    raise ValueError('115同名对象类型或大小不同，禁止覆盖')
        # Transfer/get still rechecks remote state; preflight is not evidence.

    def journal(self,path,fp,digest):
        return UploadJournal(self.journal_dir,self.base,path,fp,digest) if self.journal_dir else None
    def transfer(self,path,p,fp,digest,progress,rapid_only=False,rate=PAYLOAD_CAP):
        from .gateway import fingerprint
        # Serialize namespace lookup/create/init, not the payload transfer.
        with self._namespace_lock:
            seg=self.relative(path)
            if not seg:raise ValueError('115目标文件不能为空')
            cid=self.ensure_parent(seg[:-1])
            name=seg[-1];journal=self.journal(path,fp,digest);record=journal.data if journal else None
            old=self.native.entries(cid).get(name)
            if old is not None and native_matches(old,fp[2],digest):
                return '115已有文件，完整性核验'
            if old is not None and (not record or str(old.get('fc'))!='1' or str(old.get('fta'))=='1' or old.get('pc')!=record.get('pick_code')):
                raise ValueError('115同名对象不同或未完成，禁止覆盖')
            if record:
                if rapid_only:
                    if record.get('phase')=='new' and record.get('rapid_miss') is True:
                        raise RapidMiss('已有未命中记录；未传文件内容，明确选择限速迁移可继续')
                    raise ValueError('已有分片上传记录，请使用自动迁移继续')
                if record.get('phase') in ('completing','awaiting_verification'):
                    return '此前分片完成请求已发送，仅重新核验'
                if record.get('phase') not in ('new','parts') or not upload_task_code(record.get('pick_code')):
                    raise ValueError('此前分片初始化结果不明确，未重新创建')
                info=self.native.request('POST','/open/upload/resume',data={'file_size':str(fp[2]),'target':'U_1_'+cid,'fileid':digest.upper(),'pick_code':record['pick_code']}).get('data')
                if not isinstance(info,dict) or info.get('bucket')!=record.get('bucket') or info.get('object')!=record.get('object') or info.get('pick_code')!=record['pick_code']:
                    raise ValueError('115续传对象与原记录不一致')
                upload_identity(info,cid)
            else:
                info=self.native.initialize(cid,name,p,fp,digest)
                if info.get('status')==2:return '115原生秒传命中（未传文件内容）'
                if info.get('status')!=1:raise ValueError('115上传初始化状态未确认')
                if rapid_only:
                    # init may create an unfinished cloud entry. Preserve its exact identity
                    # so a later, explicit upload can resume without replacing another file.
                    if journal:
                        try:pc,bucket,obj=upload_identity(info,cid)
                        except ValueError:pass # no safe identity to persist; no payload
                        else:journal.write(phase='new',rapid_miss=True,pick_code=pc,bucket=bucket,object=obj)
                    raise RapidMiss('115秒传未命中，未传文件内容')
            # Persist the cloud identity before waiting for the payload lane.
            # A restart while waiting must not lose a successful initialization.
            if journal and not record:
                pc,bucket,obj=upload_identity(info,cid)
                journal.write(phase='new',pick_code=pc,bucket=bucket,object=obj)
        # One actual payload stream preserves the configured total rate.
        with self._upload_lock:
            try:
                # A queued payload must read the current rate/permission when
                # the lane opens, not the settings from an earlier hash step.
                actual_rate=rate() if callable(rate) else rate
                upload=OSSUpload(self.native,info,actual_rate)
                upload.upload(p,fp,progress,journal=journal)
            except ValueError:raise
            except Exception as exc:
                from .gateway import log_safe_failure
                log_safe_failure('oss',exc)
                raise ValueError('OSS上传中断；源文件保留，请重新提交同一目标以续传或核验') from None
        if fingerprint(p)!=fp:raise ValueError('本地文件已变化')
        return '115 OSS直连上传返回成功'
    def confirm(self,path,size,digest,attempts=4):
        from .gateway import remote_sha1
        import httpx
        for i in range(attempts):
            try:
                d=self.get(path)
                if not d.get('is_dir') and d.get('size')==size and remote_sha1(d)==digest:return d
                if d.get('is_dir') or (remote_sha1(d) and remote_sha1(d)!=digest):raise ValueError('115同名文件内容不符')
            except DirectoryChanged:
                # Preserve the real cause; the scan already performed retries.
                # This must not be treated as missing data or trigger re-upload.
                raise
            except (ValueError,httpx.HTTPError,OSError):
                if i+1==attempts:raise ValueError('115文件完整性尚未确认；源文件保留') from None
            if i+1<attempts:time.sleep(1+i)
        raise ValueError('115文件完整性尚未确认；源文件保留')
    def finish(self,path,fp,digest):
        journal=self.journal(path,fp,digest)
        if journal and journal.data:journal.clear()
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
