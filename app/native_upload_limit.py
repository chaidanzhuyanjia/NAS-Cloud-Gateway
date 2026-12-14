"""Administrator-configured upload pacing; no host network changes."""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, StrictBool, Field
from .direct115 import configured_rate
from . import settings
from .maintenance import maintenance_lock

class LimitUpdate(BaseModel):
    enabled: StrictBool
    rate_kbps: int = Field(strict=True,ge=1,le=1000000)
    allow_upload: StrictBool | None = None

def report(g):
    values=g.settings
    rate=configured_rate(values)
    return {'enabled':rate is not None,'configured_kbps':int(values['UPLOAD_RATE_KBPS']),
            'rate_kib':None if rate is None else round(rate/1024,2),
            'rate_kbps':None if rate is None else round(rate*8/1000,2),
            'upload_allowed':g.allow_upload,'scope':'115-direct',
            'detail':'保存后下一次开始的文件上传生效；当前正在上传的文件沿用原设置。'}

def install(app,auth,mutation):
    router=APIRouter(prefix='/api/egress',dependencies=[Depends(auth)])
    @router.get('')
    def status(req:Request):
        return report(req.app.state.g)
    @router.put('',dependencies=[Depends(mutation)])
    def update(req:Request,data:LimitUpdate):
        with req.app.state.config_lock:
            g=req.app.state.g
            patch={'UPLOAD_LIMIT_ENABLED':'true' if data.enabled else 'false','UPLOAD_RATE_KBPS':str(data.rate_kbps)}
            if data.allow_upload is not None:patch['UPLOAD_ALLOWED']='true' if data.allow_upload else 'false'
            values=settings.merge(g.settings,patch)
            # Persist first. Do not reconstruct the cloud client, change authorization,
            # or interrupt an OSS multipart session. Each upload snapshots its rate.
            with maintenance_lock(req.app.state.settings_path,create=True):
                settings.save(req.app.state.settings_path,values)
                g.settings=values
                if data.allow_upload is not None:g.allow_upload=data.allow_upload
            return report(g)
    app.include_router(router)
