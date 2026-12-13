"""Offline Chromium interaction smoke test with real ASGI test client and fake cloud."""
import hashlib
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect
from app.gateway import app, OpenList
from app.cleanup_tasks import CleanupTasks
from app.settings import DEFAULTS


def load_ui(page,client,auth):
    root=Path(__file__).resolve().parents[1]/'app'
    html=(root/'index.html').read_text().replace('<link rel="stylesheet" href="/ui.css">','').replace('<script src="/migration-ui.js" defer></script>','').replace('<script src="/ui.js" defer></script>','')
    def request(url,options):
        if not url.startswith('/') or url.startswith('//'): raise ValueError('test requests must be relative')
        method=options.get('method','GET'); headers=options.get('headers',{}); body=options.get('body')
        r=client.request(method,url,auth=auth,headers=headers,content=body)
        return {'status':r.status_code,'body':r.json()}
    page.expose_function('gatewayTestRequest',request)
    page.set_content(html)
    page.add_style_tag(content=(root/'ui.css').read_text())
    page.evaluate("() => {window.fetch = async (url, options={}) => {const r=await window.gatewayTestRequest(String(url),options);return {status:r.status,ok:r.status>=200&&r.status<300,json:async()=>r.body}}}")
    for name in ('migration-ui.js','ui.js'):
        page.add_script_tag(content=(root/name).read_text())


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp); media=root/'media'; (media/'TV').mkdir(parents=True); (media/'STRM').mkdir(); (media/'STRM2').mkdir()
        data=b'abcdef'; (media/'TV'/'a.mkv').write_bytes(data)
        (media/'STRM'/'a.strm').write_text('https://files.example/d/115/TV/a.mkv?sign=private')
        digest=hashlib.sha1(data).hexdigest()
        def listing(self,path,page=1):
            if path=='/115': return {'total':1,'content':[{'name':'TV','is_dir':True,'size':0}]}
            if path=='/115/TV': return {'total':1,'content':[{'name':'a.mkv','is_dir':False,'size':6}]}
            raise ValueError('unexpected directory')
        def get(self,path):
            if path=='/115/TV/a.mkv': return {'is_dir':False,'size':6,'hash_info':{'sha1':digest},'raw_url':'https://cloud.example/a?sign=private'}
            raise ValueError('unexpected file')
        env={'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'old','MEDIA_ROOT':str(media),'DB_PATH':str(root/'jobs.db'),'OPENLIST_URL':'http://openlist:5244','OPENLIST_TOKEN':'fake','CLOUD_PREFIX':'/115','CLOUD_HOSTS':'cloud.example','STRM_URL_PREFIX':'https://files.example/d/115/','UPLOAD_ENABLED':'false','EGRESS_LIMIT_VERIFIED':'false'}
        cfg={k:env.get(k,v) for k,v in DEFAULTS.items()}
        cleanup=CleanupTasks({'media_roots':{'TV':str(media/'TV')},'strm_root':str(media/'STRM'),'gateway_db':str(root/'jobs.db'),'qb_host_root':str(media),'services':cfg,'cleanup_enabled':True},root/'journal',handles_check=lambda fp:[])
        with patch.dict(os.environ,env), patch.object(OpenList,'listing',listing), patch.object(OpenList,'get',get), patch('app.cleanup_control.call',side_effect=cleanup.dispatch), patch.object(cleanup,'check_cloud',return_value=True), patch.object(cleanup,'check_playback',return_value=True), patch.object(cleanup,'check_qb',return_value=True), TestClient(app) as client:
            with sync_playwright() as pw:
                browser=pw.chromium.launch(executable_path=shutil.which('chromium'),args=['--no-sandbox'])
                ctx=browser.new_context(http_credentials={'username':'admin','password':'old'},viewport={'width':1280,'height':800}); page=ctx.new_page(); errors=[]; page.on('pageerror',lambda e:errors.append(str(e)))
                load_ui(page,client,('admin','old')); expect(page.locator('#entries')).to_contain_text('TV')
                page.get_by_role('button',name='▸ TV',exact=True).click(); expect(page.locator('#entries')).to_contain_text('a.mkv')
                page.locator('#entries .pickButton').click(); expect(page.locator('#migrationCount')).to_have_text('已选 1 项')
                page.locator('#cloud').click(); expect(page.locator('#path')).to_have_text('115 / 根目录'); page.get_by_role('button',name='▸ TV',exact=True).click(); expect(page.locator('#path')).to_have_text('115 / TV')
                page.locator('#chooseDestination').click(); expect(page.locator('#selectedDestination')).to_contain_text('TV'); expect(page.locator('#planMode')).to_have_value('verify'); expect(page.locator('#planMode option[value=rapid]')).to_be_disabled()
                page.locator('#previewPlan').click(); expect(page.locator('#planSummary')).to_contain_text('1 个文件'); page.locator('#planDetails summary').first.click(); expect(page.locator('#planRows')).to_contain_text('a.mkv')
                page.locator('#submitPlan').click(); expect(page.locator('#jobrows')).to_contain_text('核验通过',timeout=10000)
                page.locator('#jobrows').get_by_role('button',name='安全清理',exact=True).click(); expect(page.locator('#migrationEvidence')).to_contain_text('重新查询一致')
                page.locator('#runReview').click(); expect(page.locator('#reviewResult')).to_contain_text('STRM/a.strm'); expect(page.locator('#reviewResult')).to_contain_text('未执行清理')
                expect(page.locator('#cleanupPrepare')).to_be_enabled();page.locator('#cleanupPrepare').click()
                for _ in range(20):
                    page.locator('#cleanupStatus').click()
                    if 'ready' in page.locator('#cleanupJournal').inner_text():break
                    page.wait_for_timeout(100)
                expect(page.locator('#cleanupJournal')).to_contain_text('ready');expect(page.locator('#cleanupJournal')).to_contain_text(str(media/'TV'/'a.mkv'));expect(page.locator('#cleanupExecute')).to_be_disabled()
                for key in ('cleanupConfirmPaths','cleanupConfirmPlayback','cleanupConfirmWriters'):page.locator('#'+key).check()
                expect(page.locator('#cleanupExecute')).to_be_enabled();page.once('dialog',lambda d:d.accept());page.locator('#cleanupExecute').click()
                for _ in range(20):
                    page.locator('#cleanupStatus').click()
                    if 'complete' in page.locator('#cleanupJournal').inner_text():break
                    page.wait_for_timeout(100)
                expect(page.locator('#cleanupJournal')).to_contain_text('complete');assert not (media/'TV'/'a.mkv').exists()
                page.locator('nav button[data-tab="status"]').click(); expect(page.locator('#davAddress')).to_have_count(0); expect(page.locator('#statusrows')).to_contain_text('1000 kbps')
                page.locator('#checkMounts').click(); expect(page.locator('#mountRows')).to_contain_text('STRM')
                page.locator('nav button[data-tab="settings"]').click(); expect(page.locator('#accountUsername')).to_have_value('admin'); expect(page.locator('#cfg_UPLOAD_RATE_KBPS')).to_have_value('1000')
                page.locator('.advancedSettings summary').click(); page.locator('#cfg_UPLOAD_RATE_KBPS').fill('800'); page.locator('#cfg_STRM_SCAN_DIR').fill('STRM2'); page.locator('#saveSettings').click(); expect(page.locator('#notice')).to_have_text('配置已保存并生效')
                page.locator('#testSettings').click(); expect(page.locator('#settingsResult')).to_contain_text('目录 API 可用')
                page.locator('#accountUsername').fill('mine'); page.locator('#accountPassword').fill('7'); page.locator('#saveAccount').click(); expect(page.locator('#notice')).to_contain_text('账号已保存'); assert not errors, errors
                ctx.close(); mobile=browser.new_context(http_credentials={'username':'mine','password':'7'},viewport={'width':390,'height':844},is_mobile=True,has_touch=True); m=mobile.new_page(); m.on('pageerror',lambda e:errors.append(str(e))); load_ui(m,client,('mine','7')); expect(m.locator('#entries')).to_contain_text('TV'); m.locator('nav button[data-tab="settings"]').click(); expect(m.locator('#accountUsername')).to_have_value('mine'); expect(m.locator('#cfg_UPLOAD_RATE_KBPS')).to_have_value('800'); expect(m.locator('#cfg_STRM_SCAN_DIR')).to_have_value('STRM2'); assert m.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'mobile page horizontal overflow'; assert not errors, errors
                browser.close()
            cleanup.worker.shutdown(wait=True)
            print('Chromium desktop/mobile smoke PASS: login, files, migration, cloud review, cleanup plan/confirmation/temporary unlink, status, mounts, settings and account persistence')

if __name__=='__main__': main()
