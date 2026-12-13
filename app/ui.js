'use strict';
const $=id=>document.getElementById(id); let source='local',path='',page=1,tab='files',generation=0; const names={files:'文件',jobs:'迁移任务',cleanup:'安全清理',status:'服务状态',settings:'迁移设置'};
const stages={queued:'排队',hashing:'正在计算文件指纹',uploading:'迁移处理中',verifying:'云端核验',verified:'核验通过 · 待清理',blocked:'阻塞',interrupted:'已中断',cancelled:'已取消',missed:'秒传未命中 · 待处理'};
function notice(s=''){$('notice').textContent=s}async function api(url,opt={}){const r=await fetch(url,opt);let d=await r.json();if(!r.ok)throw new Error(typeof d.detail==='string'?d.detail:'请求失败 '+r.status);return d}const query=(s,p)=>new URLSearchParams({source:s,path:p});function button(s,fn){const b=document.createElement('button');b.textContent=s;b.onclick=fn;return b}function cell(tr,s){const c=tr.insertCell();if(s instanceof Node)c.append(s);else c.textContent=String(s??'—');return c}function fmt(n){if(!Number.isFinite(n))return '—';return n>=1073741824?(n/1073741824).toFixed(2)+' GiB':n>=1048576?(n/1048576).toFixed(1)+' MiB':n+' B'}function error(e){notice(e.message)}
async function files(){}
let jobOffset=0,jobGeneration=0;
async function jobs(){}
$('jobFilter').onchange=()=>{jobOffset=0;jobs().catch(error)};$('jobPrev').onclick=()=>{jobOffset=Math.max(0,jobOffset-50);jobs().catch(error)};$('jobNext').onclick=()=>{jobOffset+=50;jobs().catch(error)};
function defs(el,data){el.replaceChildren();for(const [k,v] of Object.entries(data)){let dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=k;dd.textContent=String(v);el.append(dt,dd)}}
async function status(){const d=await api('/api/status');defs($('statusrows'),{'云端配置':d.cloud_configured?'已填写（非连通验证）':'未配置','普通上传':d.upload_enabled?'已启用（依赖出口验证）':'禁用','自动删除':'禁用','上传限速':d.upload_limit_enabled?(d.gateway_upload_kbps/1000)+' Mbps':'关闭','连接方式':'115原生直连','速率说明':'实际公网流量需实测'})}
function refresh(){notice();return ({files,jobs,status,settings,cleanup:async()=>{}}[tab])().catch(error)}function show(t){tab=t;window.scrollTo(0,0);$('heading').textContent=names[t];for(const k of Object.keys(names))$(k).hidden=k!==t;for(const b of document.querySelectorAll('nav button'))b.classList.toggle('active',b.dataset.tab===t);if(t==='jobs')loadMigrationModes();refresh()}for(const b of document.querySelectorAll('nav button'))b.onclick=()=>show(b.dataset.tab);$('refresh').onclick=()=>{if(tab==='jobs')loadMigrationModes();return refresh()};for(const s of ['local','cloud'])$(s).onclick=()=>{source=s;path='';page=1;refresh()};$('up').onclick=()=>{path=path.split('/').slice(0,-1).join('/');page=1;refresh()};$('prev').onclick=()=>{page=Math.max(1,page-1);refresh()};$('next').onclick=()=>{page++;refresh()};$('submit').onclick=async()=>{notice();try{const rows=$('batch').value.split('\n').filter(s=>s.trim()).map(s=>{let a=s.split('\t');if(a.length!==2||!a[0]||!a[1])throw new Error('每行必须有两个路径，以 Tab 分隔');return {local:a[0],cloud:a[1],mode:$('mode').value}});$('submit').disabled=true;const r=await api('/api/jobs',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify({jobs:rows})});notice('已加入 '+r.ids.length+' 个任务');await jobs()}catch(e){error(e)}finally{$('submit').disabled=false}};$('inspect').onclick=async()=>{notice();try{const d=await api('/api/cleanup-preview?'+new URLSearchParams({path:$('cleanupPath').value}));defs($('inspection'),{'文件大小':fmt(d.size),'已分配空间（不代表可释放量）':fmt(d.allocated_bytes),'inode':d.inode,'硬链接数':d.hardlinks,'做种检查':d.qb,'是否可删除':'否','原因':d.reason})}catch(e){error(e)}};setInterval(()=>{if(tab==='jobs')jobs().catch(error)},2000);

