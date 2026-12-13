'use strict';
const $=id=>document.getElementById(id); let source='local',path='',page=1,tab='files',generation=0; const names={files:'文件管理',jobs:'迁移与校验',cleanup:'空间清理预检',status:'服务状态',settings:'网关设置'};
const stages={queued:'排队',hashing:'本地 SHA-1',uploading:'发送至 OpenList',verifying:'云端核验',verified:'核验通过',blocked:'阻塞',interrupted:'已中断',cancelled:'已取消'};
function notice(s=''){$('notice').textContent=s}async function api(url,opt={}){const r=await fetch(url,opt);let d=await r.json();if(!r.ok)throw new Error(typeof d.detail==='string'?d.detail:'请求失败 '+r.status);return d}const query=(s,p)=>new URLSearchParams({source:s,path:p});function button(s,fn){const b=document.createElement('button');b.textContent=s;b.onclick=fn;return b}function cell(tr,s){const c=tr.insertCell();if(s instanceof Node)c.append(s);else c.textContent=String(s??'—');return c}function fmt(n){if(!Number.isFinite(n))return '—';return n>=1073741824?(n/1073741824).toFixed(2)+' GiB':n>=1048576?(n/1048576).toFixed(1)+' MiB':n+' B'}function error(e){notice(e.message)}
async function files(){$('chooseDestination').hidden=true;const id=++generation,s=source,p=path,pg=page;const list=$('entries');list.replaceChildren();list.setAttribute('aria-busy','true');$('prev').disabled=true;$('next').disabled=true;$('path').textContent='/'+p;$('page').textContent='正在读取…';for(const key of ['local','cloud'])$(key).setAttribute('aria-pressed',String(key===s));let d;try{d=await api('/api/list?'+query(s,p)+'&page='+pg)}finally{if(id===generation){list.removeAttribute('aria-busy');if(!d)$('page').textContent='读取失败'}}if(id!==generation||tab!=='files')return;$('chooseDestination').hidden=s!=='cloud';$('entries').replaceChildren();$('path').textContent='/'+p;$('page').textContent=s==='cloud'?'第 '+pg+' 页':'全部';$('prev').disabled=s!=='cloud'||pg===1;$('next').disabled=s!=='cloud'||typeof d.total!=='number'||pg*100>=d.total;for(const x of d.content){const tr=$('entries').insertRow(),full=[p,x.name].filter(Boolean).join('/');cell(tr,x.is_dir?button('▸ '+x.name,()=>{path=full;page=1;refresh()}):x.name);cell(tr,x.is_dir?'—':fmt(x.size));cell(tr,x.is_dir?'—':x.links);const actions=cell(tr,'');if(s==='local')actions.append(migrationControl(full),' ');if(!x.is_dir){const a=document.createElement('a');a.textContent='下载';a.href='/download?'+query(s,full);a.rel='noreferrer';a.target='_blank';actions.append(a);if(s==='cloud'){actions.append(' ',button('直链诊断',()=>{show('status');$('cloudProbe').value=full;$('probe').click()}));}if(s==='local'){actions.append(' ',button('核验',()=>{show('jobs');$('manualBatch').open=true;$('batch').value=full+'\t'+full}), ' ',button('清理预检',()=>{openCleanup(full,'')}));}}}}
let jobOffset=0,jobGeneration=0;
async function jobs(){const n=++jobGeneration;const filter=$('jobFilter').value;const d=await api('/api/jobs/page?'+new URLSearchParams({limit:50,offset:jobOffset,state:filter}));if(n!==jobGeneration)return;if(jobOffset>0&&!d.rows.length){jobOffset=Math.max(0,jobOffset-50);return jobs()}$('jobSummary').textContent=Object.entries(d.counts).map(([k,v])=>(stages[k]||k)+' '+v).join(' · ');$('jobPage').textContent='共 '+d.total+' 条 · 第 '+(Math.floor(jobOffset/50)+1)+' 页';$('jobPrev').disabled=jobOffset===0;$('jobNext').disabled=jobOffset+50>=d.total;$('jobrows').replaceChildren();for(const x of d.rows){const tr=$('jobrows').insertRow();cell(tr,x.local+' → '+x.cloud);cell(tr,stages[x.state]||x.state);const pr=document.createElement('progress');pr.max=100;pr.value=x.total?100*x.done/x.total:0;const c=cell(tr,pr);c.append(' '+Math.round(pr.value)+'%');const detail=cell(tr,x.detail||'—');if(x.state==='queued')detail.append(' ',button('取消排队',async()=>{try{await api('/api/jobs/'+encodeURIComponent(x.id)+'/cancel',{method:'POST',headers:{'X-Gateway-Action':'1'}});await jobs()}catch(e){error(e)}}));if(['interrupted','blocked','cancelled'].includes(x.state))detail.append(' ',button('重新核验',()=>reverify(x).catch(error)));if(x.state==='verified')detail.append(' ',button('清理证据',()=>showEvidence(x).catch(error)))}}
$('jobFilter').onchange=()=>{jobOffset=0;jobs().catch(error)};$('jobPrev').onclick=()=>{jobOffset=Math.max(0,jobOffset-50);jobs().catch(error)};$('jobNext').onclick=()=>{jobOffset+=50;jobs().catch(error)};
function defs(el,data){el.replaceChildren();for(const [k,v] of Object.entries(data)){let dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=k;dd.textContent=String(v);el.append(dt,dd)}}
async function status(){$('davAddress').textContent=location.origin+'/dav/';const d=await api('/api/status');defs($('statusrows'),{'云端配置':d.cloud_configured?'已填写（非连通验证）':'未配置','上传':d.upload_enabled?'已启用（依赖出口验证）':'禁用','自动删除':'禁用','网关发送速率':d.gateway_upload_kbps+' kbps','实际出口限速':d.egress_verified?'部署配置标记已核验，非实时测量':'未核验','本地下载请求':d.metrics.local_requests,'云端候选直链请求':d.metrics.cloud_candidate,'OpenList跳转请求':d.metrics.openlist_redirect_or_proxy});$('links').replaceChildren();for(const [label,u] of [['Emby 8099',d.emby_url],['OpenList 文件 / WebDAV',d.openlist_url]]){if(!u)continue;try{const url=new URL(u);if(!['http:','https:'].includes(url.protocol))continue;const a=document.createElement('a');a.href=url.href;a.textContent=label;a.target='_blank';a.rel='noopener noreferrer';$('links').append(a)}catch{}}await trafficHistory()}
function refresh(){notice();return ({files,jobs,status,settings,cleanup:async()=>{}}[tab])().catch(error)}function show(t){tab=t;$('heading').textContent=names[t];for(const k of Object.keys(names))$(k).hidden=k!==t;for(const b of document.querySelectorAll('nav button'))b.classList.toggle('active',b.dataset.tab===t);refresh()}for(const b of document.querySelectorAll('nav button'))b.onclick=()=>show(b.dataset.tab);$('refresh').onclick=refresh;for(const s of ['local','cloud'])$(s).onclick=()=>{source=s;path='';page=1;refresh()};$('up').onclick=()=>{path=path.split('/').slice(0,-1).join('/');page=1;refresh()};$('prev').onclick=()=>{page=Math.max(1,page-1);refresh()};$('next').onclick=()=>{page++;refresh()};$('submit').onclick=async()=>{notice();try{const rows=$('batch').value.split('\n').filter(s=>s.trim()).map(s=>{let a=s.split('\t');if(a.length!==2||!a[0]||!a[1])throw new Error('每行必须有两个路径，以 Tab 分隔');return {local:a[0],cloud:a[1],mode:$('mode').value}});$('submit').disabled=true;const r=await api('/api/jobs',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify({jobs:rows})});notice('已加入 '+r.ids.length+' 个任务');await jobs()}catch(e){error(e)}finally{$('submit').disabled=false}};$('inspect').onclick=async()=>{notice();try{const d=await api('/api/cleanup-preview?'+new URLSearchParams({path:$('cleanupPath').value}));defs($('inspection'),{'文件大小':fmt(d.size),'已分配空间（不代表可释放量）':fmt(d.allocated_bytes),'inode':d.inode,'硬链接数':d.hardlinks,'做种检查':d.qb,'是否可删除':'否','原因':d.reason})}catch(e){error(e)}};setInterval(()=>{if(tab==='jobs')jobs().catch(error)},2000);

