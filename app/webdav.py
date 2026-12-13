"""Read-only WebDAV tree; cloud GET uses the existing trusted redirect policy."""
import mimetypes
from datetime import datetime
from email.utils import formatdate
from urllib.parse import quote
from xml.etree import ElementTree as ET
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

DAV='DAV:'
ET.register_namespace('D', DAV)


def tag(name): return '{'+DAV+'}'+name


def href(path, directory):
    result='/dav/' + '/'.join(quote(x,safe='') for x in path.split('/') if x)
    return result.rstrip('/')+'/' if directory else result


def local_metadata(p):
    st=p.stat()
    return {'getlastmodified':formatdate(st.st_mtime,usegmt=True),
            'getetag':f'"{st.st_dev:x}-{st.st_ino:x}-{st.st_size:x}-{st.st_mtime_ns:x}"'}


def cloud_metadata(data):
    from .gateway import remote_sha1
    meta={};modified=data.get('modified')
    if isinstance(modified,str):
        try:
            d=datetime.fromisoformat(modified.replace('Z','+00:00'))
            if d.tzinfo is not None:meta['getlastmodified']=formatdate(d.timestamp(),usegmt=True)
        except (ValueError,OverflowError,OSError):pass
    h=remote_sha1(data)
    if h:meta['getetag']='"'+h+'"'
    return meta


def request_properties(raw):
    if not raw.strip():return 'allprop',[]
    if len(raw)>65536 or b'<!DOCTYPE' in raw.upper():raise ValueError('不支持该WebDAV XML请求')
    try:root=ET.fromstring(raw)
    except ET.ParseError:raise ValueError('WebDAV XML格式错误') from None
    if root.tag!=tag('propfind'):raise ValueError('WebDAV请求不是propfind')
    selectors=[x for x in root if x.tag in (tag('allprop'),tag('propname'),tag('prop'))]
    if len(selectors)!=1:raise ValueError('WebDAV属性请求无效')
    node=selectors[0]; mode=node.tag[len(DAV)+2:]
    names=list(dict.fromkeys(x.tag for x in node)) if mode=='prop' else []
    if mode=='allprop':
        for x in root.findall(tag('include')):names.extend(y.tag for y in x)
    return mode,names


def properties(parent, path, name, directory, size, meta, requested):
    node=ET.SubElement(parent,tag('response'))
    ET.SubElement(node,tag('href')).text=href(path,directory)
    known={tag('displayname'):name,tag('resourcetype'):None,**{tag(k):v for k,v in meta.items()}}
    if not directory:
        known[tag('getcontentlength')]=str(size)
        known[tag('getcontenttype')]=mimetypes.guess_type(name)[0] or 'application/octet-stream'
    mode,names=requested
    selected=list(dict.fromkeys([*known,*names])) if mode=='allprop' else (list(known) if mode=='propname' else names)
    for status,keys in (('200 OK',[k for k in selected if k in known]),('404 Not Found',[k for k in selected if k not in known])):
        if not keys:continue
        ps=ET.SubElement(node,tag('propstat')); p=ET.SubElement(ps,tag('prop'))
        for key in keys:
            e=ET.SubElement(p,key)
            if mode=='propname' or status!='200 OK':continue
            if key==tag('resourcetype') and directory:ET.SubElement(e,tag('collection'))
            else:e.text=known[key]
        ET.SubElement(ps,tag('status')).text='HTTP/1.1 '+status


def tree(g, path, depth):
    from .gateway import parts, safe_local, cloudpath
    from .cloud_ops import directory_entries
    seg=parts(path)
    if not seg:
        return [('', 'NAS Cloud Gateway', True,0,{})]+([('local','local',True,0,{}),('cloud','cloud',True,0,{})] if depth else [])
    source=seg[0]; rel='/'.join(seg[1:]); full='/'.join(seg)
    if source not in ('local','cloud'): raise HTTPException(404,'目录不存在')
    if source=='local':
        p=safe_local(g.root,rel)
        if not p.exists(): raise HTTPException(404,'文件不存在')
        directory=p.is_dir(); size=0 if directory else p.stat().st_size
        rows=[(full,seg[-1],directory,size,local_metadata(p))]
        if depth and directory:
            for x in g.local_list(rel):
                child=safe_local(g.root,'/'.join(filter(None,(rel,x['name']))))
                rows.append((full+'/'+x['name'],x['name'],x['is_dir'],x['size'],local_metadata(child)))
        return rows
    cp=cloudpath(g.prefix,rel);data={}
    if not rel:
        directory=True; size=0
    else:
        data=g.ol.get(cp)
        if not isinstance(data,dict) or type(data.get('is_dir')) is not bool: raise ValueError('无法确认云端文件类型')
        directory=data['is_dir']; size=data.get('size',0)
        if not directory and (type(size) is not int or size<0): raise ValueError('无法确认云端文件大小')
    rows=[(full,seg[-1],directory,size,cloud_metadata(data))]
    if depth and directory:
        for name,x in directory_entries(g.ol,cp).items():
            try: valid=parts(name)==[name]
            except ValueError: valid=False
            if valid:
                size=x.get('size',0)
                if not x['is_dir'] and (type(size) is not int or size<0): raise ValueError('无法确认云端文件大小')
                rows.append((full+'/'+name,name,x['is_dir'],size,cloud_metadata(x)))
    return rows


def install(app,auth):
    from .gateway import download, parts
    router=APIRouter(dependencies=[Depends(auth)])
    headers={'DAV':'1','Allow':'OPTIONS, PROPFIND, GET, HEAD','MS-Author-Via':'DAV'}
    @router.api_route('/dav',methods=['OPTIONS','PROPFIND','GET','HEAD'])
    @router.api_route('/dav/{path:path}',methods=['OPTIONS','PROPFIND','GET','HEAD'])
    async def dav(req:Request,path:str=''):
        if req.method=='OPTIONS': return Response(status_code=200,headers=headers)
        if req.method=='PROPFIND':
            depth=req.headers.get('depth','infinity')
            if depth not in ('0','1'):
                return Response(b'<D:error xmlns:D="DAV:"><D:propfind-finite-depth/></D:error>',status_code=403,headers=headers,media_type='application/xml')
            raw=bytearray()
            async for chunk in req.stream():
                if len(raw)+len(chunk)>65536:raise HTTPException(413,'WebDAV请求过大')
                raw.extend(chunk)
            requested=request_properties(bytes(raw)); root=ET.Element(tag('multistatus'))
            for row in await run_in_threadpool(tree,req.app.state.g,path,int(depth)):properties(root,*row,requested)
            return Response(ET.tostring(root,encoding='utf-8',xml_declaration=True),status_code=207,headers=headers,media_type='application/xml')
        seg=parts(path)
        if len(seg)<2 or seg[0] not in ('local','cloud'): raise HTTPException(405,'请通过 PROPFIND 浏览目录')
        response=await run_in_threadpool(download,req,seg[0],'/'.join(seg[1:]))
        if seg[0]=='cloud' and response.status_code==302:
            # Identifies an authenticated gateway hand-off, not proof of a direct CDN route.
            response.headers['X-NAS-Cloud-Gateway']='webdav-redirect-v1'
        return response
    app.include_router(router)
