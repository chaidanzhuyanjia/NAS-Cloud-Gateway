"""Authenticated gateway-to-host cleanup protocol. No host paths accepted from web."""
import os
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool
from .host_control import call_agent


def call(message):
    path=os.environ.get('CLEANUP_AGENT_SOCKET','')
    if not path: raise OSError('清理代理未连接')
    return call_agent(message,path)


class Prepare(BaseModel):
    job: str = Field(pattern=r'^[a-f0-9]{24}$')


class Execute(BaseModel):
    id: str = Field(pattern=r'^[a-f0-9]{24}$')
    confirmed: StrictBool
    playback_confirmed: StrictBool
    writers_paused: StrictBool


def install(app,auth,mutation):
    router=APIRouter(prefix='/api/cleanup/tasks',dependencies=[Depends(auth)])
    @router.get('')
    def status():
        try: return call({'action':'status'})
        except (OSError,ValueError): return {'available':False,'enabled':False,'records':[]}
    def change(message):
        try: return call(message)
        except OSError: raise HTTPException(503,'宿主机清理代理不可用；请先读取现有记录，勿重复执行') from None
        except ValueError as e: raise HTTPException(409,str(e)) from None
    @router.post('/prepare',dependencies=[Depends(mutation)],status_code=202)
    def prepare(data:Prepare): return change({'action':'prepare','job':data.job})
    @router.post('/execute',dependencies=[Depends(mutation)],status_code=202)
    def execute(data:Execute): return change({'action':'execute',**data.model_dump()})
    app.include_router(router)
