import {Viewer} from './viewer.js';
import {ProjectView, go, recentProjects, uploadProject} from './project.js';

const $ = id=>document.getElementById(id);
const icons={
  cube:'M3 7l9-5 9 5v10l-9 5-9-5Z M3 7l9 5 9-5M12 12v10',
  import:'M4 15v5h16v-5M12 3v12m-5-5 5 5 5-5',
  export:'M4 15v5h16v-5M12 15V3m-5 5 5-5 5 5',
  sample:'M2 5h7l2 2h11v12H2z M12 10v6m-3-3h6',
  clock:'M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0M12 7v5l3 2',
  search:'M3 10a7 7 0 1 0 14 0a7 7 0 1 0-14 0M15 15l6 6',
  down:'M6 9l6 6 6-6',
  left:'M14 5l-7 7 7 7',right:'M10 5l7 7-7 7',
  stack:'M2 7l10-5 10 5-10 5-10-5M2 12l10 5 10-5M2 17l10 5 10-5',
  report:'M5 3h10l4 4v14H5z M9 16v-4m3 4V8m3 8v-5',
  rotate:'M3 9a10 6 0 1 1 0 6m0-10v5h5M12 11v2',
  shield:'M12 2l8 3v6c0 6-5 9-8 11-3-2-8-5-8-11V5z M9 12l2 2 4-4',
  brush:'M11 12l8-10 3 3-10 8m-3-2c-6 0-2 7-7 9 7 1 12-2 10-7z',
  erase:'M5 20l-3-3a2 2 0 0 1 0-3L14 2a2 2 0 0 1 3 0l5 5-13 13H5z M6 10l8 7M8 20h13',
  undo:'M9 5l-6 6 6 6M3 11h11c5 0 7 3 7 8',
  fit:'M3 9V3h6M15 3h6v6M21 15v6h-6M9 21H3v-6M9 12h6M12 9v6',
  spots:'M3 12h4m10 0h4M12 3v4m0 10v4M5 12a7 7 0 1 0 14 0a7 7 0 1 0-14 0M11 12a1 1 0 1 0 2 0a1 1 0 1 0-2 0',
  grid:'M3 3h18v18H3z M9 3v18M15 3v18M3 9h18M3 15h18',
  info:'M12 2a10 10 0 1 0 .01 0M12 8v5m0 3v.2',
  close:'M6 6l12 12M6 18 18 6',
  settings:'M3 6h4m4 0h10M3 12h11m4 0h3M3 18h6m4 0h8M7 4h4v4H7zM14 10h4v4h-4zM9 16h4v4H9z',
  repair:'M11 3l2 6 6 2-6 2-2 6-2-6-6-2 6-2zM19 15v6m-3-3h6',
};
for (const el of document.querySelectorAll('[data-icon]')) {
  el.innerHTML = '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="'+icons[el.dataset.icon]+'"/></svg>';
}

let viewer, info={}, job, project, layers, running=false, dirty=false, layerIndex=1, pathSide='after', layerRequest;
let passLimit=3, scope='all';
const directionHints={
  auto:'尽量避开细节和窄缝。保护笔刷优先。',
  symmetric:'尽量向两侧均分。保护笔刷优先。',
  inner:'按可见性推测内侧。保护笔刷优先。'
};
const nums= ['target','max_move'];
const settings= [...nums,'targetRange','max_moveRange','direction','shape_guard','verify','mode','layer_height','max_passes','defaults','scopeAll','scopeSelected'];
const buttons= [...$('views').children];
const fmt = n=>n==null?'—':Number(n).toLocaleString('zh-CN');
const wait = ms=>new Promise(r=>setTimeout(r,ms));

function alertUser(error) {
  $('notice').querySelector('span').textContent=error.message || String(error);
  $('notice').hidden=false;
}
$('notice').querySelector('button').onclick=()=>{ $('notice').hidden=true; };
function url(value) {
  const link = new URL(value,location.href);
  if (link.origin!==location.origin) throw Error('只允许使用本机服务返回的站内文件。');
  return link.href;
}
async function request(path, options={}, binary=false) {
  let response;
  try {
    response = await fetch(url(path), {cache:'no-store',...options});
  } catch(error) {
    if (error.name === 'AbortError') throw error;
    throw Error('未连接到本机服务，请确认启动窗口仍在运行，然后刷新页面。');
  }
  if (!response.ok) {
    const result=await response.json().catch(()=>({}));
    const err=Error(result.error || '文件读取失败（HTTP '+response.status+'），请重新加载。');
    err.status=response.status;
    throw err;
  }
  return binary ? response.arrayBuffer():response.json();
}
function rangeFill(input) {
  const pct=(input.valueAsNumber-Number(input.min))*100/Math.max(.00001,input.max-input.min);
  input.style.setProperty('--pct', Math.min(100,Math.max(0,pct))+'%');
}

