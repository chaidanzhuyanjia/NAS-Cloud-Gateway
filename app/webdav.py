"""Read-only virtual WebDAV tree. Cloud GET uses the existing trusted redirect policy."""
from urllib.parse import quote
from xml.etree import ElementTree as ET
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

DAV='DAV:'
ET.register_namespace('D', DAV)


def tag(name): return '{'+DAV+'}'+name


def href(path, directory):
    result='/dav/' + '/'.join(quote(x,safe='') for x in path.split('/') if x)
    return result.rstrip('/')+'/' if directory else result


def properties(parent, path, name, directory, size):
    node=ET.SubElement(parent,tag('response'))
    ET.SubElement(node,tag('href')).text=href(path,directory)
    ps=ET.SubElement(node,tag('propstat')); p=ET.SubElement(ps,tag('prop'))
    ET.SubElement(p,tag('displayname')).text=name
    rt=ET.SubElement(p,tag('resourcetype'))
    if directory: ET.SubElement(rt,tag('collection'))
    else: ET.SubElement(p,tag('getcontentlength')).text=str(size)
    ET.SubElement(ps,tag('status')).text='HTTP/1.1 200 OK'


def tree(g, path, depth):
    from .gateway import parts, safe_local, cloudpath
    from .cloud_ops import directory_entries
    seg=parts(path)
    if not seg:
        return [('', 'NAS Cloud Gateway', True,0)]+([('local','local',True,0),('cloud','cloud',True,0)] if depth else [])
    source=seg[0]; rel='/'.join(seg[1:]); full='/'.join(seg)
    if source not in ('local','cloud'): raise HTTPException(404,'目录不存在')
    if source=='local':
        p=safe_local(g.root,rel)
        if not p.exists(): raise HTTPException(404,'文件不存在')
        directory=p.is_dir(); size=0 if directory else p.stat().st_size
        rows=[(full,seg[-1],directory,size)]
        if depth and directory:
            for x in g.local_list(rel): rows.append((full+'/'+x['name'],x['name'],x['is_dir'],x['size']))
        return rows
    cp=cloudpath(g.prefix,rel)
    if not rel:
        directory=True; size=0
    else:
        data=g.ol.get(cp)
        if not isinstance(data,dict) or type(data.get('is_dir')) is not bool: raise ValueError('无法确认云端文件类型')
        directory=data['is_dir']; size=data.get('size',0)
        if not directory and (type(size) is not int or size<0): raise ValueError('无法确认云端文件大小')
    rows=[(full,seg[-1],directory,size)]
    if depth and directory:
        for name,x in directory_entries(g.ol,cp).items():
            try: valid=parts(name)==[name]
            except ValueError: valid=False
            if valid:
                size=x.get('size',0)
                if not x['is_dir'] and (type(size) is not int or size<0): raise ValueError('无法确认云端文件大小')
                rows.append((full+'/'+name,name,x['is_dir'],size))
    return rows


def install(app,auth):
    from .gateway import download, parts
    router=APIRouter(dependencies=[Depends(auth)])
    headers={'DAV':'1','Allow':'OPTIONS, PROPFIND, GET, HEAD','MS-Author-Via':'DAV'}
    @router.api_route('/dav',methods=['OPTIONS','PROPFIND','GET','HEAD'])
    @router.api_route('/dav/{path:path}',methods=['OPTIONS','PROPFIND','GET','HEAD'])
    def dav(req:Request,path:str=''):
        if req.method=='OPTIONS': return Response(status_code=200,headers=headers)
        if req.method=='PROPFIND':
            depth=req.headers.get('depth','infinity')
            if depth not in ('0','1'): raise HTTPException(403,'只支持有限深度的目录访问')
            root=ET.Element(tag('multistatus'))
            for row in tree(req.app.state.g,path,int(depth)): properties(root,*row)
            return Response(ET.tostring(root,encoding='utf-8',xml_declaration=True),status_code=207,headers=headers,media_type='application/xml')
        seg=parts(path)
        if len(seg)<2 or seg[0] not in ('local','cloud'): raise HTTPException(405,'请通过 PROPFIND 浏览目录')
        return download(req,seg[0],'/'.join(seg[1:]))
    app.include_router(router)
