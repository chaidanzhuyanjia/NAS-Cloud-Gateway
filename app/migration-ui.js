// Compact migration workflow. Exact paths stay in state and expandable details.
const migrationSources=new Set();
let migrationDestination=null,migrationPreview=null,migrationGeneration=0,planPage=0,modeGeneration=0;
let migrationModes={upload:false,rapid:false,loaded:false},migrationBusy=false;
const leaf=p=>String(p).split('/').filter(Boolean).pop()||'根目录';
function shortName(p){
    const name=leaf(p);
    // Preserve exact original in expandable detail; only abbreviate clearly tagged release names.
    const m=name.match(/^(.+?)[. _-]+((?:19|20)\d{2})[. _-]+(?:(?:2160|1080|720)p|UHD|BluRay|WEB[-.]?DL)(?:[. _-]|$)/i);
    return m?m[1].replace(/\./g,' ')+' ('+m[2]+')':name;
}
function nameDetail(p,secondary){
    const wrap=document.createElement('div');wrap.className='nameBlock';
    const title=document.createElement('span');title.className='fileTitle';title.textContent=shortName(p);wrap.append(title);
    if(secondary){const sub=document.createElement('small');sub.className='fileMeta';sub.textContent=secondary;wrap.append(sub)}
    const detail=document.createElement('details');detail.className='pathDetail';
    const sum=document.createElement('summary');sum.textContent='完整名称 / 路径';
    const text=document.createElement('div');text.textContent=p;detail.append(sum,text);wrap.append(detail);
    return wrap;
}
function invalidateMigration(){
    migrationGeneration++;migrationPreview=null;planPage=0;
    $('planRows').replaceChildren();$('planSummary').textContent='';
    $('planDetails').hidden=true;$('planDetails').open=false;$('submitPlan').disabled=true;
}
function renderModes(){
    for(const id of ['planMode','mode']){
        const el=$(id);
        for(const o of el.options){
            if(o.value==='upload')o.disabled=!migrationModes.upload;
            if(o.value==='rapid')o.disabled=!migrationModes.rapid;
        }
        if(el.selectedOptions[0]?.disabled)el.value=migrationModes.upload?'upload':'verify';
    }
    const mode=$('planMode').value;
    $('modeHint').textContent=!migrationModes.loaded?'正在检查可用的迁移方式…':
        mode==='upload'?'由 OpenList 优先尝试秒传，未命中按已验证限速上传。':
        mode==='rapid'?'只尝试秒传，未命中不上传文件。':
        '仅核对云端已有文件，不上传。'+(!migrationModes.rapid?' 独立仅秒传尚未配置。':'')+(!migrationModes.upload?' 普通迁移暂不可用。':'');
    $('submitPlan').textContent=mode==='verify'?'开始核验':mode==='rapid'?'开始秒传':'开始迁移';
}
async function loadMigrationModes(){
    const n=++modeGeneration;
    try{
        const d=await api('/api/settings');
        if(n!==modeGeneration)return;
        const v=d.values||{};
        const next={loaded:true,upload:d.upload_enabled===true,rapid:!!(v.PAN115_ACCESS_TOKEN_SET&&String(v.PAN115_ROOT_CID||'').match(/^\d+$/))};
        const first=!migrationModes.loaded;const prior=$('planMode').value;
        migrationModes=next;
        if(first&&next.upload)$('planMode').value='upload';
        renderModes();
        if(prior!==$('planMode').value)invalidateMigration();
    }catch(e){
        if(n!==modeGeneration)return;
        migrationModes={loaded:true,upload:false,rapid:false};renderModes();invalidateMigration();
    }finally{if(n===modeGeneration)renderMigration()}
}
function renderMigration(){
    const n=migrationSources.size;
    $('migrationCount').textContent='已选 '+n+' 项';
    $('sourceSummary').textContent=n?'已选 '+n+' 项':'未选择';
    $('viewMigration').disabled=!n;
    $('clearSources').disabled=!n||migrationBusy;
    $('sourceDetails').hidden=!n;
    $('selectedSources').replaceChildren();
    if($('sourceDetails').open){
        for(const p of migrationSources){
            const row=document.createElement('div');row.className='selectionRow';
            row.append(nameDetail(p),button('移除',()=>{migrationSources.delete(p);invalidateMigration();renderMigration()}));$('selectedSources').append(row);
        }
    }
    const dest=$('selectedDestination');dest.replaceChildren();
    if(migrationDestination===null)dest.textContent='请选择保存位置';
    else dest.append(nameDetail('/'+migrationDestination,'115 目标文件夹'));
    const mode=$('planMode').value;
    const allowed=mode==='verify'||(mode==='upload'&&migrationModes.upload)||(mode==='rapid'&&migrationModes.rapid);
    $('previewPlan').disabled=migrationBusy||!n||migrationDestination===null||!migrationModes.loaded||!allowed;
    $('submitPlan').disabled=migrationBusy||!migrationPreview||!allowed;
}
function migrationControl(p){
    const b=button(migrationSources.has(p)?'已选':'选择迁移',()=>{
        if(migrationSources.has(p))migrationSources.delete(p);
        else{
            if([...migrationSources].some(x=>p.startsWith(x+'/'))){notice('上级文件夹已选，不需要重复选择');return}
            for(const x of [...migrationSources])if(x.startsWith(p+'/'))migrationSources.delete(x);
            migrationSources.add(p);
        }
        invalidateMigration();renderMigration();
        if(typeof renderFileRows==='function')renderFileRows();
    });
    b.setAttribute('aria-pressed',String(migrationSources.has(p)));return b;
}
function renderPlanRows(){
    const d=migrationPreview?.result;if(!d)return;
    $('planRows').replaceChildren();
    for(const r of d.rows.slice(planPage*30,planPage*30+30)){
        const tr=$('planRows').insertRow(),label=nameDetail(r.local,'目标：'+leaf(r.cloud));
        const detail=label.querySelector('.pathDetail div');detail.textContent=r.local+' → '+d.cloud_prefix.replace(/\/$/,'')+'/'+r.cloud;
        cell(tr,label);cell(tr,fmt(r.size));
    }
    $('planPage').textContent=(planPage+1)+' / '+Math.max(1,Math.ceil(d.rows.length/30));
    $('planPrev').disabled=planPage===0;$('planNext').disabled=(planPage+1)*30>=d.rows.length;
}
function initMigration(){
    $('viewMigration').onclick=()=>{renderMigration();show('jobs')};
    $('browseSource').onclick=()=>{source='local';path='';page=1;show('files')};
    $('browseTarget').onclick=()=>{source='cloud';path='';page=1;show('files')};
    $('chooseDestination').onclick=()=>{if(source!=='cloud')return;migrationDestination=path;invalidateMigration();renderMigration();show('jobs')};
    $('clearSources').onclick=()=>{migrationSources.clear();invalidateMigration();renderMigration()};
    $('sourceDetails').ontoggle=renderMigration;
    $('planMode').onchange=()=>{invalidateMigration();renderModes();renderMigration()};
    $('planPrev').onclick=()=>{planPage=Math.max(0,planPage-1);renderPlanRows()};
    $('planNext').onclick=()=>{planPage++;renderPlanRows()};
    $('previewPlan').onclick=async()=>{
        invalidateMigration();const generation=migrationGeneration;
        const data={sources:[...migrationSources],destination:migrationDestination,mode:$('planMode').value};
        migrationBusy=true;renderMigration();notice();$('planSummary').textContent='正在检查文件…';
        try{
            const d=await api('/api/migration/plan',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify(data)});
            if(generation!==migrationGeneration)return;
            migrationPreview={request:{...data,revision:d.revision},result:d};
            $('planSummary').textContent=d.count+' 个文件 · '+fmt(d.logical_bytes)+(d.skipped?' · 跳过 '+d.skipped+' 项':'')+' · 等待确认';
            $('planDetails').hidden=false;renderPlanRows();
        }catch(e){if(generation===migrationGeneration){$('planSummary').textContent='检查失败';error(e)}}finally{migrationBusy=false;renderMigration()}
    };
    $('submitPlan').onclick=async()=>{
        if(!migrationPreview||migrationBusy)return;
        const data=migrationPreview.request;
        migrationBusy=true;renderMigration();notice();
        try{
            const d=await api('/api/migration/submit',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify(data)});
            invalidateMigration();notice('已加入 '+d.ids.length+' 个任务');
            for(const p of data.sources)migrationSources.delete(p);
            renderMigration();await jobs();$('jobSummary').scrollIntoView({block:'nearest'});
        }catch(e){invalidateMigration();error(e)}finally{migrationBusy=false;renderMigration()}
    };
    $('checkMounts').onclick=async()=>{
        const b=$('checkMounts');b.disabled=true;notice();
        try{const d=await api('/api/migration/mounts');$('mountRows').replaceChildren();for(const r of d.directories){const tr=$('mountRows').insertRow();cell(tr,r.path);cell(tr,r.mount_detected?'独立挂载':'普通目录 / 未识别');cell(tr,r.readable?'可读取':'读取失败')}if(!d.directories.length)notice('媒体根目录下没有发现可显示的子目录')}catch(e){error(e)}finally{b.disabled=false}
    };
    renderModes();renderMigration();
}
