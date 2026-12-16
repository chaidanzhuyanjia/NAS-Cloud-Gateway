'use strict';
const $=id=>document.getElementById(id);
const N=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e};
const B=(text,fn,cls)=>{const b=N('button',cls,text);b.type='button';b.onclick=fn;return b};
const q=o=>new URLSearchParams(o);
async function api(url,method='GET',body,signal){const opt={method,credentials:'same-origin',headers:{'X-Gateway-Browser':'1'}};if(signal)opt.signal=signal;if(method!=='GET'){Object.assign(opt.headers,{'Content-Type':'application/json','X-Gateway-Action':'1'});opt.body=JSON.stringify(body??{})}const r=await fetch(url,opt);if(r.status===401){location.replace('/');throw Error('登录已失效')}const d=await r.json();if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:'操作失败，请检查连接');return d}
function notice(text='',bad=false){$('notice').hidden=!text;$('notice').textContent=text;$('notice').classList.toggle('error',bad)}
function fail(e){notice(e.message||'操作未完成',true)}
const fmt=n=>!Number.isFinite(n)?'—':n>=1099511627776?(n/1099511627776).toFixed(2)+' TiB':n>=1073741824?(n/1073741824).toFixed(2)+' GiB':n>=1048576?(n/1048576).toFixed(1)+' MiB':n>=1024?(n/1024).toFixed(1)+' KiB':n+' B';
const leaf=p=>String(p).split('/').filter(Boolean).pop()||'根目录';
function title(p){const n=leaf(p).replace(/\s*[\[{(]tmdbid[-=:\s]*\d+[\]})]/ig,'').replace(/\.(mkv|mp4|avi|mov|m4v|ts|m2ts|nfo|jpg|jpeg|png|webp|srt|ass|ssa|sub|strm)$/i,'').trim();const m=n.match(/^(.+?)[. _-]+((?:19|20)\d{2})[. _-]+(?:(?:2160|1080|720)p|UHD|BluRay|WEB[-.]?DL)(?:[. _-]|$)/i);return m?m[1].replace(/\./g,' ')+' ('+m[2]+')':n}
function reqId(){return Array.from(crypto.getRandomValues(new Uint8Array(12)),x=>x.toString(16).padStart(2,'0')).join('')}
let tab='migration',cfg=null,limits=null,space=null;
let settingsGeneration=0,settingsReady=false,settingsDirty=false,settingsSaving=false,spaceRequest=null,spaceCheckedAt=0,spaceCheckedKey='';
let sources=new Set(),destination=null,plan=null,planPage=0,selectionPage=0,migrationBusy=false;
let pickerKind='source',sourcePath='',targetPath='',pickPath='',pickPage=1,localPage=0,pickRows=[],pickTotal=0,pickReady=false,pickGen=0;
const SIZE=24,JOB_SIZE=12;
let duplicateOnly=false;let group='working',jobOffset=0,spaceOffset=0,jobRows=[],selected=new Set(),taskBusy=false,taskRequest=null,taskReady=false,taskCounts=null,taskSignature='',previewId=null,spacePending=null,spaceSignature='';
const stage={queued:'排队中',hashing:'检查文件',uploading:'迁移中',verifying:'云端核验',verified:'核验通过',missed:'等待上传',blocked:'需处理',interrupted:'已中断',cancelled:'已取消',isolated:'已隔离',released:'已释放',seed_protected:'已迁移·保留做种',cleanup_review:'需核对'};
const categories=[['working','正在迁移'],['missed','等待上传'],['verified','待释放空间'],['isolation','隔离区'],['failed','迁移失败'],['history','已完成/保留']];
const mode=()=>document.querySelector('input[name=mode]:checked').value;
function go(t){if(t!==tab){settingsGeneration++;if(tab==='tasks'){abortTaskRead();abortSpaceRead();taskReady=false;space=null}}tab=t;for(const k of ['migration','tasks','settings'])$(k).hidden=k!==t;for(const b of document.querySelectorAll('nav button'))b.classList.toggle('active',b.dataset.tab===t);$('heading').textContent={migration:'迁移',tasks:'任务',settings:'设置'}[t];window.scrollTo(0,0);notice();refresh().catch(fail)}
async function refresh(){if(tab==='migration'){await readConfig();if(tab==='migration')renderMigration()}else if(tab==='tasks')await loadTasks();else await loadSettings()}
for(const b of document.querySelectorAll('nav button'))b.onclick=()=>go(b.dataset.tab);
$('refresh').onclick=()=>{if(tab==='tasks')loadTasks(true).catch(fail);else refresh().catch(fail)};
async function readConfig(){cfg=await api('/api/settings');const ready=!!cfg.cloud_identity;$('cloudStatus').textContent=ready?'115 已连接':'115 未连接';$('uploadMode').disabled=false;$('uploadModeHint').textContent=cfg.upload_enabled?'先秒传，未命中时按上传设置传输。':cfg.upload_allowed?'先检查115连接，再开始上传。':'先秒传；开始前可直接确认开启普通上传。';return cfg}
function invalidate(){plan=null;planPage=0;$('planPanel').hidden=true;renderMigration()}
function renderMigration(){
 const n=sources.size;$('sourceSummary').textContent=n?'已选 '+n+' 项':'选择影视文件';$('targetSummary').textContent=destination===null?'选择保存位置':(destination||'115 根目录');$('selectionDetails').hidden=!n;$('selectionCount').textContent=n?'('+n+')':'';
 $('browseSource').disabled=migrationBusy;$('browseTarget').disabled=migrationBusy;for(const radio of document.querySelectorAll('input[name=mode]'))radio.disabled=migrationBusy;$('includeExtras').disabled=migrationBusy;$('autoRelease').disabled=migrationBusy||mode()==='verify';$('autoDuplicate').disabled=migrationBusy||mode()==='verify';if(mode()==='verify'){$('autoRelease').checked=false;$('autoDuplicate').checked=false;}$('clearSources').disabled=migrationBusy;
 $('previewPlan').hidden=!!plan&&plan.count>0;$('submitPlan').hidden=!plan||!plan.count;
 const ready=cfg&&cfg.cloud_identity&&n&&destination!==null;
 $('previewPlan').disabled=!ready||migrationBusy;$('submitPlan').disabled=!ready||!plan?.count||migrationBusy;
 $('migrationHint').textContent=!cfg?.cloud_identity?'请先在设置中确认115授权':!n?'请选择群晖影视':destination===null?'请选择115保存位置':mode()==='upload'&&!cfg.upload_enabled?'开始前确认普通上传':plan?(plan.count?'确认后将加入迁移队列':'所选文件已在队列或符合做种跳过条件，无需重复迁移；如需检查云端请选择仅核验'):'检查文件及保存位置';
 renderSelection();
}
function renderSelection(){const el=$('selectedSources');el.replaceChildren();if(!$('selectionDetails').open)return;const list=[...sources];selectionPage=Math.min(selectionPage,Math.max(0,Math.ceil(list.length/20)-1));for(const p of list.slice(selectionPage*20,selectionPage*20+20)){const row=N('div','selectionLine');row.append(N('span','',title(p)),B('移除',()=>{sources.delete(p);invalidate()}));el.append(row)}if(list.length>20){const pager=N('div','pager');pager.append(B('上一页',()=>{selectionPage=Math.max(0,selectionPage-1);renderSelection()}),N('span','',(selectionPage+1)+' / '+Math.ceil(list.length/20)),B('下一页',()=>{selectionPage=Math.min(Math.ceil(list.length/20)-1,selectionPage+1);renderSelection()}));el.append(pager)}}
$('selectionDetails').ontoggle=renderSelection;$('clearSources').onclick=()=>{sources.clear();invalidate()};
for(const m of document.querySelectorAll('input[name=mode]'))m.onchange=invalidate;
$('includeExtras').onchange=invalidate;$('autoRelease').onchange=invalidate;$('autoDuplicate').onchange=invalidate;
function sourceAncestor(set,p){for(let i=p.lastIndexOf('/');i>0;i=p.lastIndexOf('/',i-1)){if(set.has(p.slice(0,i)))return true}return false}
function pickerPaths(rows){return rows.map(x=>[pickPath,x.name].filter(Boolean).join('/'))}
function updatePickerSelection(current,paths){
 const next=new Set(current),all=[...new Set(paths)];if(!all.length)return next;
 if(all.every(p=>next.has(p))){for(const p of all)next.delete(p)}
 else {for(const p of all)if(!sourceAncestor(next,p))next.add(p);for(const p of next)if(sourceAncestor(next,p))next.delete(p)}
 return next;
}
function applyPickerSelection(paths){try{sources=updatePickerSelection(sources,paths);$('pickerBulkHint').textContent='已迁移的做种文件在预览时自动跳过。';invalidate();renderPicker()}catch(e){$('pickerBulkHint').textContent=e.message;fail(e)}}
function choose(p){if(sourceAncestor(sources,p))return;applyPickerSelection([p])}
function updatePickerBulk(rows,shown){
 const all=pickerPaths(rows),page=pickerPaths(shown);
 const inherited=list=>list.length>0&&list.every(p=>sourceAncestor(sources,p));
 const checked=list=>list.length>0&&list.every(p=>sources.has(p));
 const allBtn=$('pickerSelectAll'),pageBtn=$('pickerSelectPage');
 allBtn.disabled=!pickReady||!all.length||inherited(all);
 pageBtn.disabled=!pickReady||!page.length||inherited(page);
 const filtered=!!$('fileSearch').value.trim(),scope=filtered?'搜索结果':'全部';
 allBtn.textContent=inherited(all)?'已包含在上级选择':(checked(all)?'取消全选':'全选')+scope+' '+all.length+' 项';
 pageBtn.textContent=inherited(page)?'已包含':checked(page)?'取消本页':'全选本页';
}
function openPicker(k){pickerKind=k;pickPath=k==='source'?sourcePath:targetPath;pickPage=1;localPage=0;$('fileSearch').value='';$('pickerTitle').textContent=k==='source'?'选择群晖影视':'选择115保存位置';$('pickerDone').textContent=k==='source'?'完成选择':'保存到这里';$('pickerSelectPage').hidden=k!=='source';$('pickerBulk').hidden=k!=='source';$('pickerBulkHint').textContent='已迁移的做种文件在预览时自动跳过。';if(!$('picker').open)$('picker').showModal();loadPicker().catch(fail)}
$('browseSource').onclick=()=>openPicker('source');$('browseTarget').onclick=()=>openPicker('target');$('closePicker').onclick=()=>$('picker').close();
function visibleFiles(){const s=$('fileSearch').value.toLocaleLowerCase().trim();return pickRows.filter(x=>(pickerKind==='source'||x.is_dir)&&x.name.toLocaleLowerCase().includes(s))}
function changeFolder(p){pickPath=p;pickPage=1;localPage=0;$('fileSearch').value='';loadPicker().catch(fail)}
async function loadPicker(){const gen=++pickGen;pickReady=false;pickRows=[];renderPicker();$('pickerPath').textContent=(pickerKind==='source'?'群晖':'115')+' / '+(pickPath||'根目录');$('up').disabled=!pickPath;try{const d=await api('/api/list?'+q({source:pickerKind==='source'?'local':'cloud',path:pickPath,page:pickPage}));if(gen!==pickGen||!$('picker').open)return;pickRows=d.content||[];pickTotal=typeof d.total==='number'?d.total:pickRows.length;pickReady=true;renderPicker()}catch(e){if(gen===pickGen)$('entries').replaceChildren(N('div','empty','目录读取失败，请关闭后重试'));throw e}}
function renderPicker(){const el=$('entries');el.replaceChildren();const rows=visibleFiles();localPage=Math.min(localPage,Math.max(0,Math.ceil(rows.length/SIZE)-1));const shown=rows.slice(localPage*SIZE,localPage*SIZE+SIZE);for(const x of shown){const p=[pickPath,x.name].filter(Boolean).join('/'),selected=sources.has(p),included=sourceAncestor(sources,p);const tile=N('div','fileTile'+(pickerKind==='source'&&(selected||included)?' selected':''));const btn=B('',()=>x.is_dir?changeFolder(p):choose(p),'tileMain');btn.title=x.name;btn.append(N('span',x.is_dir?'folderIcon':'documentIcon'),N('span','tileName',title(p)));if(!x.is_dir)btn.append(N('span','tileSize',fmt(x.size)));tile.append(btn);if(pickerKind==='source'){const b=B(selected||included?'✓':'+',()=>choose(p),'tileCheck');b.setAttribute('aria-pressed',String(selected||included));b.setAttribute('aria-label',(selected?'取消选择':'选择')+x.name);b.disabled=included;tile.append(b)}el.append(tile)}if(!shown.length)el.append(N('div','empty',pickReady?'当前页没有符合条件的文件':'正在读取…'));const pages=Math.max(1,Math.ceil(rows.length/SIZE));$('pickerPage').textContent=pickerKind==='source'?rows.length+' 项 · '+(localPage+1)+' / '+pages:'云端第 '+pickPage+' 页 · '+(localPage+1)+' / '+pages;$('prev').disabled=!pickReady||(!localPage&&(pickerKind==='source'||pickPage===1));$('next').disabled=!pickReady||((localPage+1)*SIZE>=rows.length&&(pickerKind==='source'||pickPage*100>=pickTotal));if(pickerKind==='source')updatePickerBulk(rows,shown);$('pickerCount').textContent=pickerKind==='source'?'已选 '+sources.size+' 项':'保存位置：'+leaf(pickPath);$('pickerDone').disabled=!pickReady}
$('fileSearch').oninput=()=>{localPage=0;renderPicker()};$('up').onclick=()=>changeFolder(pickPath.split('/').slice(0,-1).join('/'));
$('prev').onclick=()=>{if(localPage){localPage--;renderPicker()}else if(pickPage>1){pickPage--;loadPicker().catch(fail)}};
$('next').onclick=()=>{if((localPage+1)*SIZE<visibleFiles().length){localPage++;renderPicker()}else{pickPage++;localPage=0;loadPicker().catch(fail)}};
$('pickerSelectPage').onclick=()=>{if(pickerKind==='source'&&pickReady&&!$('pickerSelectPage').disabled)applyPickerSelection(pickerPaths(visibleFiles().slice(localPage*SIZE,localPage*SIZE+SIZE)))};
$('pickerSelectAll').onclick=()=>{if(pickerKind==='source'&&pickReady&&!$('pickerSelectAll').disabled)applyPickerSelection(pickerPaths(visibleFiles()))};
$('pickerDone').onclick=()=>{if(!pickReady)return;if(pickerKind==='source')sourcePath=pickPath;else{targetPath=pickPath;destination=pickPath}invalidate();$('picker').close()};
async function ensureUpload(){
 const c=await readConfig();if(c.upload_enabled)return c;
 if(!c.cloud_identity)throw Error('115连接未确认，请先检查授权');
 if(c.upload_allowed)throw Error('普通上传已开启，但115上传服务暂不可用，请检查连接');
 const l=await api('/api/egress');const hint=l.enabled?'当前限速 '+(l.configured_kbps/1000)+' Mbps。':'当前限速已关闭，可能占满上行带宽。';
 if(!await confirmAction('开启普通上传','仅在主动选择自动迁移或上传时发送文件内容。'+hint))return null;
 await api('/api/egress','PUT',{enabled:l.enabled,rate_kbps:l.configured_kbps,allow_upload:true});const updated=await readConfig();if(!updated.upload_enabled)throw Error('已保存上传许可，但115上传连接尚未就绪');return updated;
}
async function migrationWork(kind,data){
 const started=await api('/api/migration/'+kind+'/start','POST',data);
 for(;;){
  const w=await api('/api/migration/work/'+encodeURIComponent(started.id));
  if(w.state==='complete')return w.result;
  if(w.state==='failed')throw Error(w.detail||'后台操作失败');
  notice((kind==='plan'?'后台扫描中':'后台复核并提交中')+' · 已扫描 '+w.examined+' 项 · 待处理 '+w.count+' · 跳过做种 '+w.seed_skipped+' · 已在队列 '+w.active_skipped);
  await new Promise(resolve=>setTimeout(resolve,650));
 }
}
function planRequest(){return {sources:[...sources],destination,mode:mode(),include_extras:$('includeExtras').checked,auto_release:$('autoRelease').checked,auto_duplicate:$('autoDuplicate').checked}}
function drawPlan(){const el=$('planRows');el.replaceChildren();if(!plan.count)el.append(N('div','empty','没有需要重复迁移的文件。'));for(const x of plan.rows.slice(planPage*30,planPage*30+30)){const row=N('div','selectionLine');row.append(N('span','',x.local+' → '+x.cloud),N('span','muted',fmt(x.size)));el.append(row)}$('planPage').textContent=(planPage+1)+' / '+Math.max(1,Math.ceil(plan.rows.length/30));$('planPrev').disabled=planPage===0;$('planNext').disabled=(planPage+1)*30>=plan.rows.length}
$('planPrev').onclick=()=>{planPage--;drawPlan()};$('planNext').onclick=()=>{planPage++;drawPlan()};
$('previewPlan').onclick=async()=>{if(migrationBusy)return;migrationBusy=true;renderMigration();try{if(mode()==='upload'&&!await ensureUpload())return;const request=planRequest();const d=await migrationWork('plan',request);notice();if(JSON.stringify(request)!==JSON.stringify(planRequest()))return;plan={...d,request};$('planPanel').hidden=false;$('planSummary').textContent=d.count+' 个文件 · '+fmt(d.logical_bytes)+(d.skipped?' · 跳过 '+d.skipped+' 项':'')+(d.seed_skipped?' · 已迁移、保留做种 '+d.seed_skipped+' 项（不重复迁移）':'')+(d.active_skipped?' · 已在队列 '+d.active_skipped+' 项':'')+(d.count&&d.auto_release?' · 自动释放已开启':'')+(d.count&&d.auto_duplicate?' · 重复影片自动清理':'');drawPlan();$('planPanel').scrollIntoView({block:'nearest'})}catch(e){fail(e)}finally{migrationBusy=false;renderMigration()}};
$('submitPlan').onclick=async()=>{if(!plan?.count||migrationBusy)return;const data=plan;migrationBusy=true;renderMigration();try{const auto=data.request.auto_release||data.request.auto_duplicate;const scope=data.request.auto_release?'本次所有已核验且通过安全检查的影片':'本次目标位置已有相同内容且通过安全检查的影片';if(auto&&!await confirmAction('自动释放空间','每个文件完成核验后，将自动隔离并永久删除'+scope+'的本地文件，不再逐项确认。云端文件保留；做种文件完整保留，非做种的全部已确认影音硬链接也会清理。',['确认授权本次任务自动永久删除通过检查的本地影片','已暂停相关外部下载、整理和写入，并保持暂停直至自动释放结束'],true))return;const d=await migrationWork('submit',{...data.request,revision:data.revision,release_confirmed:auto,writers_paused:auto});sources.clear();$('autoRelease').checked=false;$('autoDuplicate').checked=false;invalidate();group='working';duplicateOnly=false;jobOffset=0;selected.clear();go('tasks');notice('已加入 '+d.ids.length+' 个迁移任务')}catch(e){invalidate();fail(e)}finally{migrationBusy=false;renderMigration()}};
function confirmAction(titleText,message,checks=[],danger=false){if($('confirmDialog').open)return Promise.resolve(false);return new Promise(resolve=>{const dialog=$('confirmDialog'),el=$('confirmItems');$('confirmTitle').textContent=titleText;$('confirmMessage').textContent=message;el.replaceChildren();const fields=checks.map(t=>{const l=N('label','check'),c=N('input');c.type='checkbox';l.append(c,N('span','',t));el.append(l);return c});const ok=$('confirmOk');ok.className=danger?'danger':'primary';ok.textContent=danger?'确认永久释放':'确认';const sync=()=>ok.disabled=!fields.every(c=>c.checked);fields.forEach(c=>c.onchange=sync);sync();let result=false;ok.onclick=()=>{if(!ok.disabled){result=true;dialog.close()}};$('confirmCancel').onclick=()=>dialog.close();dialog.onclose=()=>{dialog.onclose=null;resolve(result)};dialog.showModal()})}
function abortTaskRead(){if(taskRequest){taskRequest.controller.abort();taskRequest=null}}
function abortSpaceRead(){if(spaceRequest){spaceRequest.controller.abort();spaceRequest=null}spaceCheckedKey='';spaceCheckedAt=0}
function clearTaskView(){
 abortTaskRead();abortSpaceRead();taskReady=false;space=null;jobRows=[];taskSignature='';spaceSignature='';
 $('taskTitle').textContent=duplicateOnly?'云端已有 · 待选择':categories.find(x=>x[0]===group)[1];
 $('taskSummary').textContent='正在读取任务…';$('taskVisible').textContent='';$('taskPageStatus').textContent='正在同步群晖';
 $('taskRows').hidden=group==='isolation';$('taskRows').replaceChildren(N('div','empty','正在读取…'));
 $('taskActions').hidden=true;$('queueActions').hidden=true;$('spacePanel').hidden=true;$('taskPager').hidden=true;
 $('jobPrev').disabled=$('jobNext').disabled=true;
 $('spaceOperations').replaceChildren();$('spaceBatches').replaceChildren();
 if(taskCounts)drawCategories(taskCounts);
 updateSelection();
}
function setGroup(g,onlyDuplicates=false){
 if(taskBusy)return;
 if(g===group&&duplicateOnly===(g==='verified'&&onlyDuplicates)&&jobOffset===0&&spaceOffset===0&&taskReady)return;
 group=g;duplicateOnly=g==='verified'&&onlyDuplicates;jobOffset=spaceOffset=0;selected.clear();$('taskSearch').value='';
 clearTaskView();loadTasks().catch(fail)
}
const categoryNodes=new Map();
function drawCategories(counts){
 taskCounts=counts;
 const sum=k=>k.reduce((a,x)=>a+(counts[x]||0),0);
 const nums={working:sum(['queued','hashing','uploading','verifying']),missed:counts.missed||0,verified:counts.verified||0,isolation:sum(['isolated','cleanup_review']),failed:sum(['blocked','interrupted']),history:sum(['released','cancelled','seed_protected'])};
 const el=$('taskCategories');
 for(const [k,label] of categories){
  let entry=categoryNodes.get(k);
  if(!entry){const b=B('',()=>setGroup(k),'category'),count=N('strong','','0');b.append(count,N('span','',label));entry={b,count};categoryNodes.set(k,entry);el.append(b)}
  const n=String(nums[k]);if(entry.count.textContent!==n)entry.count.textContent=n;
  entry.b.classList.toggle('active',k===group);entry.b.setAttribute('aria-pressed',String(k===group))
 }
}
function hasActiveMigration(){return ['queued','hashing','uploading','verifying'].some(k=>(taskCounts?.[k]||0)>0)}
function updateSelection(){const failedTotal=(taskCounts?.blocked||0)+(taskCounts?.interrupted||0);$('selectAllFailed').hidden=group!=='failed';$('selectAllFailed').disabled=!taskReady||taskBusy||!failedTotal; $('selectAllFailed').textContent=selected.size&&selected.size===failedTotal?'清除全部选择':'全选全部 '+failedTotal+' 项';$('bulkRelease').hidden=group!=='verified'||duplicateOnly;$('bulkRelease').disabled=!taskReady||taskBusy||!space?.available||space?.busy||!!space?.readiness?.length||!(taskCounts?.verified>0);$('bulkRelease').textContent='清理全部 '+(taskCounts?.verified||0)+' 项';const list=shownJobs(jobRows).filter(x=>eligible(x));$('selectPage').checked=!!list.length&&list.every(x=>selected.has(x.id));$('taskSelected').textContent='已选 '+selected.size+' 项';$('taskPrimary').disabled=!taskReady||!selected.size||taskBusy||group==='verified'&&(!space?.available||space?.busy);$('selectPage').disabled=!taskReady||taskBusy||!list.length;$('retryRapid').disabled=!selected.size||taskBusy;$('retryRapid').hidden=group==='history'||group==='failed';$('retryVerify').disabled=!selected.size||taskBusy;$('archiveState').disabled=taskBusy;$('retryUpload').disabled=!selected.size||taskBusy;$('retryUpload').hidden=group==='history';$('retryRelease').hidden=!['missed','failed'].includes(group);$('retryRelease').disabled=!selected.size||taskBusy;$('deleteQuick').disabled=!selected.size||taskBusy}
function shownJobs(rows){const term=$('taskSearch').value.trim().toLocaleLowerCase();return rows.filter(x=>!term||(x.local+' '+x.cloud+' '+x.detail).toLocaleLowerCase().includes(term))}
function eligible(x){return ['verified','missed','blocked','interrupted','cancelled'].includes(x.state)&&['verified','missed','failed','history'].includes(group)}
function selectionLimit(){return group==='failed'?Infinity:50}
function toggleTask(x){if(taskBusy)return;if(selected.has(x.id))selected.delete(x.id);else if(selected.size<selectionLimit())selected.add(x.id);else{notice('每次最多处理'+selectionLimit()+'项',true);return}updateSelection()}
$('selectPage').onchange=()=>{const rows=shownJobs(jobRows).filter(eligible);if($('selectPage').checked){for(const x of rows){if(selected.size>=selectionLimit())break;selected.add(x.id)}}else for(const x of rows)selected.delete(x.id);taskSignature='';drawTasks(jobRows);updateSelection()};
$('selectAllFailed').onclick=async()=>{
 if(group!=='failed'||!taskReady||taskBusy)return;
 const total=(taskCounts?.blocked||0)+(taskCounts?.interrupted||0);
 if(selected.size&&selected.size===total){selected.clear();taskSignature='';drawTasks(jobRows);updateSelection();return}
 taskBusy=true;updateSelection();
 try{
  const d=await api('/api/jobs/failed-selection');
  if(tab!=='tasks'||group!=='failed')return;
  selected=new Set(d.ids);taskSignature='';drawTasks(jobRows);
  notice('已选全部 '+selected.size+' 条失败记录（含其他页）');
 }catch(e){fail(e)}
 finally{taskBusy=false;updateSelection()}
};
function removable(x){return ['blocked','interrupted','missed','cancelled'].includes(x.state)}
function taskDetail(x){
 $('detailTitle').textContent=title(x.local);const body=$('detailBody'),acts=$('detailActions');body.replaceChildren();acts.replaceChildren();
 body.append(N('p','muted',stage[x.state]||x.state),N('p','pathText',x.local+'\n→ '+x.cloud),N('p','',x.detail||'暂无详细信息'));
 const run=fn=>()=>{$('taskDetail').close();fn()};
 if(x.state==='queued')acts.append(B('取消排队',run(()=>action(async()=>{await api('/api/jobs/'+x.id+'/cancel','POST');notice('已取消')}))));
 if(x.state==='missed')acts.append(B('上传',run(()=>retry([x.id],'upload')),'primary'),B('上传并释放空间',run(()=>retry([x.id],'upload',true))));
 if(['blocked','interrupted'].includes(x.state))acts.append(B('重新秒传',run(()=>retry([x.id],'rapid'))),B('自动迁移',run(()=>retry([x.id],'upload'))),B('迁移并释放空间',run(()=>retry([x.id],'upload',true))),B('仅核验',run(()=>retry([x.id],'verify'))));
 if(x.state==='verified'){acts.append(B(x.duplicate_notice?'清理本地资源':'检查清理',run(()=>startPreview([x.id])),'primary'));if(x.duplicate_notice)acts.append(B('保留本地',run(()=>action(async()=>{await api('/api/jobs/'+x.id+'/keep-local','POST');selected.delete(x.id);notice('已保留本地文件')}))))}
 if(removable(x))acts.append(B('删除记录',run(()=>removeJobs({ids:[x.id]})),'deleteText'));
 $('taskDetail').showModal();
}
$('detailClose').onclick=()=>$('taskDetail').close();
$('taskSearch').oninput=()=>{drawTasks(jobRows);updateSelection()};
function drawTasks(rows){
 const el=$('taskRows');el.replaceChildren();const visible=shownJobs(rows);$('taskVisible').textContent=visible.length+' / '+rows.length+' 项';
 for(const x of visible){
  const card=N('article','taskTile'+(selected.has(x.id)?' selected':''));
  if(eligible(x)){const c=N('input','taskCheck');c.type='checkbox';c.checked=selected.has(x.id);c.setAttribute('aria-label','选择 '+leaf(x.local));c.onchange=()=>{toggleTask(x);c.checked=selected.has(x.id);card.classList.toggle('selected',c.checked)};card.append(c)}
  const open=B('',()=>taskDetail(x),'taskTileMain');open.title=leaf(x.local);
  const ext=leaf(x.local).split('.').pop().toUpperCase(),aux=/^(JPG|JPEG|PNG|WEBP|NFO|SRT|ASS|SSA|SUB|STRM)$/.test(ext);
  open.append(N('span','taskType',aux?ext:'影片'),N('strong','taskTileTitle',title(x.local)),N('small','tileSub',aux?title(x.local.split('/').slice(0,-1).join('/')):x.total?fmt(x.total):ext),N('span','taskTileState '+(['blocked','interrupted'].includes(x.state)?'warn':''),x.duplicate_notice?'云端已有 · 待选择':stage[x.state]||x.state));
  if(['blocked','interrupted'].includes(x.state)&&x.detail)open.append(N('small','taskFailure',x.detail));
  if(['hashing','uploading','verifying'].includes(x.state)){const p=N('progress');p.max=100;p.value=x.total?Math.min(100,x.done/x.total*100):0;open.append(p)}
  card.append(open);el.append(card);
 }
 if(!visible.length)el.append(N('div','empty',rows.length?'本页没有匹配任务':'暂无任务'));
}
async function action(fn){if(taskBusy)return;taskBusy=true;updateSelection();try{await fn()}catch(e){fail(e)}finally{taskBusy=false;taskSignature='';await loadTasks(true).catch(fail)}}
async function loadTasks(force=false){
 if(tab!=='tasks')return;
 const current=group,offset=jobOffset,dups=duplicateOnly,key=JSON.stringify([current,offset,dups]);
 if(taskRequest?.key===key&&!force)return;
 abortTaskRead();
 const controller=new AbortController(),request={key,controller};taskRequest=request;
 const timer=setTimeout(()=>controller.abort(),10000);
 const isCurrent=()=>tab==='tasks'&&taskRequest===request&&current===group&&offset===jobOffset&&dups===duplicateOnly;
 try{
 const d=await api('/api/jobs/page?'+q({state:dups?'duplicates':current==='isolation'?'isolated':current,limit:JOB_SIZE,offset}),'GET',undefined,controller.signal);
 if(!isCurrent())return;
 taskReady=true;$('taskPageStatus').textContent='已同步 · '+new Date().toLocaleTimeString('zh-CN',{hour12:false});const dupCount=d.duplicate_count||0;$('duplicateNotice').hidden=!dupCount&&!dups;$('duplicateSummary').textContent=dupCount+' 个云端已有相同影片，等待清理或保留';$('viewDuplicates').hidden=dups||!dupCount;$('viewAllVerified').hidden=!dups;const ar=d.auto_release||{},pending=ar.pending||0,sent=ar.sent||0;$('autoReleaseStatus').hidden=!(pending||sent);$('autoReleaseSummary').textContent='自动释放：'+pending+' 项等待核验或清理，'+sent+' 项已提交清理';$('cancelAutoRelease').disabled=!pending||taskBusy;drawCategories(d.counts);$('taskTitle').textContent=dups?'云端已有 · 待选择':categories.find(x=>x[0]===group)[1];$('taskSummary').textContent=dups?'已核对文件大小和SHA-1；请选择清理或保留。':group==='isolation'?'隔离不释放空间，确认无误后再永久释放。':group==='verified'?'云端已核验，可与其他迁移并行安全清理；冲突文件保留。':group==='missed'?'仅秒传未命中的文件，可选择上传。':group==='history'?'共 '+d.total+' 条 · 已释放 '+(d.counts.released||0)+' · 保留做种 '+(d.counts.seed_protected||0)+' · 已取消 '+(d.counts.cancelled||0):'共 '+d.total+' 条任务';if(group==='working')$('taskSummary').textContent='共 '+d.total+' 条 · '+((d.counts.hashing||0)+(d.counts.uploading||0)+(d.counts.verifying||0))+' 个处理中 / '+(d.migration_workers||2)+' 路 · '+(d.counts.queued||0)+' 排队'+(d.migration_load?' · '+({fixed:'固定并发',pressure:'负载保护',memory:'内存保护',sample_unavailable:'保守运行',observing:'低负载观察',low_load:'低负载提速',balanced:'均衡运行',default:'默认并发'}[d.migration_load.reason]||'固定并发'):'');$('queueActions').hidden=group!=='working';$('queuePause').textContent=d.paused?'继续队列':'暂停队列';$('queuePause').dataset.paused=String(d.paused);$('taskActions').hidden=!['verified','missed','failed','history'].includes(group);$('moreTaskActions').hidden=group==='verified';$('taskPrimary').textContent=group==='verified'?'检查并清理':group==='missed'?'上传所选':group==='failed'?'重新秒传':'重新核验';$('archiveState').hidden=!['missed','failed','history'].includes(group);$('deleteQuick').hidden=$('archiveState').hidden;$('taskSearch').closest('.taskFilter').hidden=group==='isolation';$('taskRows').hidden=group==='isolation';$('taskPager').hidden=group==='isolation';$('spacePanel').hidden=!['isolation','verified'].includes(group);if(offset>0&&d.total<=offset&&group!=='isolation'){jobOffset=Math.max(0,Math.floor(Math.max(0,d.total-1)/JOB_SIZE)*JOB_SIZE);clearTaskView();return loadTasks()}jobRows=d.rows;$('jobPrev').disabled=offset===0;$('jobNext').disabled=offset+JOB_SIZE>=d.total;$('jobPage').textContent=(Math.floor(offset/JOB_SIZE)+1)+' / '+Math.max(1,Math.ceil(d.total/JOB_SIZE));const sig=JSON.stringify([group,dups,d.rows]);if(sig!==taskSignature&&group!=='isolation'){taskSignature=sig;drawTasks(d.rows)}updateSelection();renderSpace();refreshTaskSpace(force)}catch(e){if(isCurrent()){ $('taskPageStatus').textContent='同步失败，点击刷新重试';if(!taskReady){$('taskSummary').textContent='任务读取失败';$('taskRows').replaceChildren(B('重新读取',()=>loadTasks(true).catch(fail)));}else {$('taskPageStatus').textContent='显示上次数据 · 同步失败，点击刷新';} }}finally{clearTimeout(timer);if(taskRequest===request)taskRequest=null}}
