"""Native 115 Open Platform hash-only upload; never upload file content to OSS."""
import hashlib
import re
from urllib.parse import urlsplit, parse_qsl
import httpx

API = 'https://proapi.115.com'
SHA = re.compile(r'[0-9a-fA-F]{40}')
PICK = re.compile(r'[A-Za-z0-9]{17}')


class Native115:
    def __init__(self, token, root_cid, transport=None, tokens=None, refresh=""):
        if not (token or (tokens and refresh)) or not re.fullmatch(r'[0-9]+', root_cid):
            raise ValueError('请配置115开放平台 Access Token 和对应根目录 CID')
        self.token, self.cid, self.transport = token, root_cid, transport
        self.tokens, self.refresh = tokens, refresh

    def request(self, method, path, **kwargs):
        token = self.tokens.access(self.token,self.refresh,transport=self.transport) if self.tokens else self.token
        def send(t):
            with httpx.Client(transport=self.transport, timeout=30, follow_redirects=False, trust_env=False) as c:
                r = c.request(method, API+path, headers={'Authorization':'Bearer '+t}, **kwargs)
                if r.status_code == 401: return None, True
                r.raise_for_status(); d = r.json()
            code = str(d.get('code','')) if isinstance(d,dict) else ''
            return d, isinstance(d,dict) and d.get('state') is False and (code=='99' or code.startswith('401'))
        d, rejected = send(token)
        if rejected and self.tokens and self.refresh:
            new = self.tokens.access(self.token,self.refresh,rejected=token,transport=self.transport)
            # A write may have committed despite an invalid response; reconcile instead.
            if method != 'GET': raise ValueError('115写入响应未确认，已刷新授权，请重新查询目标')
            d, rejected = send(new)
        if rejected or not isinstance(d, dict) or d.get('state') is not True:
            raise ValueError('115开放平台请求失败或授权已失效')
        return d

    def entries(self, cid):
        rows, expected, ids = {}, None, set()
        for _ in range(10000):
            d = self.request('GET', '/open/ufile/files', params={'cid':cid,'offset':len(rows),'limit':100,'cur':1,'show_dir':1,'o':'file_name','asc':1})
            total, data = d.get('count'), d.get('data')
            if type(total) is not int or total < 0 or str(d.get('cid')) != cid or not isinstance(data, list):
                raise ValueError('115目录响应不完整')
            if expected is None: expected = total
            if total != expected or len(rows)+len(data)>total:
                raise ValueError('115目录扫描期间变化')
            for x in data:
                if not isinstance(x,dict): raise ValueError('115目录条目异常')
                name, fid = x.get('fn'), str(x.get('fid',''))
                if not isinstance(name,str) or not name or name in rows or fid in ids or not fid.isdecimal() or str(x.get('pid'))!=cid or str(x.get('fc')) not in ('0','1'):
                    raise ValueError('115目录条目或分页冲突')
                rows[name]=x; ids.add(fid)
            if len(rows)==total: return rows
            if not data: raise ValueError('115目录分页不完整')
        raise ValueError('115目录扫描超限')

    def parent(self, segments):
        cid=self.cid
        for part in segments:
            x=self.entries(cid).get(part)
            if not x or str(x.get('fc'))!='0': raise ValueError('115目标目录不存在，请先在OpenList创建')
            cid=str(x['fid'])
        return cid

    def find(self, relative):
        from .gateway import parts
        seg=parts(relative)
        if not seg: raise ValueError('请选择云端文件')
        return self.entries(self.parent(seg[:-1])).get(seg[-1])

    def rapid(self, cid, name, p, fp, digest):
        from .gateway import fingerprint
        if fingerprint(p)!=fp or fp[2]<=0 or not SHA.fullmatch(digest): raise ValueError('本地文件状态或哈希异常')
        with p.open('rb') as f:
            pre=hashlib.sha1(f.read(128*1024)).hexdigest().upper()
            form={'file_name':name,'file_size':str(fp[2]),'target':'U_1_'+cid,'fileid':digest.upper(),'preid':pre}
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
        if d.get('status')==2: return 'rapid_hit'
        if d.get('status')==1: return 'rapid_miss'
        raise ValueError('115秒传状态未确认，不重传')


def native_matches(row, size, digest):
    return bool(row and str(row.get('fc'))=='1' and str(row.get('fta'))=='1' and str(row.get('fs'))==str(size) and isinstance(row.get('sha1'),str) and row['sha1'].lower()==digest.lower())


def client_from(g):
    cfg=getattr(g,'settings',{})
    return Native115(cfg.get('PAN115_ACCESS_TOKEN',''),cfg.get('PAN115_ROOT_CID',''),tokens=getattr(g,'pan_tokens',None),refresh=cfg.get('PAN115_REFRESH_TOKEN',''))


def run_rapid(g, relative, p, fp, digest):
    from .gateway import parts, cloudpath, remote_sha1
    from .cloud_ops import directory_entries
    seg=parts(relative); native=client_from(g)
    cid=native.parent(seg[:-1]); name=seg[-1]
    cp=cloudpath(g.prefix,relative); parent=cp.rsplit('/',1)[0]
    # Check both views before writing. The configured CID must refer to the same account/root.
    ol=directory_entries(g.ol,parent); entries=native.entries(cid)
    if set(ol)!=set(entries) or any(x['is_dir']!=(str(entries[k].get('fc'))=='0') for k,x in ol.items()):
        raise ValueError('OpenList与115原生目标目录不一致，请检查CID及授权')
    if name in entries:
        if not native_matches(entries[name],fp[2],digest): raise ValueError('115同名文件内容不同，不覆盖')
        outcome='已有目标复核（未上传）'
    else:
        try: status=native.rapid(cid,name,p,fp,digest)
        except (httpx.HTTPError,ValueError,OSError): status='uncertain'
        if status=='rapid_miss': raise ValueError('115秒传未命中，未发送文件内容；可另行选择普通上传')
        outcome='115原生秒传命中（未发送文件内容）' if status=='rapid_hit' else '115秒传响应异常，查询确认（未重传）'
    if not native_matches(native.entries(cid).get(name),fp[2],digest): raise ValueError('115原生文件元数据未确认，请稍后重新核验')
    remote=g.ol.get(cp)
    if remote.get('is_dir') or remote.get('size')!=fp[2] or remote_sha1(remote)!=digest:
        raise ValueError('OpenList目标复核未通过')
    return outcome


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