$('locateLinks').onclick=async()=>{try{const d=await api('/api/diagnostics/links?'+new URLSearchParams({path:$('cleanupPath').value}));defs($('linkInspection'),{'已找到路径':d.paths.join('；')||'无','预期链接数':d.expected,'扫描条目':d.examined,'扫描完整且全部定位':d.all_links_located?'是':'否','扫描中断':d.scan_truncated?'是':'否','扫描错误':d.scan_errors});}catch(e){error(e)}};
$('probe').onclick=async()=>{try{const d=await api('/api/diagnostics/cloud?'+new URLSearchParams({path:$('cloudProbe').value}));defs($('probeResult'),{'结果':d.detail,'路由':d.route||'未确认','候选域名':d.candidate_host||'—','协议':d.candidate_scheme||'—','额外请求头':d.requires_headers==null?'未检查':d.requires_headers?'需要':'不需要','配置提示':d.trust_candidate?'核实该域名确属云端服务后，可在网关设置中填入可信域名；不自动信任。':'—','目录条目':d.total??'—','文件大小':fmt(d.size),'有明确SHA-1':d.sha1_available==null?'未检查':d.sha1_available?'是':'否'});}catch(e){error(e)}};
$('matchStrm').onclick=async()=>{try{const d=await api('/api/diagnostics/strm?'+new URLSearchParams({strm:$('strmPath').value,cloud:$('strmCloud').value}));defs($('strmResult'),{'结果':d.detail});}catch(e){error(e)}};

