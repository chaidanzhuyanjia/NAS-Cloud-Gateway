// File picker and migration workflow. Display labels never replace exact stored paths.
const migrationSources = new Set();
let migrationDestination = null, migrationPreview = null, migrationGeneration = 0;
let migrationModes = {loaded:false,upload:false,rapid:false}, migrationBusy = false;
let modeGeneration=0, planPage=0, selectionPage=0, localPage=0, fileQuery='', pickerKind='source', savedSourcePath='';
let pickerRows=[], pickerReady=false, pickerTotal=0, pickerSequence=0, previousRequest='', modeChosen=false;
const PICKER_SIZE=24;
const leaf=p=>String(p).split('/').filter(Boolean).pop()||'根目录';
function shortName(p){
    const n=leaf(p).replace(/\s*\[tmdbid=\d+\]/ig,'');
    const m=n.match(/^(.+?)[. _-]+((?:19|20)\d{2})[. _-]+(?:(?:2160|1080|720)p|UHD|BluRay|WEB[-.]?DL)(?:[. _-]|$)/i);
    return m?m[1].replace(/\./g,' ')+' ('+m[2]+')':n;
}
function node(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e}
function nameDetail(p,secondary){
    const w=node('div','nameBlock'), title=node('span','fileTitle',shortName(p));w.append(title);
    if(secondary){const tags=[...new Set(leaf(p).match(/2160p|1080p|720p|Dolby[ ._-]?Vision|HDR10\+?|HDR|HEVC|BluRay|WEB[-.]?DL/ig)||[])].slice(0,3);w.append(node('small','fileMeta',secondary+(tags.length?' · '+tags.join(' · '):'')))}
    const d=node('details','pathDetail'),s=node('summary','', '完整名称'),v=node('div','',p);d.append(s,v);w.append(d);return w;
}
function invalidateMigration(){
    migrationGeneration++;migrationPreview=null;planPage=0;
    $('planRows').replaceChildren();$('planSummary').textContent='';$('planDetails').hidden=true;$('planDetails').open=false;
    $('submitPlan').hidden=true;$('submitPlan').disabled=true;
}
function renderModes(){
    for(const id of ['planMode','mode']){
        const e=$(id);for(const o of e.options){if(o.value==='upload')o.disabled=!migrationModes.upload;if(o.value==='rapid'){o.disabled=!migrationModes.rapid;o.hidden=false}}
        // Keep the user's chosen mode even if unavailable; never silently downgrade.
    }
    const mode=$('planMode').value;
    $('modeHint').textContent=!migrationModes.loaded?'正在检查迁移服务…':mode==='upload'?(migrationModes.upload?'优先秒传；未命中时按上传设置传输。':'自动迁移未启用，请在服务器启用上传或明确选择仅秒传。'):mode==='rapid'?(migrationModes.rapid?'自动创建目录，未命中时不发送文件内容。':'115授权尚未就绪。'):'只核验已存在的云端文件，不会迁移。';
    $('modeCurrent').textContent=mode==='upload'?'自动迁移':mode==='rapid'?'仅秒传':'仅核验';
    $('submitPlan').textContent=mode==='verify'?'确认核验':mode==='rapid'?'确认秒传':'确认迁移';
    $('previewPlan').textContent=mode==='verify'?'检查核验计划':'检查迁移计划';
}
async function loadMigrationModes(){
    const n=++modeGeneration;
    try{
        const d=await api('/api/settings');if(n!==modeGeneration)return;
        const v=d.values||{},prior=$('planMode').value;
        migrationModes={loaded:true,upload:d.upload_enabled===true,rapid:!!((v.PAN115_ACCESS_TOKEN_SET||v.PAN115_REFRESH_TOKEN_SET)&&/^\d+$/.test(String(v.PAN115_ROOT_CID??'')))};
        
        renderModes();if(prior!==$('planMode').value)invalidateMigration();
    }catch(e){if(n!==modeGeneration)return;migrationModes={loaded:true,upload:false,rapid:false};renderModes();invalidateMigration()}
    finally{if(n===modeGeneration)renderMigration()}
}
function selectionChanged(){selectionPage=0;invalidateMigration();renderMigration();renderSelection();if(tab==='files')renderPickerRows()}
function toggleSource(p){
    if(migrationBusy)return;
    if(migrationSources.has(p))migrationSources.delete(p);
    else{
        if([...migrationSources].some(x=>p.startsWith(x+'/'))){notice('已选上级文件夹，无需重复选择');return}
        for(const x of [...migrationSources])if(x.startsWith(p+'/'))migrationSources.delete(x);
        migrationSources.add(p);
    }
    selectionChanged();
}
function migrationControl(p){
    const selected=migrationSources.has(p),inherited=[...migrationSources].some(x=>p.startsWith(x+'/'));
    const b=button(inherited?'已包含':selected?'已选':'选择',()=>toggleSource(p));b.className='pickButton';b.disabled=inherited||migrationBusy;
    b.setAttribute('aria-pressed',String(selected||inherited));b.setAttribute('aria-label',(selected?'取消选择 ':'选择 ')+leaf(p));return b;
}
function renderSelection(){
    const n=migrationSources.size,list=$('selectedSources');list.replaceChildren();
    if(!$('sourceDetails').open)return;
    selectionPage=Math.min(selectionPage,Math.max(0,Math.ceil(n/20)-1));
    for(const p of [...migrationSources].slice(selectionPage*20,selectionPage*20+20)){
        const row=node('div','selectionRow');row.append(nameDetail(p),button('移除',()=>toggleSource(p)));list.append(row);
    }
    $('selectionPage').textContent=(selectionPage+1)+' / '+Math.max(1,Math.ceil(n/20));$('selectionPrev').disabled=selectionPage===0;$('selectionNext').disabled=(selectionPage+1)*20>=n;
}
function renderMigration(){
    const n=migrationSources.size;
    $('migrationCount').textContent='已选 '+n+' 项';$('sourceSummary').textContent=n?'已选 '+n+' 项':'未选择';
    $('viewMigration').disabled=!n||migrationBusy;$('clearSources').disabled=!n||migrationBusy;
    $('sourceDetails').hidden=!n;if(!n)$('sourceDetails').open=false;
    $('selectedDestination').textContent=migrationDestination===null?'请选择保存位置':'115 / '+(migrationDestination||'根目录');
    $('selectedDestination').title=migrationDestination===null?'':('/'+migrationDestination);
    $('browseSource').disabled=migrationBusy;$('browseTarget').disabled=migrationBusy;$('planMode').disabled=migrationBusy;
    const m=$('planMode').value,allowed=m==='verify'||(m==='upload'&&migrationModes.upload)||(m==='rapid'&&migrationModes.rapid);
    $('includeExtras').disabled=migrationBusy;
    $('previewPlan').disabled=migrationBusy||!n||migrationDestination===null||!migrationModes.loaded||!allowed;
    $('submitPlan').hidden=!migrationPreview;$('submitPlan').disabled=migrationBusy||!migrationPreview||!allowed;
}
function renderPlanRows(){
    const d=migrationPreview?.result;if(!d)return;$('planRows').replaceChildren();
    for(const r of d.rows.slice(planPage*30,planPage*30+30)){
        const tr=$('planRows').insertRow(),label=nameDetail(r.local,'到：'+leaf(r.cloud));
        label.querySelector('.pathDetail div').textContent=r.local+' → '+d.cloud_prefix.replace(/\/$/,'')+'/'+r.cloud;
        cell(tr,label);cell(tr,fmt(r.size));
    }
    $('planPage').textContent=(planPage+1)+' / '+Math.max(1,Math.ceil(d.rows.length/30));$('planPrev').disabled=planPage===0;$('planNext').disabled=(planPage+1)*30>=d.rows.length;
}
function setPicker(kind){
    if(migrationBusy)return;
    if(source==='local')savedSourcePath=path;
    pickerKind=kind;source=kind==='target'?'cloud':'local';path=kind==='target'?(migrationDestination??''):savedSourcePath;
    page=1;localPage=0;fileQuery='';previousRequest='';show('files');
}
function filteredPicker(){return pickerRows.filter(x=>x.name.toLocaleLowerCase().includes(fileQuery.toLocaleLowerCase())&&(pickerKind!=='target'||x.is_dir))}
function openFolder(full){path=full;page=1;localPage=0;fileQuery='';refresh()}
function renderPickerRows(){
    const rows=filteredPicker(),list=$('entries');list.replaceChildren();
    localPage=Math.min(localPage,Math.max(0,Math.ceil(rows.length/PICKER_SIZE)-1));
    const shown=rows.slice(localPage*PICKER_SIZE,(localPage+1)*PICKER_SIZE);
    for(const x of shown){
        const full=[path,x.name].filter(Boolean).join('/');
        const selected=migrationSources.has(full),included=[...migrationSources].some(p=>full.startsWith(p+'/'));
        const tile=node('div','fileTile'+(selected||included?' isSelected':''));
        const main=button('',()=>x.is_dir?openFolder(full):toggleSource(full));main.className='tileMain';
        main.title=full;main.setAttribute('aria-label',(x.is_dir?'打开 ':'选择 ')+x.name);
        const art=node('span',x.is_dir?'folderIcon':'documentIcon');art.setAttribute('aria-hidden','true');
        const name=node('span','tileName',shortName(full));main.append(art,name);
        if(!x.is_dir)main.append(node('small','tileSize',fmt(x.size)));
        tile.append(main);
        if(pickerKind==='source'){
            const check=migrationControl(full);check.className='tileCheck';
            check.textContent=selected||included?'✓':'+';check.title=selected?'取消选择':included?'已包含':'选择迁移';
            tile.append(check);
        }
        list.append(tile);
    }
    if(!shown.length){
        const empty=node('div','pickerEmpty',!pickerReady?'正在读取…':fileQuery?'没有匹配结果':source==='local'?'当前目录没有可迁移文件':'当前目录没有子文件夹');
        if(pickerReady&&!fileQuery&&source==='local'){
            empty.append(node('small','','若群晖中实际存在文件，请检查媒体目录挂载。'));
            empty.append(button('检查挂载',()=>{show('status');$('checkMounts').click()}));
        }
        list.append(empty);
    }
    const pages=Math.max(1,Math.ceil(rows.length/PICKER_SIZE));
    $('page').textContent=source==='local'?'共 '+rows.length+' 项 · '+(localPage+1)+' / '+pages:'云端第 '+page+' 页 · '+(localPage+1)+' / '+pages;
    $('prev').disabled=!pickerReady||(localPage===0&&(source==='local'||page===1));
    $('next').disabled=!pickerReady||((localPage+1)*PICKER_SIZE>=rows.length&&(source==='local'||page*100>=pickerTotal));
    $('selectPage').hidden=pickerKind!=='source';$('selectPage').disabled=!pickerReady||!shown.length||migrationBusy;
    $('selectPage').textContent=shown.length&&shown.every(x=>migrationSources.has([path,x.name].filter(Boolean).join('/')))?'取消全选':'全选本页';
    $('chooseDestination').disabled=!pickerReady||migrationBusy;
}
async function pickerFiles(){
    const n=++pickerSequence,s=source,p=path,pg=page,key=s+'\n'+p+'\n'+pg;
    if(key!==previousRequest){fileQuery='';localPage=0;previousRequest=key}
    pickerReady=false;pickerRows=[];pickerTotal=0;
    $('fileSearch').value=fileQuery;$('path').textContent=(s==='local'?'群晖':'115')+' / '+(p||'根目录');
    $('path').title='/'+p;$('up').disabled=!p;
    $('pickerTitle').textContent=pickerKind==='target'?'选择115保存位置':'选择要迁移的文件';
    $('sourceDock').hidden=pickerKind!=='source';$('targetDock').hidden=pickerKind!=='target';
    for(const k of ['local','cloud'])$(k).setAttribute('aria-pressed',String(k===s));
    renderPickerRows();$('entries').setAttribute('aria-busy','true');
    try{
        const d=await api('/api/list?'+query(s,p)+'&page='+pg);
        if(n!==pickerSequence||tab!=='files'||source!==s||path!==p||page!==pg)return;
        pickerRows=d.content||[];pickerTotal=typeof d.total==='number'?d.total:pickerRows.length;pickerReady=true;renderPickerRows();
    }catch(e){if(n===pickerSequence&&tab==='files'){$('page').textContent='读取失败';$('entries').replaceChildren();$('entries').append(node('div','pickerEmpty','读取失败，请刷新重试'));error(e)}}
    finally{if(n===pickerSequence)$('entries').removeAttribute('aria-busy')}
}
let jobsLoading=false,lastJobSignature='',queuePaused=false;
async function compactJobs(){
    if(jobsLoading)return;jobsLoading=true;
    const filter=$('jobFilter').value,offset=jobOffset;
    try{
        const d=await api('/api/jobs/page?'+new URLSearchParams({limit:50,offset,state:filter}));
        if(tab!=='jobs'||filter!==$('jobFilter').value||offset!==jobOffset)return;
        if(offset>0&&!d.rows.length){jobOffset=Math.max(0,offset-50);return}
        queuePaused=d.paused===true;$('queuePause').textContent=queuePaused?'继续队列':'暂停队列';
        $('retryState').disabled=!['blocked','interrupted','cancelled','missed'].includes(filter);
        $('clearCancelled').disabled=!['blocked','interrupted','cancelled','missed'].includes(filter)||!d.counts[filter];
        $('jobSummary').textContent=Object.entries(d.counts).map(([k,v])=>(stages[k]||k)+' '+v).join(' · ')||'还没有迁移任务';
        $('jobPage').textContent='共 '+d.total+' 条 · 第 '+(Math.floor(offset/50)+1)+' 页';
        $('jobPrev').disabled=offset===0;$('jobNext').disabled=offset+50>=d.total;
        const signature=JSON.stringify(d.rows);if(signature===lastJobSignature)return;lastJobSignature=signature;
        const body=$('jobrows'),opened=new Set();
        for(const tr of body.rows)for(const [i,detail] of [...tr.querySelectorAll('details')].entries())if(detail.open)opened.add(tr.dataset.job+':'+i);
        body.replaceChildren();
        for(const x of d.rows){
            const tr=body.insertRow();tr.dataset.job=x.id;
            const label=nameDetail(x.local,'到115 / '+leaf(x.cloud));label.querySelector('.pathDetail div').textContent=x.local+' → '+x.cloud;
            if(['hashing','uploading','verifying','verified'].includes(x.state)){
                const pr=node('progress');pr.max=100;pr.value=x.state==='verified'?100:x.total?Math.min(100,100*x.done/x.total):0;label.append(pr,node('small','fileMeta',(x.state==='verified'?'已核验':'当前阶段')+' '+Math.round(pr.value)+'%'));
            }
            cell(tr,label);const a=cell(tr,stages[x.state]||x.state);a.className='jobActions';a.append(node('small','fileMeta',({upload:'自动迁移',rapid:'仅秒传',verify:'仅核验'})[x.mode]||x.mode));
            if(x.detail){const detail=node('details','pathDetail');detail.append(node('summary','', '结果详情'),node('div','',x.detail));a.append(detail)}
            if(x.state==='queued')a.append(button('取消排队',async()=>{try{await api('/api/jobs/'+encodeURIComponent(x.id)+'/cancel',{method:'POST',headers:{'X-Gateway-Action':'1'}});await jobs()}catch(e){error(e)}}));
            if(['interrupted','blocked','cancelled','missed'].includes(x.state)){
                if(x.mode==='upload'||x.state==='missed')a.append(button('继续迁移',()=>retryUpload(x).catch(error)));
                a.append(button('重新核验',()=>reverify(x).catch(error)));
            }
            if(x.state==='verified')a.append(button('安全清理',()=>showEvidence(x).catch(error)));
            for(const [i,detail] of [...tr.querySelectorAll('details')].entries())detail.open=opened.has(x.id+':'+i);
        }
    }finally{jobsLoading=false}
}
function initMigration(){
    // Replace the legacy browser implementation; all other API routes remain untouched.
    files=pickerFiles;jobs=compactJobs;
    $('local').onclick=()=>setPicker('source');$('cloud').onclick=()=>setPicker('target');
    $('up').onclick=()=>{if(!path)return;path=path.split('/').slice(0,-1).join('/');page=1;localPage=0;fileQuery='';refresh()};
    $('fileSearch').oninput=()=>{fileQuery=$('fileSearch').value.trim();localPage=0;renderPickerRows()};
    $('prev').onclick=()=>{if(localPage>0){localPage--;renderPickerRows()}else if(source==='cloud'&&page>1){page--;refresh()}};
    $('next').onclick=()=>{if((localPage+1)*PICKER_SIZE<filteredPicker().length){localPage++;renderPickerRows()}else if(source==='cloud'&&page*100<pickerTotal){page++;refresh()}};
    $('selectPage').onclick=()=>{
        if(!pickerReady||migrationBusy)return;
        const all=filteredPicker().slice(localPage*PICKER_SIZE,(localPage+1)*PICKER_SIZE).map(x=>[path,x.name].filter(Boolean).join('/'));
        const remove=all.every(x=>migrationSources.has(x));
        for(const p of all){if(remove)migrationSources.delete(p);else if(![...migrationSources].some(x=>p.startsWith(x+'/'))){for(const x of [...migrationSources])if(x.startsWith(p+'/'))migrationSources.delete(x);migrationSources.add(p)}}
        selectionChanged();
    };
    $('viewMigration').onclick=()=>{if(source==='local')savedSourcePath=path;renderMigration();show('jobs')};
    $('browseSource').onclick=()=>setPicker('source');$('browseTarget').onclick=()=>setPicker('target');
    $('chooseDestination').onclick=()=>{if(!pickerReady||source!=='cloud'||migrationBusy)return;migrationDestination=path;invalidateMigration();renderMigration();show('jobs')};
    $('cancelTarget').onclick=()=>show('jobs');
    $('clearSources').onclick=()=>{migrationSources.clear();selectionChanged()};
    $('sourceDetails').ontoggle=renderSelection;$('selectionPrev').onclick=()=>{selectionPage--;renderSelection()};$('selectionNext').onclick=()=>{selectionPage++;renderSelection()};
    const post=(url,body={})=>api(url,{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify(body)});
    $('queuePause').onclick=async()=>{try{await post('/api/jobs/queue',{paused:!queuePaused});notice(queuePaused?'队列已恢复':'暂停新任务；当前文件处理完后停止');await jobs()}catch(e){error(e)}};
    $('clearCancelled').onclick=async()=>{const state=$('jobFilter').value;if(!['blocked','interrupted','cancelled','missed'].includes(state)||!window.confirm('归档当前筛选状态的记录？历史及续传记录保留，不删除文件。'))return;try{const d=await post('/api/jobs/archive-state',{state});notice('已归档 '+d.cleared+' 条');jobOffset=0;await jobs()}catch(e){error(e)}};
    $('retryState').onclick=async()=>{const state=$('jobFilter').value,mode=$('retryMode').value;if(!['blocked','interrupted','cancelled','missed'].includes(state))return;
        try{const cfg=await api('/api/settings');if(!cfg.cloud_identity)throw new Error('115账户未确认');if(!window.confirm('对所选状态的最新任务使用 '+$('retryMode').selectedOptions[0].textContent+'，当前账户 '+cfg.cloud_identity+'；是否继续？'))return;
        const d=await post('/api/jobs/retry-state',{state,mode,expected_prefix:cfg.values.CLOUD_PREFIX,expected_base:cfg.cloud_identity});notice('已提交 '+d.ids.length+' 条');await jobs()}catch(e){error(e)}};
    $('includeExtras').onchange=()=>{invalidateMigration();renderMigration()};
    $('cancelQueued').onclick=async()=>{if(!window.confirm('取消全部尚未开始的排队任务？当前运行任务不受影响。'))return;const b=$('cancelQueued');b.disabled=true;try{const d=await api('/api/jobs/cancel-queued',{method:'POST',headers:{'X-Gateway-Action':'1'}});notice('已取消 '+d.cancelled+' 条排队任务');await jobs()}catch(e){error(e)}finally{b.disabled=false}};
    $('planMode').onchange=()=>{modeChosen=true;invalidateMigration();renderModes();renderMigration()};
    $('planPrev').onclick=()=>{planPage=Math.max(0,planPage-1);renderPlanRows()};$('planNext').onclick=()=>{planPage++;renderPlanRows()};
    $('previewPlan').onclick=async()=>{
        if(migrationBusy)return;invalidateMigration();const generation=migrationGeneration;
        const data={sources:[...migrationSources],destination:migrationDestination,mode:$('planMode').value,include_extras:$('includeExtras').checked};
        migrationBusy=true;renderMigration();notice();$('planSummary').textContent='正在检查文件…';
        try{
            const d=await api('/api/migration/plan',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify(data)});
            if(generation!==migrationGeneration)return;
            migrationPreview={request:{...data,revision:d.revision},result:d};
            $('planSummary').textContent=d.count+' 个文件 · '+fmt(d.logical_bytes)+(d.skipped?' · 跳过 '+d.skipped+' 项':'')+' · 等待确认';
            $('planDetails').hidden=false;renderPlanRows();
        }catch(e){if(generation===migrationGeneration){$('planSummary').textContent='检查失败，请重试';error(e)}}finally{migrationBusy=false;renderMigration()}
    };
    $('submitPlan').onclick=async()=>{
        if(!migrationPreview||migrationBusy)return;const data=migrationPreview.request;
        migrationBusy=true;renderMigration();notice();
        try{
            const d=await api('/api/migration/submit',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify(data)});
            invalidateMigration();for(const p of data.sources)migrationSources.delete(p);renderSelection();notice('已提交 '+d.ids.length+' 个文件；本地文件未删除');
            await jobs();if(tab==='jobs')$('jobSummary').scrollIntoView({block:'start'});
        }catch(e){invalidateMigration();error(e)}finally{migrationBusy=false;renderMigration()}
    };
    $('checkMounts').onclick=async()=>{const b=$('checkMounts');b.disabled=true;notice();try{const d=await api('/api/migration/mounts');$('mountRows').replaceChildren();for(const r of d.directories){const tr=$('mountRows').insertRow();cell(tr,r.path);cell(tr,r.mount_detected?'独立挂载':'普通目录');cell(tr,r.readable?'可读取':'读取失败')}}catch(e){error(e)}finally{b.disabled=false}};
    renderModes();renderMigration();
}
