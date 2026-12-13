// Visual migration workflow: select sources and destination, preview, then submit.
const migrationSources = new Set();
let migrationDestination = null, migrationPreview = null, migrationGeneration = 0;
function invalidateMigration(){
    migrationGeneration++;
    migrationPreview=null;
    $('planRows').replaceChildren();
    $('planSummary').textContent='';
    $('submitPlan').disabled=true;
}
function renderMigration(){
    $('migrationCount').textContent='已选 '+migrationSources.size+' 项';
    $('selectedSources').replaceChildren();
    for(const p of migrationSources){
        const row=document.createElement('div');row.className='selectionRow';
        const label=document.createElement('span');label.textContent=p;
        row.append(label,button('移除',()=>{migrationSources.delete(p);invalidateMigration();renderMigration()}));
        $('selectedSources').append(row);
    }
    if(!migrationSources.size)$('selectedSources').textContent='尚未选择本地文件或文件夹';
    $('selectedDestination').textContent=migrationDestination===null?'尚未选择115目录':'/'+migrationDestination;
    $('previewPlan').disabled=!migrationSources.size||migrationDestination===null;
}
function migrationControl(p){
    const b=button(migrationSources.has(p)?'取消选择':'选择迁移',()=>{
        if(migrationSources.has(p))migrationSources.delete(p);else migrationSources.add(p);
        b.textContent=migrationSources.has(p)?'取消选择':'选择迁移';
        invalidateMigration();renderMigration();
    });return b;
}
function initMigration(){
    $('viewMigration').onclick=()=>{renderMigration();show('jobs')};
    $('browseSource').onclick=()=>{source='local';path='';page=1;show('files')};
    $('browseTarget').onclick=()=>{source='cloud';path='';page=1;show('files')};
    $('chooseDestination').onclick=()=>{if(source!=='cloud')return;migrationDestination=path;invalidateMigration();renderMigration();show('jobs')};
    $('clearSources').onclick=()=>{migrationSources.clear();invalidateMigration();renderMigration()};
    $('planMode').onchange=invalidateMigration;
    $('previewPlan').onclick=async()=>{
        invalidateMigration();const generation=migrationGeneration;
        const data={sources:[...migrationSources],destination:migrationDestination,mode:$('planMode').value};
        $('previewPlan').disabled=true;notice();
        try{
            const d=await api('/api/migration/plan',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify(data)});
            if(generation!==migrationGeneration)return;
            migrationPreview={...data,revision:d.revision};
            $('planSummary').textContent=d.count+' 个文件 · '+fmt(d.logical_bytes)+' · 跳过 '+d.skipped+' 项 · '+d.note;
            for(const r of d.rows){const tr=$('planRows').insertRow();cell(tr,r.local);cell(tr,d.cloud_prefix.replace(/\/$/,'')+'/'+r.cloud);cell(tr,fmt(r.size));}
            $('submitPlan').disabled=false;
        }catch(e){if(generation===migrationGeneration)error(e)}finally{renderMigration()}
    };
    $('submitPlan').onclick=async()=>{
        if(!migrationPreview)return;
        const data=migrationPreview;invalidateMigration();notice();
        try{
            const d=await api('/api/migration/submit',{method:'POST',headers:{'Content-Type':'application/json','X-Gateway-Action':'1'},body:JSON.stringify(data)});
            notice('已加入 '+d.ids.length+' 个任务');
            for(const p of data.sources)migrationSources.delete(p);
            renderMigration();await jobs();
        }catch(e){error(e);renderMigration()}
    };
    $('checkMounts').onclick=async()=>{
        const b=$('checkMounts');b.disabled=true;notice();
        try{
            const d=await api('/api/migration/mounts');$('mountRows').replaceChildren();
            for(const r of d.directories){const tr=$('mountRows').insertRow();cell(tr,r.path);cell(tr,r.mount_detected?'独立挂载':'普通目录 / 未识别');cell(tr,r.readable?'可读取':'读取失败');}
            if(!d.directories.length)notice('媒体根目录下没有发现可显示的子目录');
        }catch(e){error(e)}finally{b.disabled=false}
    };
    renderMigration();
}
