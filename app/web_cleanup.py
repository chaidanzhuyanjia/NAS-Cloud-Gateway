"""Authenticated bounded web bridge to the cleanup service."""
import json
import os
import socket
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel,Field,StrictBool

def call(message):
    path=os.environ.get('WEB_CLEANUP_SOCKET','')
    if not path:raise OSError('未连接清理服务')
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(15);s.connect(path);s.sendall(json.dumps(message).encode()+b'\n')
        with s.makefile('rb') as f:raw=f.readline(8*1024*1024+1)
    if not raw.endswith(b'\n') or len(raw)>8*1024*1024:raise OSError('清理响应异常')
    d=json.loads(raw)
    if d.get('ok') is not True:raise ValueError(d.get('detail','清理操作未确认'))
    return d['result']

class Action(BaseModel):
    action: Literal['preview','isolate','restore','release','bulk_release']
    ids: list[str] = Field(default_factory=list,max_length=50)
    batch: str = ''
    scope_count: int = Field(default=0,strict=True,ge=0,le=5000)
    scope_digest: str = Field(default='',max_length=64)
    writers_paused: StrictBool = False
    playback_confirmed: StrictBool = False
    confirmed: StrictBool = False
    request_id: str = Field(pattern=r'^[a-f0-9]{24}$')

def install(app,auth,mutation):
    router=APIRouter(prefix='/api/space',dependencies=[Depends(auth)])
    @router.get('')
    def status(req:Request,offset:int=0):
        if not 0<=offset<=1000000:raise ValueError('分页参数异常')
        try:
            result=call({'action':'status','offset':offset})
            if not result.get('busy'):
                req.app.state.g.store.reconcile_cleanup(result.get('job_states',{}))
            return result
        except (OSError,ValueError):return {'available':False,'busy':False,'operations':[],'batches':[],'batch_count':0,'job_states':{}}
    @router.get('/bulk-plan')
    def bulk_plan(req:Request):
        from .batch_cleanup import verified_scope
        ids,digest=verified_scope(req.app.state.g.store.path)
        return {'count':len(ids),'digest':digest}
    @router.post('',dependencies=[Depends(mutation)],status_code=202)
    def start(req:Request,data:Action):
        m={'action':data.action,'id':data.request_id}
        if data.action=='bulk_release':
            if not (data.confirmed and data.writers_paused and data.scope_count and len(data.scope_digest)==64):raise HTTPException(400,'须明确确认全部待释放任务及暂停写入')
            m.update(scope_count=data.scope_count,scope_digest=data.scope_digest,confirmed=True,writers_paused=True)
        elif data.action in ('preview','isolate'):m['ids']=data.ids
        else:m['batch']=data.batch
        if data.action!='preview':m['writers_paused']=data.writers_paused
        if data.action in ('isolate','release'):m['playback_confirmed']=data.playback_confirmed
        if data.action=='release':m['confirmed']=data.confirmed
        with req.app.state.config_lock:
            if data.action=='restore' and req.app.state.g.store.active_count():raise HTTPException(409,'恢复隔离文件前请先让迁移结束或取消排队任务')
            try:return call(m)
            except OSError:raise HTTPException(503,'清理连接未确认，请刷新任务页查看操作记录，不要重复提交') from None
            except ValueError as e:raise HTTPException(409,str(e)) from None
    app.include_router(router)