$('viewDuplicates').onclick=()=>setGroup('verified',true);$('viewAllVerified').onclick=()=>setGroup('verified');
$('jobPrev').onclick=()=>{if(taskBusy||!taskReady)return;$('taskSearch').value='';jobOffset=Math.max(0,jobOffset-JOB_SIZE);clearTaskView();loadTasks().catch(fail)};$('jobNext').onclick=()=>{if(taskBusy||!taskReady)return;$('taskSearch').value='';jobOffset+=JOB_SIZE;clearTaskView();loadTasks().catch(fail)};
$('cancelAutoRelease').onclick=async()=>{if(await confirmAction('取消待执行释放','已提交清理的文件可能正在释放；仅取消尚未提交的自动释放任务。'))action(async()=>{const d=await api('/api/jobs/cancel-auto-release','POST');notice('已取消 '+d.cancelled+' 项待执行释放')})};
$('queuePause').onclick=()=>action(async()=>{const paused=$('queuePause').dataset.paused!=='true';await api('/api/jobs/queue','POST',{paused});notice(paused?'当前文件结束后暂停':'队列已恢复')});
$('cancelQueued').onclick=async()=>{if(await confirmAction('取消排队','当前运行的文件不会被强制中断。'))action(async()=>{const d=await api('/api/jobs/cancel-queued','POST');notice('已取消 '+d.cancelled+' 条')})};
async function retry(ids,kind,auto=false){if(!ids.length||taskBusy)return;const failedOnly=group==='failed';const labels={upload:'上传',rapid:'重新秒传',verify:'重新核验',original:'按原方式重试（原上传任务可能上传文件）'};
 if(auto){
  if(!await confirmAction('迁移并自动释放空间','本次选中的 '+ids.length+' 个文件将重新迁移；文件核验后，通过全部检查的影片自动永久释放本地空间，做种文件保留，非做种且全部确认的影音硬链接一并清理。',['确认本次自动永久删除通过安全检查的本地影片','已暂停相关外部下载、整理及写入，并保持暂停直至结束'],true))return;
 }else if(!await confirmAction(labels[kind],'将对选中的 '+ids.length+' 个文件执行'+labels[kind]+'，不会删除本地文件。'))return;
 action(async()=>{const c=kind==='upload'?await ensureUpload():await readConfig();if(!c)return;const d=await api('/api/jobs/retry-selected','POST',{ids,mode:kind,failed_only:failedOnly,expected_base:c.cloud_identity,expected_prefix:c.values.CLOUD_PREFIX,auto_release:auto,release_confirmed:auto,writers_paused:auto});selected.clear();notice('已提交 '+d.ids.length+' 条任务'+(auto&&d.ids.length?'，含自动释放授权':'')+(d.superseded?'；'+d.superseded+' 条已有更新记录，保留未重试':'')+(d.unavailable?'；'+d.unavailable+' 条本地文件或路径不可用，保留未重试':''))})
}
$('taskPrimary').onclick=()=>{const ids=[...selected];if(group==='verified')startPreview(ids);else retry(ids,group==='missed'?'upload':group==='failed'?'rapid':'verify')};
$('retryRapid').onclick=()=>retry([...selected],'rapid');$('retryVerify').onclick=()=>retry([...selected],'verify');
async function removeJobs(payload){
 if(taskBusy)return;
 const message=payload.ids?'删除选中的 '+payload.ids.length+' 条任务记录？':'清空此分类全部可删除的任务记录（包括其他页）？';
 if(!await confirmAction('删除任务记录',message+' 不删除群晖或115文件；续传与核验证据保留。'))return;
 action(async()=>{const d=await api('/api/jobs/remove-records','POST',payload);selected.clear();jobOffset=0;notice('已删除 '+d.removed+' 条任务记录')});
}
$('deleteQuick').onclick=()=>removeJobs({ids:[...selected]});$('retryUpload').onclick=()=>retry([...selected],'upload');$('retryRelease').onclick=()=>retry([...selected],'upload',true);
$('archiveState').onclick=()=>removeJobs({group});
const cleanLabels={bulk_release:'批量释放空间',auto_release:'自动释放空间',preview:'安全预检',isolate:'移动到隔离区',restore:'恢复原位置',release:'永久释放空间'};
const batchLabels={isolated:'已隔离，可恢复',interrupted:'隔离中断，请恢复',moving:'隔离中断，请恢复',restoring:'恢复中断，可继续',restored:'已恢复',released:'已释放',releasing:'释放中断，需核对',release_interrupted:'部分释放，需核对',unknown:'状态不明'};
async function spaceStart(payload){if(spacePending||taskBusy)return;spacePending={...payload,request_id:reqId()};taskBusy=true;try{const d=await api('/api/space','POST',spacePending);if(['preview','bulk_release'].includes(payload.action))previewId=d.id;else {previewId=null;group='isolation';duplicateOnly=false;jobOffset=spaceOffset=0;selected.clear();clearTaskView()}notice(cleanLabels[payload.action]+'已提交，可在任务页查看进度');spacePending=null}catch(e){fail(e);notice(e.message.includes('请先让迁移结束')?'手动清理需等待迁移队列结束；本次未提交清理。':'请求未确认，请刷新任务页查看记录。'+e.message,true);if(['preview','bulk_release'].includes(payload.action))previewId=spacePending.request_id;spacePending=null}finally{taskBusy=false;spaceSignature='';taskSignature='';await loadTasks(true).catch(fail)}}
async function refreshTaskSpace(force=false){
 if(tab!=='tasks')return;
 const relevant=['verified','isolation'].includes(group),active=(taskCounts?.queued||0)+(taskCounts?.hashing||0)+(taskCounts?.uploading||0)+(taskCounts?.verifying||0);
 // During migration, non-cleanup views do not need to scan isolation manifests.
 if(!relevant&&active&&!force)return;
 const offset=spaceOffset,initialGroup=group,key=JSON.stringify([initialGroup,offset]);
 if(spaceRequest?.key===key)return;
 if(!force&&spaceCheckedKey===key&&Date.now()-spaceCheckedAt<(relevant?8000:20000))return;
 abortSpaceRead();
 const controller=new AbortController(),request={key,controller};spaceRequest=request;spaceCheckedKey=key;spaceCheckedAt=Date.now();
 const timer=setTimeout(()=>controller.abort(),18000);
 const isCurrent=()=>tab==='tasks'&&spaceRequest===request&&offset===spaceOffset&&initialGroup===group;
 try{const result=await api('/api/space?'+q({offset}),'GET',undefined,controller.signal);if(!isCurrent())return;space=result;updateSelection();renderSpace()}
 catch(e){if(isCurrent()){space=null;$('spaceStatus').textContent='清理服务暂不可读取；任务进度仍正常更新。';$('spaceOperations').replaceChildren();$('spaceBatches').replaceChildren();$('spacePager').hidden=true;spaceSignature='';updateSelection()}}
 finally{clearTimeout(timer);if(spaceRequest===request)spaceRequest=null}
}
$('bulkRelease').onclick=async()=>{
 if($('bulkRelease').disabled)return;
 taskBusy=true;updateSelection();
 let payload=null;
 try{
  const plan=await api('/api/space/bulk-plan');
  if(!plan.count){notice('暂无待释放文件');return}
  if(await confirmAction('清理全部 '+plan.count+' 项','将后台逐项核验、隔离并永久删除符合条件的本地影视，不限于当前页。做种文件保留；非做种且全部确认的影音硬链接一并清理。STRM或云端读取未通过的文件将保留。云端文件不会删除。',['确认清理整个待释放列表（包括之前选择保留的已核验任务）','相关外部下载、整理与写入已暂停，并保持暂停直至完成'],true))
   payload={action:'bulk_release',scope_count:plan.count,scope_digest:plan.digest,writers_paused:true,confirmed:true};
 }catch(e){fail(e)}
 finally{taskBusy=false;updateSelection()}
 if(payload)await spaceStart(payload);
};
function startPreview(ids){if(!ids.length)return;if(!space?.available){notice('清理服务未连接，请在设置中查看状态',true);return}if(space.busy){notice('已有清理操作正在进行',true);return}if((space.readiness||[]).length){notice('请先在设置中完善：'+space.readiness.join('；'),true);return}spaceStart({action:'preview',ids})}
function renderSpace(){const p=$('spacePanel');if(p.hidden||!space)return;$('spaceStatus').textContent=!space.available?'清理服务未连接。迁移及核验仍可使用。':space.busy?'安全清理独立处理中；可继续迁移其他影片，请勿启动外部下载或整理。':(space.readiness||[]).length?'待完善：'+space.readiness.join('；'):'清理服务已连接，实际检查在提交后执行';const sig=JSON.stringify([group,space,previewId]);if(sig===spaceSignature)return;spaceSignature=sig;const ops=$('spaceOperations'),batches=$('spaceBatches');ops.replaceChildren();batches.replaceChildren();$('spacePager').hidden=true;if(!space.available)return;
 const op=space.operations.find(x=>x.id===previewId)||(group==='verified'?space.operations.find(x=>['preview','bulk_release'].includes(x.action)):null);if(group==='verified'&&op){const card=N('div','taskCard');card.append(N('strong','',cleanLabels[op.action]+' · '+(op.state==='running'?'处理中':op.state==='complete'?'完成':'未完成')),N('p','muted',op.detail));if(op.action==='bulk_release'){if(op.logical_released_bytes)card.append(N('p','muted','已清理文件逻辑大小 '+fmt(op.logical_released_bytes)+'；文件系统空闲变化 '+fmt(op.observed_free_bytes_delta)+'（受快照及其他活动影响）'));if(op.total){const progress=N('progress');progress.max=op.total;progress.value=op.processed||0;card.append(progress)}for(const [reason,n] of Object.entries(op.reasons||{}))card.append(N('p','muted',n+' 项 · '+reason));if(op.rows?.length){const details=N('details');details.append(N('summary','','查看最近处理结果'));for(const row of op.rows){const line=N('div','selectionLine');line.append(N('span','',title(row.local)),N('span',['released','seed_protected'].includes(row.state)?'good':'warn',row.detail||row.state));details.append(line)}card.append(details)}}else if(op.rows){const good=op.rows.filter(x=>x.state==='candidate'&&!space.job_states?.[x.id]);for(const row of op.rows){const line=N('div','selectionLine');line.append(N('span','',title(row.local)),N('span',row.state==='candidate'?'good':'warn',row.state==='candidate'?(good.some(x=>x.id===row.id)?'可隔离':'已处理或需重新核验'):row.detail||'未通过'));card.append(line)}const btn=B('隔离通过的 '+good.length+' 项',async()=>{if(await confirmAction('移动到隔离区','将移动通过检查的本地影视及其全部已确认非做种影音硬链接，不会永久删除或释放空间。',[ '已通过Emby或115确认这些影视可播放','相关下载、整理和写入已经暂停，并保持暂停直到完成' ]))spaceStart({action:'isolate',ids:good.map(x=>x.id),writers_paused:true,playback_confirmed:true})},'primary');btn.disabled=!good.length||space.busy||taskBusy;card.append(btn)}ops.append(card)}
 if(group==='isolation'){for(const op of space.operations.filter(x=>x.action!=='preview').slice(0,3)){const card=N('div','taskCard');card.append(N('strong','',cleanLabels[op.action]+' · '+(op.state==='running'?'处理中':op.state==='complete'?'已完成':'未完成')),N('span','muted',op.detail));ops.append(card)}for(const x of space.batches){const card=N('article','taskCard');card.append(N('strong','',batchLabels[x.state]||x.state),N('small','muted',x.items.length+' 个影视 · '+fmt(x.bytes)));const details=N('details');details.append(N('summary','','查看影视'),N('div','batchNames',x.items.map(y=>title(y.local)).join('；')));card.append(details);if(x.state==='released')card.append(N('p','spaceNote','本批次逻辑文件大小 '+fmt(x.bytes)+'；文件系统空闲变化 '+fmt(x.observed_free_bytes_delta)+'（含快照和其他活动影响）'));const actions=N('div','toolbar');if(['isolated','interrupted','moving','restoring'].includes(x.state)){const b=B('恢复',async()=>{if(await confirmAction('恢复原位置','把隔离文件移回原目录，不覆盖已存在文件。',['已暂停相关外部下载、整理及写入']))spaceStart({action:'restore',batch:x.id,writers_paused:true})});b.disabled=space.busy;actions.append(b)}if(x.state==='isolated'){const b=B('释放空间',async()=>{if(await confirmAction('永久释放空间','将永久删除此批次隔离文件，操作不可撤销；云端文件不会被删除。',['已确认本批次云端影视可正常播放','已暂停相关外部下载、整理和写入，并保持暂停','已核对这一批次，确认永久删除本地隔离文件'],true))spaceStart({action:'release',batch:x.id,writers_paused:true,playback_confirmed:true,confirmed:true})},'danger');b.disabled=space.busy;actions.append(b)}if(actions.children.length)card.append(actions);batches.append(card)}if(!space.batches.length)batches.append(N('div','empty','隔离区暂无文件'))}
 $('spacePager').hidden=group!=='isolation';$('spacePrev').disabled=spaceOffset===0;$('spaceNext').disabled=spaceOffset+20>=space.batch_count;$('spacePage').textContent=(Math.floor(spaceOffset/20)+1)+' / '+Math.max(1,Math.ceil(space.batch_count/20));
}
function changeSpacePage(offset){if(taskBusy)return;spaceOffset=Math.max(0,offset);abortSpaceRead();space=null;spaceSignature='';$('spaceStatus').textContent='正在读取隔离记录…';$('spaceOperations').replaceChildren();$('spaceBatches').replaceChildren();$('spacePager').hidden=true;refreshTaskSpace(true)}
$('spacePrev').onclick=()=>changeSpacePage(spaceOffset-20);$('spaceNext').onclick=()=>changeSpacePage(spaceOffset+20);
const advanced=[['CLOUD_PREFIX','云端逻辑根目录'],['CLOUD_HOSTS','可信下载域名'],['STRM_SCAN_DIR','STRM扫描目录'],['MP_STRM_ENDPOINT','MoviePilot播放接口'],['STRM_URL_PREFIX','STRM路径前缀'],['EMBY_API_URL','Emby地址'],['EMBY_API_KEY','Emby API Key',true],['EMBY_STRM_PATH_PREFIX','Emby媒体目录'],['QB_URL','qBittorrent地址'],['QB_USERNAME','qBittorrent用户名'],['QB_PASSWORD','qBittorrent密码',true],['QB_PATH_PREFIX','下载器目录'],['QB_MOUNT_PREFIX','工具中的对应目录']];
for(const [k,label,secret] of advanced){const l=N('label','',label),i=N('input');i.id='cfg_'+k;i.type=secret?'password':'text';i.autocomplete=secret?'new-password':'off';l.append(i);$('advancedFields').append(l)}
function settingsControls(){
 const ready=settingsReady&&!settingsSaving;
 for(const id of ['saveLimit','saveAdvanced','saveAuth','saveAccount'])$(id).disabled=!ready;
}
for(const id of ['advancedForm','authForm','limitForm','accountForm']){
 $(id).addEventListener('input',()=>{settingsDirty=true});
}
async function loadSettings({force=false}={}){
 const generation=++settingsGeneration;
 const current=()=>tab==='settings'&&generation===settingsGeneration;
 $('settingsLoadStatus').textContent='正在读取群晖已保存的配置…';
 if(!settingsReady)settingsControls();
 let snap;
 try{snap=await api('/api/settings/snapshot')}
 catch(e){if(current()){$('settingsLoadStatus').textContent='已保存配置读取失败：'+e.message+'。请刷新重试；不会清空已显示的数据。';settingsReady=false;settingsControls()}return}
 if(!current())return;
 if(force||!settingsDirty||!settingsReady){
  const c=snap.values;
  $('rootCid').value=c.PAN115_ROOT_CID||'0';$('accountUsername').value=snap.username;
  for(const [k,_,secret] of advanced){const i=$('cfg_'+k);i.value=secret?'':c[k]||'';if(secret)i.placeholder=c[k+'_SET']?'已保存，留空保留':'未设置'}
  limits=snap.egress;$('allowUpload').checked=limits.upload_allowed;$('limitEnabled').checked=limits.enabled;$('limitMbps').value=limits.configured_kbps/1000;limitHint();
  settingsDirty=false;
 }
 settingsReady=true;settingsControls();
 $('settingsLoadStatus').textContent=(settingsDirty?'保留尚未保存的编辑。':'已从群晖读取保存的配置。')+(snap.active_jobs?' 当前 '+snap.active_jobs+' 项迁移/核验任务运行或排队；修改连接配置需等任务结束。':'');
 $('accountStatus').textContent=snap.values.PAN115_ACCESS_TOKEN_SET||snap.values.PAN115_REFRESH_TOKEN_SET?'授权已保存 · 正在检查连接':'尚未授权';
 $('cleanupConnection').textContent='正在检查清理服务';
 // Independent health requests cannot delay rendering of the persisted form.
 const cloudCheck=api('/api/settings').then(c=>{if(!current())return;cfg=c;$('accountStatus').textContent=c.cloud_identity?'115 已连接 · 授权自动续期':(c.values.PAN115_ACCESS_TOKEN_SET||c.values.PAN115_REFRESH_TOKEN_SET)?'授权已保存，连接未确认':'尚未授权'}).catch(()=>{if(current())$('accountStatus').textContent='115连接检查暂未完成，已保存配置不受影响'});
 const cleanupCheck=api('/api/space').then(s=>{if(!current())return;space=s;$('cleanupConnection').textContent=s.available?'清理服务已连接':'未连接清理服务（迁移仍可使用）';$('serviceSummary').textContent=s.available?((s.readiness||[]).length?'待完善：'+s.readiness.join('；'):'基础配置已齐全，实际做种与云端核验在清理时执行。'):'清理服务暂不可用；已保存配置不受影响。'}).catch(()=>{if(current())$('cleanupConnection').textContent='清理服务检查失败，已保存配置不受影响'});
 // Do not wait for checks before letting the form operate.
}
async function saveSettingAction(fn){
 if(!settingsReady||settingsSaving)return;
 settingsSaving=true;settingsControls();
 try{await fn();settingsDirty=false}
 catch(e){fail(e)}
 finally{settingsSaving=false;settingsControls()}
}
function limitHint(){$('limitMbps').disabled=!$('limitEnabled').checked;$('limitHint').textContent=$('limitEnabled').checked?'目标 '+$('limitMbps').value+' Mbps，实际公网总速率以实测为准。':'关闭限速，普通上传可能占满上行带宽。'}
$('limitEnabled').onchange=limitHint;$('limitMbps').oninput=limitHint;$('limitForm').onsubmit=async e=>{e.preventDefault();if(!settingsReady||!limits||settingsSaving)return;const enabled=$('limitEnabled').checked,allow=$('allowUpload').checked,rate=Math.round(Number($('limitMbps').value)*1000);if(!enabled&&allow&&!await confirmAction('不限速上传','普通上传可能占用全部上行带宽。'))return;await saveSettingAction(async()=>{const d=await api('/api/egress','PUT',{enabled,allow_upload:allow,rate_kbps:rate});limits=d;notice('上传设置已保存，下一个文件生效');limitHint()})};
$('editAuth').onclick=()=>{$('authForm').hidden=false};$('cancelAuth').onclick=()=>{$('authForm').hidden=true;$('accessToken').value=$('refreshToken').value=''};
$('authForm').onsubmit=async e=>{e.preventDefault();await saveSettingAction(async()=>{await api('/api/settings','PUT',{PAN115_ACCESS_TOKEN:$('accessToken').value,PAN115_REFRESH_TOKEN:$('refreshToken').value,PAN115_ROOT_CID:$('rootCid').value});$('accessToken').value=$('refreshToken').value='';$('authForm').hidden=true;destination=null;invalidate();await loadSettings({force:true});notice('授权设置已保存')})};
$('advancedForm').onsubmit=async e=>{e.preventDefault();await saveSettingAction(async()=>{const data={};for(const [k] of advanced)data[k]=$('cfg_'+k).value;await api('/api/settings','PUT',data);destination=null;invalidate();await loadSettings({force:true});notice('连接配置已保存')})};
$('testSettings').onclick=async()=>{try{await api('/api/diagnostics/cloud');notice('115连接正常');await loadSettings()}catch(e){fail(e)}};
$('checkServices').onclick=async()=>{try{const [m,s]=await Promise.all([api('/api/migration/mounts'),api('/api/space')]);const dirs=m.directories||[];$('serviceSummary').textContent='本地目录：'+(dirs.length?dirs.map(x=>x.name+(x.readable?' 可读取':' 无法读取')).join('、'):'未发现目录')+'。'+(s.available?'清理服务正常。':'清理服务未连接。')}catch(e){fail(e)}};
$('accountForm').onsubmit=async e=>{e.preventDefault();await saveSettingAction(async()=>{const d=await api('/api/account','PUT',{username:$('accountUsername').value,password:$('accountPassword').value,current_password:$('currentPassword').value});$('accountPassword').value=$('currentPassword').value='';location.replace('/')})};
$('logoutButton').onclick=async()=>{if(!await confirmAction('退出登录','只退出当前浏览器，不停止已提交的迁移任务。'))return;try{await api('/api/logout','POST');location.replace('/')}catch(e){fail(e)}};
document.addEventListener('visibilitychange',()=>{if(!document.hidden){if(tab==='tasks')loadTasks().catch(fail);else if(tab==='settings'&&!settingsSaving)loadSettings().catch(fail)}});
let lastTaskPoll=0;
setInterval(()=>{if(tab!=='tasks'||document.hidden||taskBusy)return;const active=(taskCounts?.queued||0)+(taskCounts?.hashing||0)+(taskCounts?.uploading||0)+(taskCounts?.verifying||0);const now=Date.now();if(now-lastTaskPoll<(active?3500:10000))return;lastTaskPoll=now;loadTasks().catch(fail)},3500);
go('migration');