function syncSingleRun(unavailable=false,waiting=false) {
  const local=scope==='selected', count=viewer?.forceCount||0;
  $('scopeBox').hidden=!job;
  $('scopeBox').classList.toggle('is-local',local);
  $('addOpposite').hidden=!local;
  $('scopeSelected').setAttribute('aria-pressed',local);
  $('scopeAll').setAttribute('aria-pressed',!local);
  $('scopeHint').hidden=!local&&!count;
  $('scopeHint').textContent=local ?
    (count?'已选 '+fmt(count)+' 面，只移动选区内部顶点。':'用紫色「修复」笔刷涂选要修的部位。')+
    '可补选薄壁背面，边界和蓝色保护区不动。':
    '紫色区域优先，其他薄壁也会自动修复。';
  $('run').disabled=running || unavailable || !job || (local&&!count);
  const label=local?'修复选定区域':project?'修复此件':'一键修复';
  $('run').querySelector('span').textContent=running?'处理中…':waiting?'等待工程空闲':
    label+($('verify').checked?'并复切':'');
}
function configure() {
  const verify=$('verify').checked;
  $('slicer').disabled=!verify;
  const guard=$('shape_guard').checked;
  $('shapeHint').textContent=guard?'保护表面与尖端，可能少恢复一些走线。':'沿用 v1.2 策略，表面更容易鼓包或起折。';
  $('shapeHint').classList.toggle('warn',!guard);
  $('directionHint').textContent=directionHints[$('direction').value];
  $('max_passes').value=String(verify?passLimit:1);
  $('conditions').textContent=verify ?
    'P2S · 0.4 mm 喷嘴 · PLA Basic。原始方向，100% 落床，无支撑。旋转视图不改变切片方向。实打前请检查悬空和装配间隙。' :
    (info.bbs===false ? '未检测到 Bambu Studio。' : '')+'仅做一轮几何增厚。导出后请在 Bambu Studio 复切。';
  $('pending').hidden = !dirty || !job?.files?.repaired;
  $('save').disabled=running || !job?.files?.repaired || dirty;
  $('save').title=dirty && job?.files?.repaired ? '参数或标记已更改，请先重新修复' : '';
  if (dirty) closeDownloads();
  if (project) project.syncControls();
  else syncSingleRun();
}
function change() {
  dirty=true;
  if (project?.board && nums.every(id=>$(id).validity.valid)) project.remember(parameters());
  configure();
}
function setSettings(params={}, restored=false) {
  scope=params.scope==='selected'?'selected':'all';
  $('verify').checked = info.bbs!==false && (params.verify??true);
  $('shape_guard').checked=params.shape_guard!==false;
  $('mode').value=project ? (['classic','arachne'].includes(params.mode)?params.mode:'project') : params.mode==='arachne'?'arachne':'classic';
  // v1.0 used one pass with symmetric displacement. Do not silently display
  // v1.2 defaults as the parameters that produced a previously saved output.
  $('direction').value=params.direction ?? (restored&&!project?'symmetric':'auto');
  passLimit=params.max_passes ?? (project?2:restored?1:3);
  $('layer_height').value=Number(params.layer_height??.08).toFixed(2)+' mm';
  for (const key of nums) {
    $(key).value=Number(params[key] ?? $(key).defaultValue).toFixed(2);
    $(key+'Range').value=$(key).value;
    rangeFill($(key+'Range'));
  }
  configure();
}
for (const id of nums) {
  const input=$(id), slider=$(id+'Range');
  slider.oninput = ()=>{input.value=slider.valueAsNumber.toFixed(2);rangeFill(slider);change();};
  input.oninput = ()=>{if (input.validity.valid) {slider.value=input.value;rangeFill(slider);} change();};
}
for (const id of ['mode','layer_height','verify','direction','shape_guard']) $(id).onchange=change;
$('max_passes').onchange=()=>{passLimit=Number($('max_passes').value);change();};
$('defaults').onclick=()=>{setSettings({scope});change();};
function setScope(value) {
  if (!job || running || project?.board) return;
  const changed=scope!==value;
  scope=value;
  if (value==='selected' || viewer.mode==='force') tool('force');
  if (changed) change();
}
$('scopeAll').onclick=()=>setScope('all');
$('scopeSelected').onclick=()=>setScope('selected');
$('radius').oninput=()=>{rangeFill($('radius'));$('radiusLabel').textContent=$('radius').value+' px';};
$('radius').oninput();

