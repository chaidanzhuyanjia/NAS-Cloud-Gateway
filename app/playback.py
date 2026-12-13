"""Read-only Emby session progression; never a deletion authorization."""
import time
from pathlib import PurePosixPath
import httpx


def observe(g, cloud, transport=None, sleeper=time.sleep):
    from .cleanup_review import associate
    cfg=g.settings
    base=cfg.get('EMBY_API_URL','').rstrip('/')
    token=cfg.get('EMBY_API_KEY','')
    prefix=cfg.get('EMBY_STRM_PATH_PREFIX','')
    result={'state':'unconfigured','matched_sessions':0,'methods':[],'detail':'需配置 Emby API 地址、API Key 和 STRM 目录映射；不影响现有 Emby 入口'}
    if not all((base,token,prefix)): return result
    association=associate(g,cloud,cfg['STRM_SCAN_DIR'])
    root=PurePosixPath(cfg['STRM_SCAN_DIR'])
    paths={str(PurePosixPath(prefix)/PurePosixPath(p).relative_to(root)) for p in association['matches']}
    if not paths: return {**result,'state':'not_observed','detail':'未找到与云端文件对应的 STRM'}
    def sample(client):
        r=client.get(base+'/Sessions');r.raise_for_status();rows=r.json()
        if not isinstance(rows,list): raise ValueError('会话响应异常')
        found={}
        for row in rows:
            item=row.get('NowPlayingItem') or {};play=row.get('PlayState') or {}
            if not isinstance(item,dict) or not isinstance(play,dict): continue
            if play.get('IsPaused') is not False: continue
            ident,source,session=item.get('Id'),play.get('MediaSourceId'),row.get('Id')
            pos=play.get('PositionTicks')
            if not all(isinstance(x,str) and x for x in (ident,source,session)) or type(pos) is not int or pos<0: continue
            path=item.get('Path')
            if not path:
                query={'Ids':ident,'Fields':'Path,MediaSources'}
                if row.get('UserId'): query['UserId']=row['UserId']
                r=client.get(base+'/Items',params=query);r.raise_for_status()
                items=r.json().get('Items',[])
                if len(items)!=1 or items[0].get('Id')!=ident: continue
                path=items[0].get('Path')
            if path not in paths: continue
            found[(session,ident,source,path)]=(pos,play.get('PlayMethod'))
        return found
    try:
        with httpx.Client(transport=transport,timeout=10,follow_redirects=False,trust_env=False,headers={'X-Emby-Token':token}) as client:
            before=sample(client)
            if before:
                sleeper(8)
                after=sample(client)
                advanced=[v for k,v in after.items() if k in before and v[0]>before[k][0]]
                if advanced:
                    return {'state':'progress_observed','matched_sessions':len(advanced),'methods':sorted({v[1] for v in advanced if v[1] in ('DirectPlay','DirectStream','Transcode')}),'detail':'已观察到对应 STRM 会话的客户端报告进度增加；不证明实际解码、115直连或允许删除'}
        return {**result,'state':'not_observed','detail':'未观察到同一 STRM 会话进度增加；请在播放期间检查'}
    except (httpx.HTTPError,ValueError,TypeError,KeyError,AttributeError):
        return {**result,'state':'unavailable','detail':'Emby 会话查询失败；不作为删除证据'}
