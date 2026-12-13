"""Gateway-side narrow protocol; socket is fixed by deployment, never by web input."""
import json
import os
import socket
from contextlib import nullcontext
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from typing import Literal


def call_agent(message, path=None):
    path=path or os.environ.get('EGRESS_AGENT_SOCKET','')
    if not path: raise ValueError('宿主机限速代理未配置')
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(60); s.connect(path); s.sendall(json.dumps(message).encode()+b'\n')
        with s.makefile('rb') as f: raw=f.readline(131073)
    if len(raw)>131072 or not raw.endswith(b'\n'): raise ValueError('宿主机代理响应异常')
    data=json.loads(raw)
    if data.get('ok') is not True: raise ValueError(data.get('detail','宿主机限速操作失败'))
    return data['result']


MIGRATION_ENDPOINT = "http://migration-openlist:5244"


def migration_status():
    value=call_agent({'action':'status'})
    if not isinstance(value,dict) or value.get('scope')!='migration' or value.get('endpoint')!=MIGRATION_ENDPOINT:
        raise ValueError('整机限速已退役；请连接独立迁移上传实例')
    return value


def upload_policy_ready(endpoint):
    """Deployment attestation is checked separately; require live owned shaping too."""
    try:
        if endpoint!=MIGRATION_ENDPOINT: return False
        value=migration_status()
        addresses={x[4][0] for x in socket.getaddrinfo('migration-openlist',5244,type=socket.SOCK_STREAM)}
        return (addresses=={value.get('worker_ip')} and isinstance(value,dict) and value.get('available') is True
                and value.get('active') is True and value.get('foreign_policy') is False
                and type(value.get('rate_kbps')) is int and 0<value['rate_kbps']<=1000)
    except (OSError,ValueError,TypeError,AttributeError):
        return False


class Action(BaseModel):
    action: Literal['enable','disable']
    rate_kbps: int | None = None


def install(app,auth,mutation):
    router=APIRouter(prefix='/api/egress',dependencies=[Depends(auth)])
    @router.get('')
    def status():
        try: return migration_status()
        except (OSError,ValueError): return {'available':False,'active':False,'detail':'宿主机限速代理未连接或状态不可读'}
    @router.post('',dependencies=[Depends(mutation)])
    def change(req:Request,action:Action):
        message={'action':action.action}
        if action.action=='enable':
            if action.rate_kbps is None or not 1<=action.rate_kbps<=1000: raise HTTPException(400,'请输入1至1000 kbps')
            message['rate_kbps']=action.rate_kbps
        elif action.rate_kbps is not None: raise HTTPException(400,'停用操作不接受速率')
        with getattr(req.app.state,'config_lock',nullcontext()):
            g=getattr(req.app.state,'g',None)
            if g is not None and g.store.active_upload_count():
                raise HTTPException(409,'普通上传任务仍在排队或运行，暂不能变更公网限速')
            try:
                migration_status()
                return call_agent(message)
            except OSError: raise HTTPException(503,'宿主机限速代理不可用') from None
            except ValueError as e: raise HTTPException(409,str(e)) from None
    app.include_router(router)