const settingKeys=["OPENLIST_URL","OPENLIST_TOKEN","OPENLIST_PUBLIC_URL","CLOUD_PREFIX","CLOUD_HOSTS","EMBY_URL","EMBY_API_URL","EMBY_API_KEY","EMBY_STRM_PATH_PREFIX","STRM_URL_PREFIX","STRM_SCAN_DIR","PAN115_ACCESS_TOKEN","PAN115_REFRESH_TOKEN","PAN115_ROOT_CID","MP_STRM_ENDPOINT","UPLOAD_RATE_KBPS","QB_URL","QB_USERNAME","QB_PASSWORD","QB_PATH_PREFIX","QB_MOUNT_PREFIX"];
const secretKeys=['OPENLIST_TOKEN','QB_PASSWORD','PAN115_ACCESS_TOKEN','PAN115_REFRESH_TOKEN','EMBY_API_KEY'];
let settingsGeneration=0;
function renderSettings(d){
    for(const k of settingKeys){
        const el=$('cfg_'+k);
        if(secretKeys.includes(k)){el.value='';el.placeholder=d.values[k+'_SET']?'已设置；留空保留':'尚未设置';}
        else el.value=d.values[k]??'';
    }
    defs($('deploymentSettings'),{'本地媒体根目录':d.media_root,'运行中的任务':d.active_jobs,'上传':d.upload_enabled?'已启用':'未启用','自动删除':'未启用'});
}
async function settings(){const n=++settingsGeneration;const [d,a,m]=await Promise.all([api('/api/settings'),api('/api/account'),api('/api/migration/mounts')]);if(n===settingsGeneration&&tab==='settings'){renderSettings(d);$('accountUsername').value=a.username;$('accountPassword').value='';$('mountChoices').replaceChildren();for(const x of m.directories){if(x.readable){const o=document.createElement('option');o.value=x.name;$('mountChoices').append(o)}}readEgress().catch(error)}}
$('settingsForm').onsubmit=async e=>{
    e.preventDefault();++settingsGeneration;
    const b=$('saveSettings');b.disabled=true;notice();
    try{
        const patch={};
        for(const k of settingKeys)patch[k]=$('cfg_'+k).value;
        const d=await api('/api/settings',{method:'PUT',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify(patch)});
        renderSettings(d);migrationDestination=null;invalidateMigration();renderMigration();notice('配置已保存并生效');
    }catch(e){error(e)}finally{b.disabled=false}
};
$('testSettings').onclick=async()=>{
    const b=$('testSettings');b.disabled=true;notice();
    try{const d=await api('/api/diagnostics/cloud');defs($('settingsResult'),{'连接结果':d.detail,'目录条目':d.total??'—'});}
    catch(e){defs($('settingsResult'),{'连接结果':'未通过'});error(e)}finally{b.disabled=false}
};

initMigration();
show('files');

async function reverify(job){
    const cfg=await api('/api/settings');
    const prefix=cfg.values.CLOUD_PREFIX;
    const base=cfg.values.OPENLIST_URL;
    if(!window.confirm('按当前 OpenList 服务 '+base+' 和云端路径 '+prefix.replace(/\/$/,'')+'/'+job.cloud+' 重新核验？不会上传或删除。'))return;
    await api('/api/jobs/'+encodeURIComponent(job.id)+'/reverify',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify({expected_prefix:prefix,expected_base:base})});
    notice('已提交新的核验任务');await jobs();
}
async function trafficHistory(){
    const d=await api('/api/traffic');
    $('trafficScope').textContent=d.scope;
    $('trafficRows').replaceChildren();
    for(const x of d.days){const tr=$('trafficRows').insertRow();cell(tr,x.day);cell(tr,fmt(x.local_bytes));cell(tr,x.local_responses);cell(tr,x.redirects)}
}