$('locateLinks').onclick=async()=>{try{const d=await api('/api/diagnostics/links?'+new URLSearchParams({path:$('cleanupPath').value}));defs($('linkInspection'),{'已找到路径':d.paths.join('；')||'无','预期链接数':d.expected,'扫描条目':d.examined,'扫描完整且全部定位':d.all_links_located?'是':'否','扫描中断':d.scan_truncated?'是':'否','扫描错误':d.scan_errors});}catch(e){error(e)}};
$('probe').onclick=async()=>{try{const d=await api('/api/diagnostics/cloud?'+new URLSearchParams({path:$('cloudProbe').value}));defs($('probeResult'),{'结果':d.detail,'路由':d.route||'未确认','候选域名':d.candidate_host||'—','协议':d.candidate_scheme||'—','额外请求头':d.requires_headers==null?'未检查':d.requires_headers?'需要':'不需要','配置提示':d.trust_candidate?'核实该域名确属云端服务后，可在网关设置中填入可信域名；不自动信任。':'—','目录条目':d.total??'—','文件大小':fmt(d.size),'有明确SHA-1':d.sha1_available==null?'未检查':d.sha1_available?'是':'否'});}catch(e){error(e)}};
$('matchStrm').onclick=async()=>{try{const d=await api('/api/diagnostics/strm?'+new URLSearchParams({strm:$('strmPath').value,cloud:$('strmCloud').value}));defs($('strmResult'),{'结果':d.detail});}catch(e){error(e)}};

const settingKeys=["CLOUD_PREFIX","CLOUD_HOSTS","EMBY_API_URL","EMBY_API_KEY","EMBY_STRM_PATH_PREFIX","STRM_URL_PREFIX","STRM_SCAN_DIR","PAN115_ACCESS_TOKEN","PAN115_REFRESH_TOKEN","PAN115_ROOT_CID","MP_STRM_ENDPOINT","QB_URL","QB_USERNAME","QB_PASSWORD","QB_PATH_PREFIX","QB_MOUNT_PREFIX"];
const secretKeys=['QB_PASSWORD','PAN115_ACCESS_TOKEN','PAN115_REFRESH_TOKEN','EMBY_API_KEY'];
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
        renderSettings(d);readEgress().catch(error);loadMigrationModes();migrationDestination=null;invalidateMigration();renderMigration();notice('配置已保存并生效');
    }catch(e){error(e)}finally{b.disabled=false}
};
$('testSettings').onclick=async()=>{
    const b=$('testSettings');b.disabled=true;notice();
    try{const d=await api('/api/diagnostics/cloud');defs($('settingsResult'),{'连接结果':d.detail,'目录条目':d.total??'—'});}
    catch(e){defs($('settingsResult'),{'连接结果':'未通过'});error(e)}finally{b.disabled=false}
};

initMigration();
$('batchCleanup').onclick=async()=>{
    const b=$('batchCleanup');b.disabled=true;
    try{
        if($('jobFilter').value!=='verified')throw new Error('请先筛选已核验任务');
        const d=await api('/api/jobs/page?'+new URLSearchParams({limit:50,offset:jobOffset,state:'verified'}));
        if(!d.rows.length)throw new Error('本页没有已核验任务');
        const r=await api('/api/cleanup-batch-preview',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify({ids:d.rows.map(x=>x.id)})});
        $('batchCleanupResult').textContent=r.rows.map(x=>x.local+' · '+(x.state==='candidate'?'候选 '+x.id:x.detail)).join('\n')+'\n仅候选，不删除；按README使用隔离命令。';
    }catch(e){error(e)}finally{b.disabled=false}
};
show('files');

async function retryUpload(job){
    const cfg=await api('/api/settings');
    if(!cfg.upload_enabled||!cfg.cloud_identity){notice('当前直连上传未启用；请先检查连接');return}
    if(!window.confirm('继续同一文件的迁移？将按当前115账户核验原目标及续传记录，不删除本地文件。'))return;
    await api('/api/jobs',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify({jobs:[{local:job.local,cloud:job.cloud,mode:'upload'}]})});notice('已提交继续迁移');await jobs();
}
async function reverify(job){
    const cfg=await api('/api/settings');
    const prefix=cfg.values.CLOUD_PREFIX;
    const base=cfg.cloud_identity;
    if(!base){notice('云端账户身份未确认，请先检查115授权');return}
    if(!window.confirm('按当前云端连接 '+base+' 和云端路径 '+prefix.replace(/\/$/,'')+'/'+job.cloud+' 重新核验？不会上传或删除。'))return;
    await api('/api/jobs/'+encodeURIComponent(job.id)+'/reverify',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify({expected_prefix:prefix,expected_base:base})});
    notice('已提交新的核验任务');await jobs();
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