function progress(stage,percent) {
  $('busy').hidden=!stage;
  $('phase').textContent=stage || '';
  $('progressText').textContent=Number.isFinite(percent)?Math.round(percent)+'%':'';
  if (Number.isFinite(percent)) $('progress').value=percent;
  else $('progress').removeAttribute('value');
}
function lock(value) {
  endPeek();
  $('compare').disabled=value;
  running=value;
  for (const id of ['open','sample','startOpen','startSample','example','recent',...settings]) $(id).disabled=value;
  $('verify').disabled=value || info.bbs===false;
  $('run').disabled=value || !job;
  for (const b of buttons) b.disabled=value || !job || (['fixed','plain'].includes(b.dataset.view) && !job.files.repaired) || (b.dataset.view==='paths' && !layers);
  for (const b of $('modes').children) b.disabled=value;
  if (value) {
    $('notice').hidden=true;
    viewer?.setMode('orbit');
    closeDownloads();
  } else progress('');
  configure();
}
function showStats(data) {
  const s=data.stats, fixed=Boolean(data.files.repaired), afterOnly=s.baseline_unavailable===true;
  const verified=!afterOnly && s.missing!=null;
  const kept=s.selected_pass===0;
  $('results').hidden=false;
  $('resultsTitle').textContent=kept?'已保留原件':fixed?'修复结果':'检测结果';
  $('save').querySelector('.wide').textContent=kept?'原件':'修复件';
  $('save-stl').querySelector('span').textContent=kept?'保留的原始 STL':'修复后的 STL';
  $('verified').textContent=afterOnly?'仅修复件已复切':verified?'已复切':fixed?'未复切':'';
  $('area').textContent=Number(s.thin_area).toFixed(2)+' mm²';
  $('motion').hidden=!fixed;
  $('moved').textContent=fmt(s.moved)+' / '+Number(s.max_move??0).toFixed(3)+' mm';
  $('shapeRow').hidden=!fixed || (s.shape_guard==null && s.max_bend==null);
  $('shapeStatus').textContent=s.shape_guard==null?'':s.shape_guard?'已开启':'未开启';
  $('maxBend').textContent=Number.isFinite(s.max_bend)?'最大面夹角变化 '+s.max_bend.toFixed(2)+'°':'';
  $('creaseRow').hidden=!fixed || (s.crease_before==null && s.crease_after==null);
  $('creases').textContent=fmt(s.crease_before)+' → '+fmt(s.crease_after)+' 条';
  $('passRow').hidden=s.passes==null && s.selected_pass==null;
  const choice=s.selected_pass===0?'保留原件':s.selected_pass!=null?'采用第 '+fmt(s.selected_pass)+' 轮':'';
  $('passes').textContent=[s.passes!=null?'已试 '+fmt(s.passes)+' 轮':'',choice].filter(Boolean).join('，');
  $('passes').classList.toggle('warn',s.selected_pass===0);
  $('biasRow').hidden=s.biased_pairs==null;
  $('biased').textContent=fmt(s.biased_pairs)+' 个采样点';
  $('sectionRow').hidden=!verified || !('section_before' in s || 'section_after' in s);
  const percentage=n=>Number.isFinite(n)?n.toFixed(2)+'%':'未评估';
  $('afterOnly').hidden=!afterOnly;
  $('firstLayerRow').hidden=!afterOnly || !Number.isFinite(s.first_layer_coverage);
  $('afterHitsRow').hidden=!afterOnly || !s.samples || s.remaining==null;
  if (afterOnly) {
    $('firstLayerRate').textContent=percentage(s.first_layer_coverage);
    $('afterHits').textContent=fmt(s.samples-s.remaining)+' / '+fmt(s.samples);
  }
  $('sectionRate').textContent=s.section_before==null && s.section_after==null ?
    '未评估':percentage(s.section_before)+' → '+percentage(s.section_after);
  $('gapRow').hidden=!verified || !('gap_risks' in s);
  $('gaps').textContent=s.gap_risks!=null?fmt(s.gap_risks)+' 个采样点':'未评估';
  $('gaps').classList.toggle('warn',s.gap_risks>0);
  const pre=s.continuity_before,post=s.continuity_after;
  $('splitRow').hidden=$('turnRow').hidden=!(pre&&post);
  $('raftRow').hidden=!s.raft_lift_mm;
  $('jumpRow').hidden=true;
  if(s.raft_lift_mm) $('lift').textContent=Number(s.raft_lift_mm).toFixed(2)+' mm';
  if(pre&&post) {
    $('splits').textContent=pre.split_layers+' → '+post.split_layers+' 层';
    $('turns').textContent=pre.return_layers+' → '+post.return_layers+' 层';
    const z=post.first_z??pre.first_z;
    if(z!=null && layers?.print_z?.length) {
      $('jumpRow').hidden=false;
      $('jumpBreak').textContent=(post.first_z!=null?'修复后':'原件')+' Z '+Number(z).toFixed(2)+' mm';
      $('jumpBreak').onclick=()=>{
        pathSide=post.first_z!=null?'after':'before';
        layerIndex=1+layers.print_z.reduce((k,h,i)=>Math.abs(h-z)<Math.abs(layers.print_z[k]-z)?i:k,0);
        view('paths');
        const issue=layers.issues?.findIndex(e=>e.side===pathSide&&e.print_z===z&&e.kind==='split');
        if(issue>=0) {
          $('issueSelect').value=String(issue);
          viewer.focusIssue(layers.issues[issue].xyz);
        }
      };
    }
  }
  $('coverage').hidden=!verified;
  const selected=s.selection;
  $('selectionResult').hidden=!selected;
  if (selected) $('selectionResult').textContent='选区 '+fmt(selected.faces)+' 面 · 实际变动 '+fmt(selected.changed_faces)+' 面';
  $('rateTitle').textContent=selected?'选区缺失采样点恢复率':'原缺失采样点恢复率';
  if (verified) {
    const sample=selected??s;
    const rate=sample.missing ? 100*sample.recovered/sample.missing : 0;
    $('rate').textContent=sample.missing ? rate.toFixed(1)+'%' : '无原缺失点';
    $('coverage').querySelector('.meter div').style.width=rate+'%';
    for (const key of ['missing','recovered','lost']) $(key).textContent=fmt(sample[key]);
    $('lost').classList.toggle('warn',sample.lost>0);
    const remaining = s.remaining ?? s.missing-s.recovered+s.lost;
    $('net').textContent=selected?'选区剩余 '+fmt(selected.remaining)+' 个缺失点，整件剩余 '+fmt(remaining)+' 个（含新增）。下方指标为整件统计。':
      kept?'保留原件，缺失点数不变。':'修复后仍有 '+fmt(remaining)+' 个缺失点（含新增）';
  }
  const warnings=$('warnings');
  warnings.replaceChildren();
  for (const warning of data.warnings || []) {
    const p=document.createElement('p');
    p.textContent=warning;
    warnings.append(p);
  }
  $('file').hidden=false;
  $('openBBS').hidden=!!project || !data.files.project || !info.bbs;
  if (project) $('downloads').querySelector('p').textContent='此处只导出单件。要保存完整工程，请返回盘列表，勾选写回并导出新 3MF。';
  $('filename').textContent=data.name;
  $('file').title=data.name;
  const dimensions=size=>size.map(x=>Number(x).toFixed(2)).join(' × ');
  const original=dimensions(s.size), output=s.output_size ? dimensions(s.output_size) : original;
  $('dims').textContent=original+(output!==original ? ' → '+output:'')+' mm　原件 '+fmt(s.faces)+' 面';
  $('dims').title=data.name+(output!==original ? '　原始外形尺寸 → 修复后外形尺寸':'　原始外形尺寸');
  for (const [key,file] of [['stl','repaired'],['project','project'],['report','report']]) {
    const a=$('save-'+key);
    a.hidden=!data.files[file] || (project && key==='project');
    if (!a.hidden) a.href=url(data.files[file]);
    else a.removeAttribute('href');
  }
  document.querySelector('.settings').scrollTop=0;
}

