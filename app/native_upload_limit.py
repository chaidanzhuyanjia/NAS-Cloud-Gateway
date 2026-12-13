"""Report the 115 direct upload payload cap; no host network changes."""
from fastapi import APIRouter, Depends, Request
from .direct115 import rate_bytes

def install(app, auth):
    router = APIRouter(prefix='/api/egress', dependencies=[Depends(auth)])
    @router.get('')
    def status(req: Request):
        g=req.app.state.g
        rate=rate_bytes(g.settings['UPLOAD_RATE_KBPS'])
        return {'available':g.ol.ready(),'active':g.upload_enabled(),'scope':'115-direct',
                'rate_kib':round(rate/1024,2),'rate_kbps':round(rate*8/1000,2),
                'driver':'115 Open API → OSS','detail':'直连文件载荷限速；实际公网速率须实测'}
    app.include_router(router)