let cleanupGeneration=0;
function openCleanup(local,cloud){
    const n=++cleanupGeneration;
    show('cleanup');cleanupJob=null;$('cleanupPrepare').disabled=true;$('cleanupPath').value=local;$('reviewCloud').value=cloud;
    for(const id of ['migrationEvidence','reviewResult','playbackResult','inspection','linkInspection'])$(id).replaceChildren();
    return n;
}
async function showEvidence(job){
    const n=openCleanup(job.local,job.cloud);cleanupJob=job.id;readCleanup().catch(error);
    const d=await api('/api/jobs/'+encodeURIComponent(job.id)+'/evidence');
    if(n!==cleanupGeneration||tab!=='cleanup')return;
    defs($('migrationEvidence'),{'本地文件':d.local,'云端文件':d.cloud,'结果':d.detail,'SHA-1':d.sha1||'—','原核验时间':d.checked_at?new Date(d.checked_at*1000).toLocaleString():'—','可删除':'否'});
}

$('runReview').onclick=async()=>{
    const b=$('runReview'),n=++cleanupGeneration;b.disabled=true;notice();$('reviewResult').replaceChildren();
    try{
        const d=await api('/api/cleanup-review?'+new URLSearchParams({local:$('cleanupPath').value,cloud:$('reviewCloud').value}));
        if(n!==cleanupGeneration||tab!=='cleanup')return;
        defs($('reviewResult'),{'STRM匹配路径':d.strm.matches.join('；')||'未找到路径式匹配','Pickcode核验':d.strm.pickcode_status||'未配置','STRM扫描状态':d.strm.state+(d.strm.complete?' · 完整':' · 未完整'),'硬链接路径':d.links.paths.join('；')||'无','全部链接已定位':d.links.all_links_located?'是':'否','做种检查':d.qb,'已分配块上限（非实测释放量）':fmt(d.potential_bytes),'实际释放空间':'未执行清理','说明':d.detail});
    }catch(e){error(e)}finally{b.disabled=false}
};

for(const id of ['cleanupPath','reviewCloud'])$(id).oninput=()=>{cleanupJob=null;$('cleanupPrepare').disabled=true;++cleanupGeneration;for(const output of ['migrationEvidence','reviewResult','playbackResult','inspection','linkInspection'])$(output).replaceChildren()};

$('accountForm').onsubmit=async e=>{
    e.preventDefault();
    const b=$('saveAccount');b.disabled=true;notice();
    try{
        const d=await api('/api/account',{method:'PUT',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify({username:$('accountUsername').value,password:$('accountPassword').value})});
        $('accountPassword').value='';notice(d.detail+'。关闭当前页面后重新打开；若浏览器仍缓存旧账号，请使用无痕窗口。');
    }catch(e){error(e)}finally{b.disabled=false}
};

function renderEgress(d){
    $('egressEnable').disabled=!d.available||d.active||d.foreign_policy;
    $('egressDisable').disabled=!d.available||!d.active;
    if(d.rate_kbps)$('egressRate').value=d.rate_kbps;
    defs($('egressResult'),{'连接':d.available?'已连接':'未连接','网卡':d.interface||'—','本工具规则':d.active?'已安装':'未确认','局域网豁免':(d.lan||[]).join('；')||'—','代理流量':d.proxy?d.proxy.join(':'):'—','规则冲突':d.foreign_policy?'存在':'未发现','说明':d.detail});
}
async function readEgress(){renderEgress(await api('/api/egress'))}
$('egressCheck').onclick=()=>readEgress().catch(error);
async function changeEgress(action){
    const rate=Number($('egressRate').value);if(action==='enable'&&(!Number.isInteger(rate)||rate<1))return notice('请输入有效速率');
    if(!window.confirm(action==='enable'?'应用宿主机出口限速？可能影响公网连接。':'停用本工具的宿主机出口限速？'))return;
    $('egressEnable').disabled=true;$('egressDisable').disabled=true;
    try{const payload=action==='enable'?{action,rate_kbps:rate}:{action};renderEgress(await api('/api/egress',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify(payload)}));}catch(e){error(e);await readEgress().catch(()=>{})}
}
$('egressEnable').onclick=()=>changeEgress('enable');$('egressDisable').onclick=()=>changeEgress('disable');