async function monitor(start, fresh) {
  if (running) return;
  lock(true);
  progress(fresh?'正在载入模型':'准备修复');
  try {
    const {id} = await start();
    if (!id) throw Error('本机服务未返回任务编号，请重新导入。');
    const route='/api/jobs/'+encodeURIComponent(id);
    let data;
    while (true) {
      data=await request(route);
      if (data.parent) {
        const parent=data.parent;
        if (!project) {
          location.replace(go({project:parent.project,part:parent.object,job:id}));
          return;
        }
        if (parent.project!==project.id || String(parent.object)!==project.part) throw Error('此记录属于其他零件，请返回原工程重选。');
      }
      if (data.status==='error') throw Error(data.error || '处理失败，请检查模型和切片参数。');
      if (data.status==='ready' || data.status==='done') break;
      if (data.status!=='running') throw Error('未知任务状态，请重试。');
      progress(data.stage||'处理模型',data.progress);
      await wait(600);
    }
    progress('生成三维预览');
    const f=data.files;
    const [source, flags, fixed, paths, fixedFlags] = await Promise.all([
      fresh?request(f.original,{},true):null,
      request(f.flags,{},true),
      f.repaired?request(f.repaired,{},true):null,
      f.layers?request(f.layers):null,
      f.repaired_flags?request(f.repaired_flags,{},true):null
    ]);
    if (!flags.byteLength || flags.byteLength!==data.stats.faces) throw Error('面标记和模型不匹配，请重新扫描。');
    viewer.load(source,new Uint8Array(flags),fixed,fresh,fixedFlags?new Uint8Array(fixedFlags):null);
    job=data;
    layers=paths?.z?.length ? paths:null;
    const jump=$('issueSelect');
    jump.replaceChildren(new Option('定位断线或折返',''));
    jump.disabled=!layers?.issues?.length;
    for(const [i,e] of (layers?.issues||[]).entries()) {
      const kind=e.kind==='split'?'断线 '+Number(e.gap).toFixed(3)+' mm':'折返';
      jump.add(new Option((e.side==='before'?'原件':'修复后')+' · Z '+Number(e.print_z).toFixed(2)+' · '+kind,String(i)));
    }
    if (fresh && f.repaired) {
      const explicit=project && data.params?.verify && data.params?.mode!==project.current?.mode;
      setSettings(project?{...data.params,mode:explicit?data.params.mode:'project'}:data.params||{},true);
    } else if (fresh && !project) {
      // A previous part's saved Arachne setting does not carry to a new STL.
      $('mode').value='classic';
      scope='all';
    }
    if (fresh && (data.params?.protect?.length || data.params?.force?.length)) {
      for (const i of data.params.force||[]) viewer.marks.set(i,6);
      for (const i of data.params.protect||[]) viewer.marks.set(i,5);
      viewer.updateCounts();
    }
    $('intro').hidden=true;
    showStats(data);
    dirty=false;
    pathSide='after';
    $('before').disabled=!layers?.before;
    $('before').title=layers && !layers.before?'原件未生成走线':'';
    const layerLabel=document.querySelector('label[for=layerNo]');
    layerLabel.textContent=layers?.before?'对照层':'打印层';
    layerLabel.title=layers?.before?'合并修复前后的打印层高度，同一编号对应相同的打印高度。':'仅显示修复件的走线。';
    layerIndex=layers?Math.ceil(layers.z.length*.5):1;
    view(fixed?'fixed':'scan');
    history.replaceState(null,'',go(project?{project:project.id,part:project.part,job:id}:{job:id}));
  } catch(err) {
    alertUser(err);
  } finally {
    lock(false);
    if (project) project.refresh();
  }
}