let limitSaved=null;
function syncLimit(){
    const on=$('limitEnabled').checked,mbps=Number($('limitMbps').value);
    $('limitMbps').disabled=!on||!limitSaved;
    $('limitHint').textContent=on?(mbps>0?('目标 '+mbps+' Mbps · 约 '+(mbps*125).toLocaleString(undefined,{maximumFractionDigits:3})+' KB/s（含协议余量的目标值）'):'请输入速度上限'):'关闭后，本工具普通上传不再限速。秒传及其他服务不受影响。';
}
function renderEgress(d){
    limitSaved=d;
    $('limitEnabled').checked=d.enabled;
    $('limitMbps').value=String(d.configured_kbps/1000);
    $('limitEnabled').disabled=false;$('saveLimit').disabled=false;
    syncLimit();
    $('egressResult').textContent=(d.enabled?'已开启：'+(d.configured_kbps/1000)+' Mbps，文件载荷约 '+d.rate_kib+' KiB/s。':'已关闭限速。')+' '+d.detail;
}
async function readEgress(){renderEgress(await api('/api/egress'))}
$('limitEnabled').onchange=syncLimit;$('limitMbps').oninput=syncLimit;
$('limitForm').onsubmit=async e=>{
    e.preventDefault();
    if(!limitSaved)return;
    const enabled=$('limitEnabled').checked;
    const rate=Math.round(Number($('limitMbps').value)*1000);
    if(!Number.isInteger(rate)||rate<1||rate>1000000){notice('请输入0.001至1000 Mbps');return}
    if(!enabled&&limitSaved.enabled&&!window.confirm('关闭上传限速？普通上传可能占满宽带上行。'))return;
    const b=$('saveLimit');b.disabled=true;
    try{
        const d=await api('/api/egress',{method:'PUT',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify({enabled,rate_kbps:rate})});
        renderEgress(d);notice('上传限速设置已保存');loadMigrationModes();
    }catch(err){error(err)}finally{b.disabled=false}
};


$('observePlayback').onclick=async()=>{
    const b=$('observePlayback'),n=++cleanupGeneration;b.disabled=true;notice();$('playbackResult').replaceChildren();
    try{const d=await api('/api/diagnostics/playback?'+new URLSearchParams({cloud:$('reviewCloud').value}));if(n!==cleanupGeneration||tab!=='cleanup')return;defs($('playbackResult'),{'观察状态':d.state,'进度增加会话':d.matched_sessions,'播放方式':d.methods.join('；')||'未确认','说明':d.detail});}catch(e){error(e)}finally{b.disabled=false}
};

let cleanupJob=null,cleanupRecords=[],cleanupAvailable=false,cleanupEnabled=false;
function renderCleanupRecord(){
    const d=cleanupRecords.find(x=>x.id===$('cleanupRecord').value);
    $('cleanupJournal').replaceChildren();$('cleanupConfirm').hidden=true;
    for(const k of ['cleanupConfirmPaths','cleanupConfirmPlayback','cleanupConfirmWriters'])$(k).checked=false;
    $('cleanupExecute').disabled=true;
    if(!d)return;
    defs($('cleanupJournal'),{'任务状态':d.state,'本地文件':d.local||'—','云端文件':d.cloud||'—','全部计划路径':(d.paths||[]).join('；')||'待生成','已删除':(d.removed||[]).join('；')||'无已记录删除','剩余':(d.remaining||[]).join('；')||'—','中断时待核对路径':d.pending_path||'—','中断后实际路径状态':(d.observed_paths||[]).map(x=>x.path+' · '+({original_present:'原文件仍存在',replaced:'路径已被替换',missing:'路径不存在',unknown:'无法确认'}[x.state]||x.state)).join('；')||'—','文件系统空闲块变化':d.observed_free_bytes_delta==null?'未测量':String(d.observed_free_bytes_delta)+' B','说明':d.detail});
}
async function readCleanup(selectId=null){
    const d=await api('/api/cleanup/tasks');cleanupAvailable=d.available;cleanupEnabled=d.enabled;cleanupRecords=d.records||[];
    $('cleanupPrepare').disabled=true;
    defs($('cleanupAgent'),{'代理':d.available?'已连接':'未连接','生产删除':d.enabled?'宿主机已允许，仍需逐项确认':'未启用'});
    const sel=$('cleanupRecord'),old=selectId||sel.value;sel.replaceChildren();
    for(const r of cleanupRecords){const o=document.createElement('option');o.value=r.id;o.textContent=(r.local||r.job)+' · '+r.state;sel.append(o)}
    if(cleanupRecords.some(r=>r.id===old))sel.value=old;
    renderCleanupRecord();
}
$('cleanupStatus').onclick=()=>readCleanup().catch(error);$('cleanupRecord').onchange=renderCleanupRecord;
for(const k of ['cleanupConfirmPaths','cleanupConfirmPlayback','cleanupConfirmWriters'])$(k).onchange=()=>{$('cleanupExecute').disabled=!['cleanupConfirmPaths','cleanupConfirmPlayback','cleanupConfirmWriters'].every(id=>$(id).checked)};
$('cleanupPrepare').onclick=async()=>{const job=cleanupJob;if(!job)return;$('cleanupPrepare').disabled=true;try{const d=await api('/api/cleanup/tasks/prepare',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify({job})});notice('已提交清理预览，使用刷新清理记录查看结果');await readCleanup(d.id)}catch(e){error(e)}finally{$('cleanupPrepare').disabled=!cleanupAvailable||!cleanupJob}};
$('cleanupExecute').onclick=()=>notice('永久删除入口已退役');