$('observePlayback').onclick=async()=>{
    const b=$('observePlayback'),n=++cleanupGeneration;b.disabled=true;notice();$('playbackResult').replaceChildren();
    try{const d=await api('/api/diagnostics/playback?'+new URLSearchParams({cloud:$('reviewCloud').value}));if(n!==cleanupGeneration||tab!=='cleanup')return;defs($('playbackResult'),{'观察状态':d.state,'进度增加会话':d.matched_sessions,'播放方式':d.methods.join('；')||'未确认','说明':d.detail});}catch(e){error(e)}finally{b.disabled=false}
};

let cleanupJob=null,cleanupRecords=[],cleanupAvailable=false,cleanupEnabled=false;
function renderCleanupRecord(){
    const d=cleanupRecords.find(x=>x.id===$('cleanupRecord').value);
    $('cleanupJournal').replaceChildren();$('cleanupConfirm').hidden=!d||d.state!=='ready'||!cleanupEnabled;
    for(const k of ['cleanupConfirmPaths','cleanupConfirmPlayback','cleanupConfirmWriters'])$(k).checked=false;
    $('cleanupExecute').disabled=true;
    if(!d)return;
    defs($('cleanupJournal'),{'任务状态':d.state,'本地文件':d.local||'—','云端文件':d.cloud||'—','全部计划路径':(d.paths||[]).join('；')||'待生成','已删除':(d.removed||[]).join('；')||'无已记录删除','剩余':(d.remaining||[]).join('；')||'—','中断时待核对路径':d.pending_path||'—','中断后实际路径状态':(d.observed_paths||[]).map(x=>x.path+' · '+({original_present:'原文件仍存在',replaced:'路径已被替换',missing:'路径不存在',unknown:'无法确认'}[x.state]||x.state)).join('；')||'—','文件系统空闲块变化':d.observed_free_bytes_delta==null?'未测量':String(d.observed_free_bytes_delta)+' B','说明':d.detail});
}
async function readCleanup(selectId=null){
    const d=await api('/api/cleanup/tasks');cleanupAvailable=d.available;cleanupEnabled=d.enabled;cleanupRecords=d.records||[];
    $('cleanupPrepare').disabled=!cleanupAvailable||!cleanupJob;
    defs($('cleanupAgent'),{'代理':d.available?'已连接':'未连接','生产删除':d.enabled?'宿主机已允许，仍需逐项确认':'未启用'});
    const sel=$('cleanupRecord'),old=selectId||sel.value;sel.replaceChildren();
    for(const r of cleanupRecords){const o=document.createElement('option');o.value=r.id;o.textContent=(r.local||r.job)+' · '+r.state;sel.append(o)}
    if(cleanupRecords.some(r=>r.id===old))sel.value=old;
    renderCleanupRecord();
}
$('cleanupStatus').onclick=()=>readCleanup().catch(error);$('cleanupRecord').onchange=renderCleanupRecord;
for(const k of ['cleanupConfirmPaths','cleanupConfirmPlayback','cleanupConfirmWriters'])$(k).onchange=()=>{$('cleanupExecute').disabled=!['cleanupConfirmPaths','cleanupConfirmPlayback','cleanupConfirmWriters'].every(id=>$(id).checked)};
$('cleanupPrepare').onclick=async()=>{const job=cleanupJob;if(!job)return;$('cleanupPrepare').disabled=true;try{const d=await api('/api/cleanup/tasks/prepare',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify({job})});notice('已提交清理预览，使用刷新清理记录查看结果');await readCleanup(d.id)}catch(e){error(e)}finally{$('cleanupPrepare').disabled=!cleanupAvailable||!cleanupJob}};
$('cleanupExecute').onclick=async()=>{const id=$('cleanupRecord').value;if(!id||!window.confirm('永久删除计划中的全部媒体硬链接？此操作不可撤销。'))return;$('cleanupExecute').disabled=true;try{const d=await api('/api/cleanup/tasks/execute',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify({id,confirmed:$('cleanupConfirmPaths').checked,playback_confirmed:$('cleanupConfirmPlayback').checked,writers_paused:$('cleanupConfirmWriters').checked})});notice('已提交宿主机清理任务，请刷新记录查看执行状态');await readCleanup(d.id)}catch(e){error(e);await readCleanup(id).catch(()=>{})}};