async function upload(file) {
  if (!file || running) return;
  if (/\.3mf$/i.test(file.name)) {
    lock(true);
    progress('正在导入 3MF');
    try {
      const id=await uploadProject(file,progress);
      location.assign(go({project:id}));
    } catch (err) {lock(false);alertUser(err);}
    return;
  }
  if (!/\.stl$/i.test(file.name)) return alertUser('请选择一个 STL 或 3MF 文件。');
  if (file.size>100000084) return alertUser('文件过大，请先简化到 200 万面以内，另存为二进制 STL。');
  const start=()=>request('/api/upload?name='+encodeURIComponent(file.name),{
    method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file});
  if (project) {
    lock(true);
    progress('正在导入 STL');
    try {location.assign(go({job:(await start()).id}));}
    catch (err) {lock(false);alertUser(err);}
  } else monitor(start,true);
}
function sample() {
  monitor(()=>info.demo ? {id:info.demo}:request('/api/sample',{method:'POST'}),true);
}
function parameters() {
  return {
    verify:$('verify').checked,mode:$('mode').value,
    direction:$('direction').value,max_passes:$('verify').checked?passLimit:1,
    shape_guard:$('shape_guard').checked,
    target:$('target').valueAsNumber,max_move:$('max_move').valueAsNumber
  };
}
function run() {
  if (running || (!job && !project?.board)) return;
  for (const id of nums) if (!$(id).reportValidity()) return;
  const params=parameters();
  if (project?.board) return project.runBatch(params);
  const config={...params,...viewer.selection(),scope};
  if (scope==='selected' && !config.force.length) {
    tool('force');
    return alertUser('请先用紫色修复笔刷涂选区域。');
  }
  if (project) return monitor(()=>project.runSingle(config),false);
  config.layer_height=parseFloat($('layer_height').value);
  monitor(()=>request('/api/jobs/'+encodeURIComponent(job.id)+'/run',{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(config)}),false);
}
$('open').onclick=$('startOpen').onclick=()=>$('stl').click();
$('example').onclick=async()=>{
  if (running || !info.thin_walls) return;
  lock(true);
  progress('正在创建薄壁测试工程');
  try {
    const {id}=await request('/api/projects/example',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    if (!id) throw Error('未能创建测试工程。');
    try {sessionStorage.setItem('mesh-rescue-example-'+id,'1');} catch {}
    location.assign(go({project:id}));
  } catch (error) {lock(false);alertUser(error);}
};
$('recent').onclick=()=>recentProjects(request);
$('sample').onclick=$('startSample').onclick=sample;
$('run').onclick=run;
$('stl').onchange=e=>{upload(e.target.files[0]);e.target.value='';};
window.addEventListener('dragover',e=>{
  e.preventDefault();
  $('drop').hidden=running || !e.dataTransfer.types.includes('Files');
});
window.addEventListener('dragleave',e=>{if (!e.relatedTarget) $('drop').hidden=true;});
window.addEventListener('drop',e=>{
  e.preventDefault();
  $('drop').hidden=true;
  if (e.dataTransfer.files.length!==1) return alertUser('每次只可导入一个 STL 或 3MF 文件。');
  upload(e.dataTransfer.files[0]);
});
function closeDownloads() {
  $('downloads').hidden=true;
  $('save').setAttribute('aria-expanded','false');
}
$('save').onclick=()=>{
  $('downloads').hidden=!$('downloads').hidden;
  $('save').setAttribute('aria-expanded',!$('downloads').hidden);
};
$('openBBS').onclick=async()=>{
  if (running || !job?.files?.project || dirty) return;
  if (!window.confirm('请先保存 Bambu Studio 中正在编辑的工程。新工程未启用支撑，打印前请检查姿态、悬空和装配间隙。\n\n现在打开新工程？')) return;
  $('openBBS').disabled=true;
  try {
    await request('/api/jobs/'+encodeURIComponent(job.id)+'/open',{method:'POST'});
  } catch (err) { alertUser(err); }
  finally { $('openBBS').disabled=false; }
};
document.addEventListener('click',e=>{if (!e.target.closest('#save')) closeDownloads();});

function setLayer(value) {
  if (viewer.view!=='paths' || !layers) return;
  layerIndex=Math.max(1,Math.min(layers.z.length,Math.round(Number(value)||1)));
  const i=layerIndex-1;
  $('layerNo').value=$('layer').value=layerIndex;
  $('prev').disabled=layerIndex<=1;
  $('next').disabled=layerIndex>=layers.z.length;
  const bed=layers.print_z?.[i];
  const picked=layers.issues?.[$('issueSelect').value];
  if(picked && picked.print_z!==bed) $('issueSelect').value='';
  $('z').textContent=(bed!=null ? '平台 Z ' : '模型 Z ')+Number(bed??layers.z[i]).toFixed(2)+' mm';
  $('z').title='模型 Z '+Number(layers.z[i]).toFixed(2)+' mm';
  $('before').setAttribute('aria-pressed',pathSide==='before');
  $('after').setAttribute('aria-pressed',pathSide==='after');
  rangeFill($('layer'));
  layerRequest?.abort();
  layerRequest=new AbortController();
  const {signal}=layerRequest;
  viewer.clearLayer();
  $('hints').textContent='正在读取走线…';
  request(layers[pathSide].replace('{i}',String(i)),{signal},true).then(buffer=>{
    if (signal.aborted || viewer.view!=='paths') return;
    if (buffer.byteLength % 20) throw Error('走线数据不完整，请重新复切。');
    viewer.drawLayer(new Float32Array(buffer),pathSide==='after',$('centerline').checked);
    $('hints').textContent=buffer.byteLength?'走线宽度示意　拖动平移　↑ ↓ 切层':'本层无模型挤出走线';
  }).catch(err=>{
    if (signal.aborted) return;
    $('hints').textContent='本层读取失败';
    alertUser(err);
  });
}
$('prev').onclick=()=>setLayer(layerIndex-1);
$('next').onclick=()=>setLayer(layerIndex+1);
$('layer').oninput=e=>setLayer(e.target.value);
$('layerNo').onchange=e=>setLayer(e.target.value);
$('layerNo').onkeydown=e=>{if (e.key==='Enter') e.target.blur();};
$('centerline').onchange=()=>setLayer(layerIndex);
$('issueSelect').onchange=()=>{
  const id=$('issueSelect').value;
  if(!id){viewer.fit();return;}
  const issue=layers.issues[Number(id)];
  pathSide=issue.side;
  const index=layers.print_z.reduce((k,h,i)=>Math.abs(h-issue.print_z)<Math.abs(layers.print_z[k]-issue.print_z)?i:k,0);
  setLayer(index+1);
  viewer.focusIssue(issue.xyz);
};
for (const side of ['before','after']) $(side).onclick=()=>{pathSide=side;setLayer(layerIndex);};

function view(name) {
  endPeek();
  layerRequest?.abort();
  for (const b of buttons) b.setAttribute('aria-pressed',b.dataset.view===name);
  viewer.show(name);
  $('compare').hidden=!['plain','fixed'].includes(name);
  $('layerPanel').hidden=name!=='paths';
  if (name==='paths') {
    $('layerNo').max=$('layer').max=layers.z.length;
    $('layerTotal').textContent='/ '+layers.z.length;
    setLayer(layerIndex);
  } else $('hints').textContent='左键旋转　右键平移　滚轮缩放';
}
for (const b of buttons) b.onclick=e=>{
  view(b.dataset.view);
  // Mouse selection should leave the viewport ready for Space. Preserve native
  // keyboard focus when switching tabs with Enter or Space.
  if (e.detail>0) b.blur();
};
let peekSource=null;
const compare=$('compare');
function beginPeek(source) {
  if (peekSource!==null || running || compare.hidden || !viewer?.fixed) return;
  peekSource=source;
  viewer.peekOriginal(true);
  compare.setAttribute('aria-pressed','true');
  compare.querySelector('span').textContent='正在看原件';
  for (const b of buttons) b.setAttribute('aria-pressed',b.dataset.view==='original');
}
function endPeek() {
  if (peekSource===null) return;
  peekSource=null;
  viewer.peekOriginal(false);
  compare.setAttribute('aria-pressed','false');
  compare.querySelector('span').textContent='按住看原件';
  for (const b of buttons) b.setAttribute('aria-pressed',b.dataset.view===viewer.view);
}
compare.addEventListener('pointerdown',e=>{
  if (e.button!==0 || peekSource!==null) return;
  e.preventDefault();
  compare.setPointerCapture(e.pointerId);
  beginPeek(e.pointerId);
});
for (const type of ['pointerup','pointercancel','lostpointercapture']) {
  compare.addEventListener(type,e=>{ if (peekSource===e.pointerId) endPeek(); });
}
window.addEventListener('blur',endPeek);
window.addEventListener('pagehide',endPeek);
document.addEventListener('visibilitychange',endPeek);
document.addEventListener('focusin',e=>{ if (e.target!==compare) endPeek(); });
document.addEventListener('keyup',e=>{
  if (peekSource==='keyboard' && e.code==='Space') {
    e.preventDefault();
    endPeek();
  }
});
function tool(mode) {
  endPeek();
  if (mode!=='orbit' && viewer.view!=='scan') view('scan');
  viewer.setMode(mode);
  $('hints').textContent=mode==='orbit'?'左键旋转　右键平移　滚轮缩放':
    mode==='force'?(scope==='selected'?'仅修复紫色选区　V 旋转':'优先增厚选中的薄壁　V 旋转'):
    mode==='protect'?'蓝色保护优先，先擦除再改选　V 旋转':'只擦除可见面　V 旋转';
}
for (const b of $('modes').children) b.onclick=()=>tool(b.dataset.mode);
$('fit').onclick=()=>viewer.fit();
$('spots').onclick=()=>viewer.toggleSpots();
$('grid').onclick=()=>viewer.toggleGrid();
$('undo').onclick=()=>viewer.undo();
$('clear').onclick=()=>viewer.clear();
$('addOpposite').onclick=async()=>{
  if (running || !job || scope!=='selected' || !$('target').reportValidity()) return;
  const marks=viewer.selection();
  if (!marks.force.length) return;
  lock(true);
  progress('查找薄壁背面');
  try {
    const bytes=await request('/api/jobs/'+encodeURIComponent(job.id)+'/opposite',{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...marks,target:$('target').valueAsNumber})
    },true);
    if (!viewer.addOpposite(new Uint32Array(bytes))) {
      alertUser('没有可补选的背面。仅匹配小于目标厚度、未被保护的薄壁。');
    }
  } catch (e) {alertUser(e);}
  finally {lock(false);tool('force');}
};
document.addEventListener('keydown',e=>{
  if (e.key==='Escape') {
    endPeek();
    closeDownloads();
    $('notice').hidden=true;
    if (job && viewer.view!=='paths') tool('orbit');
    return;
  }
  if (!job || running || e.isComposing || e.target.isContentEditable || e.target.matches('input,select,textarea')) return;
  if (e.code==='Space' && !compare.hidden && !e.ctrlKey && !e.altKey && !e.metaKey) {
    if (e.target!==compare && e.target.closest('button,a,[role=button]')) return;
    e.preventDefault();
    if (!e.repeat) beginPeek('keyboard');
    return;
  }
  if (peekSource!==null) return;
  if (e.key.toLowerCase()==='z' && (e.ctrlKey || e.metaKey) && viewer.view==='scan') {
    e.preventDefault();viewer.undo();return;
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key.toLowerCase()==='f') viewer.fit();
  if (e.key.toLowerCase()==='h' && ['fixed','plain'].includes(viewer.view)) view(viewer.view==='fixed'?'plain':'fixed');
  if (e.key.toLowerCase()==='m' && !$('spots').hidden) viewer.toggleSpots();
  if (viewer.view==='paths') {
    if (e.key==='ArrowUp' || e.key==='ArrowDown') {
      e.preventDefault();
      setLayer(layerIndex+(e.key==='ArrowUp'?1:-1));
    }
    return;
  }
  const mode=({v:'orbit',b:'force',p:'protect',e:'erase'})[e.key.toLowerCase()];
  if (mode) tool(mode);
});

