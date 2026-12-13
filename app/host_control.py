"""Gateway-side narrow protocol; socket is fixed by deployment, never by web input."""
import json
import os
import socket
from fastapi import APIRouter, Depends, HTTPException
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


class Action(BaseModel):
    action: Literal['enable','disable']
    rate_kbps: int | None = None


def install(app,auth,mutation):
    router=APIRouter(prefix='/api/egress',dependencies=[Depends(auth)])
    @router.get('')
    def status():
        try: return call_agent({'action':'status'})
        except (OSError,ValueError): return {'available':False,'active':False,'detail':'宿主机限速代理未连接或状态不可读'}
    @router.post('',dependencies=[Depends(mutation)])
    def change(action:Action):
        message={'action':action.action}
        if action.action=='enable':
            if action.rate_kbps is None: raise HTTPException(400,'请输入限速值')
            message['rate_kbps']=action.rate_kbps
        elif action.rate_kbps is not None: raise HTTPException(400,'停用操作不接受速率')
        try: return call_agent(message)
        except OSError: raise HTTPException(503,'宿主机限速代理不可用') from None
        except ValueError as e: raise HTTPException(409,str(e)) from None
    app.include_router(router)