async function boot() {
  const query=new URL(location.href).searchParams;
  const id=query.get('project'),part=query.get('part'),jobQuery=query.get('job');
  const board=id&&!part;
  try {
    if (!board) viewer=new Viewer(change);
  } catch (err) {
    console.error(err);
    alertUser('无法启动三维视图。请使用启用 WebGL 和图形加速的 Edge 或 Chrome 浏览器。');
    if (id) {$('projectBack').href=go({project:id});$('projectBack').hidden=false;}
    return;
  }
  try {
    info=await request('/api/info');
  } catch (err) {
    alertUser(err);
  }
  $('sample').hidden=$('startSample').hidden=!(info.sample||info.demo);
  $('thinTest').hidden=!info.thin_walls || Boolean(id||jobQuery);
  if (!$('thinTest').hidden) {
    const updateReport=status=>{
      const link=$('regression');
      link.hidden=!status;
      const label={pass:'通过',regression:'有退化',error:'失败',running:'运行中',incompatible:'不可比'}[status];
      link.textContent=label?'回归报告 · '+label:'回归报告';
      link.style.color=status==='pass'?'':status==='running'?'#155e88':'#b63a10';
    };
    updateReport(info.regression);
    const timer=setInterval(async()=>{
      if (job || project) {clearInterval(timer);return;}
      if (!document.hidden) {
        try {updateReport((await request('/api/info')).regression);} catch {}
      }
    },15000);
  }
  if (id) project=new ProjectView({
    id,part,job:jobQuery,bbs:info.bbs,request,url,alert:alertUser,
    locked:()=>running,dirty:()=>dirty,loaded:()=>job?.id,
    defaults:params=>setSettings(params||{}),
    configure,syncSingleRun,detail:jobId=>monitor(()=>({id:jobId}),true)
  });
  setSettings();
  lock(false);
  if (project) await project.refresh();
  else if (jobQuery) await monitor(()=>({id:jobQuery}),true);
}
boot();

