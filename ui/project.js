/* Multi-plate project list. Mesh data is fetched only by the single-part page.
 * Server text (including file names and warnings) is always inserted as text. */
const $ = id => document.getElementById(id);
const statusLabels={importing:'正在导入',scanning:'初筛中',ready:'就绪',working:'处理中',exporting:'正在导出',error:'失败'};
const objectLabels={pending:'待筛查',scanning:'筛查中',ready:'已筛查',queued:'排队中',preparing:'准备模型',repairing:'修复中',done:'已修复',error:'处理失败'};
const risks={high:'高风险',medium:'中风险',low:'低风险',unknown:'未评估'};
const modeName=m=>m==='classic'?'经典':m==='arachne'?'Arachne':'跟随工程';
const num=n=>Number(n).toLocaleString('zh-CN');
const isBusy=s=>['importing','scanning','working','exporting'].includes(s);
const inQueue=o=>['queued','preparing','repairing'].includes(o.status);
const risky=o=>['medium','high'].includes(o.analysis?.risk);
const writable=o=>Boolean(o.job && !inQueue(o) && (o.can_export??(o.stats?.selected_pass>0)));
const linked=(o,id)=>Boolean(o && id && [o.source,o.job,o.current].includes(id));
const latestJob=o=>o?.current || o?.job || o?.source;
const rowKey=o=>String(o.id);
const post=body=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
function el(tag, text, css) {
  const n=document.createElement(tag);
  if (text!=null) n.textContent=text;
  if (css) n.className=css;
  return n;
}
function button(name, action, css='') {
  const b=el('button',name,css);
  b.onclick=action;
  return b;
}
function stamp(value) {
  if (!value) return '';
  const d=new Date(typeof value==='number'?value*(value<1e11?1000:1):value);
  return Number.isFinite(+d)?d.toLocaleString('zh-CN',{hour12:false}):String(value);
}
function modal(title) {
  $('dialogTitle').textContent=title;
  $('dialogBody').replaceChildren();
  $('dialogActions').replaceChildren();
  if (!$('projectDialog').open) $('projectDialog').showModal();
  return $('dialogBody');
}
function dismiss() {$('projectDialog').close();}
$('closeDialog').onclick=dismiss;

export function go(params) {
  const locationUrl=new URL(location.href);
  locationUrl.search=new URLSearchParams(params);
  locationUrl.hash='';
  return locationUrl.href;
}

export async function recentProjects(request) {
  const body=modal('最近工程');
  const pending=el('p','正在读取本机工程…');
  body.append(pending);
  try {
    const {projects}=await request('/api/projects');
    if (!body.contains(pending)) return;
    body.replaceChildren();
    if (!projects.length) body.append(el('p','还没有导入过 3MF 工程。'));
    for (const p of projects) {
      const a=el('a',null,'project-line');
      a.href=go({project:p.id});
      const text=el('div',null,'line-text');
      const updated=p.updated??p.updated_at??p.modified;
      text.append(el('strong',p.name),el('p',updated?'修改于 '+stamp(updated):'导入于 '+stamp(p.created)));
      if (p.error) text.append(el('p',p.error,'failure'));
      a.append(text,el('span',statusLabels[p.status]??p.status,p.status==='error'?'failure':'pass'));
      body.append(a);
    }
  } catch (e) {pending.textContent=e.message;}
}

export function uploadProject(file, progress) {
  return new Promise((resolve,reject)=>{
    if (!file.size || file.size>2*1024**3) return reject(Error('请导入非空的 3MF，文件大小不能超过 2 GiB。'));
    const xhr=new XMLHttpRequest();
    xhr.open('POST','/api/projects/upload?name='+encodeURIComponent(file.name));
    xhr.responseType='json';
    xhr.upload.onprogress=e=>{
      if (e.loaded===file.size) progress('正在读取工程结构');
      else progress('导入本机工程',100*e.loaded/file.size);
    };
    xhr.onerror=()=>reject(Error('本机服务连接中断，未完成导入。'));
    xhr.onload=()=>{
      if (xhr.status>=200 && xhr.status<300 && xhr.response?.id) resolve(xhr.response.id);
      else reject(Error(xhr.response?.error || '3MF 导入失败，请检查文件并重试。'));
    };
    xhr.send(file);
  });
}

function partialCheck(box,rows,fn) {
  const n=rows.filter(fn).length;
  box.disabled=!rows.length;
  box.checked=!!rows.length && n===rows.length;
  box.indeterminate=n>0 && n<rows.length;
}

export class ProjectView {
  constructor(opts) {
    this.hooks=opts;
    this.id=opts.id;
    this.part=opts.part;
    this.api='/api/projects/'+encodeURIComponent(opts.id);
    this.board=!this.part;
    this.state=null;
    this.current=null;
    this.pending=false;
    this.stopping=false;
    this.initialized=false;
    this.connected=false;
    this.fetchNumber=0;
    this.storage='mesh-rescue-list-'+this.id;
    try {this.prefs=JSON.parse(sessionStorage.getItem(this.storage))||{};} catch {this.prefs={};}
    this.selected=new Set(this.prefs.selected||[]);
    this.writes=new Map(this.prefs.writes||[]);
    this.acceptedOld=new Set(this.prefs.acceptedOld||[]);
    try {this.example=sessionStorage.getItem('mesh-rescue-example-'+this.id)==='1';} catch {}
    this.plate=this.prefs.plate||'';
    this.expanded=new Set();
    this.bind();
  }

  persist() {
    Object.assign(this.prefs,{selected:[...this.selected],writes:[...this.writes],plate:this.plate,acceptedOld:[...this.acceptedOld]});
    try {sessionStorage.setItem(this.storage,JSON.stringify(this.prefs));} catch { /* session storage may be disabled */ }
  }

  remember(params) {
    if (!this.board || !this.initialized) return;
    this.prefs.settings=params;
    this.persist();
  }

  bind() {
    document.body.classList.add(this.board?'board':'part');
    $('projectBoard').hidden=!this.board;
    $('stage').hidden=this.board;
    $('projectInfo').hidden=false;
    $('projectBack').hidden=this.board;
    $('projectBack').href=go({project:this.id});
    $('partListLink').href=go({project:this.id});
    $('partListLink').hidden=this.board;
    $('save').parentElement.hidden=this.board;
    $('exportHistory').hidden=!this.board;
    $('writeBar').hidden=!this.board;
    $('repairScope').hidden=!this.board;
    $('mode').add(new Option('跟随工程','project'),0);
    $('mode').value='project';
    $('layer_height').disabled=true;
    $('layer_height').title='沿用工程层高';
    if (!this.board) {
      $('writePart').onchange=()=>{
        if (this.current) this.markWrite(this.current,$('writePart').checked);
      };
      return;
    }
    for (const name of ['notice','busy','drop']) $('projectBoard').append($(name));
    $('partSearch').value=this.prefs.query||'';
    $('partFilter').value=this.prefs.filter||'all';
    $('partSearch').oninput=$('partFilter').onchange=()=>{
      this.prefs.query=$('partSearch').value;
      this.prefs.filter=$('partFilter').value;
      this.persist(); this.renderList(true);
    };
    $('selectParts').onchange=e=>{
      for (const o of this.visible.filter(o=>o.editable)) this.setSelected(o,e.target.checked);
      this.renderList();
    };
    $('selectWrites').onchange=e=>{
      for (const o of this.visible.filter(o=>writable(o) && o.status!=='error')) this.markWrite(o,e.target.checked);
      this.renderList();
    };
    $('selectRisk').onclick=()=>{
      for (const o of this.visible.filter(o=>o.editable && risky(o))) this.setSelected(o,true);
      this.renderList();
    };
    $('clearParts').onclick=()=>{this.selected.clear();this.persist();this.renderList();};
    $('writeAll').onclick=()=>{
      const available=this.objects.filter(o=>writable(o) && o.status!=='error');
      if (this.writes.size && available.every(o=>this.writes.has(rowKey(o)))) this.writes.clear();
      else for (const o of available) this.writes.set(rowKey(o),o.job);
      this.persist();this.renderList();
    };
    $('scanControl').onclick=()=>this.scanControl();
    $('exportProject').onclick=()=>this.confirmExport();
    $('exportHistory').onclick=()=>this.history();
    $('partScroll').onscroll=()=>{
      this.prefs.scrollTop=$('partScroll').scrollTop;
      this.persist();
    };
  }

  get objects() {return this.state?.objects||[];}
  get ready() {return this.state?.status==='ready' && !this.pending && this.connected;}
  get canVerify() {return Boolean(this.hooks.bbs && this.state?.profile?.verify && this.current?.verify!==false);}
  get edited() {return this.objects.filter(o=>writable(o) && this.writes.get(rowKey(o))===o.job);}
  get picked() {return this.objects.filter(o=>o.editable && this.selected.has(rowKey(o)));}
  get exports() {return this.state?.exports||[];}

  setSelected(o,yes) {
    if (yes) this.selected.add(rowKey(o)); else this.selected.delete(rowKey(o));
  }
  markWrite(o,yes) {
    if (yes && writable(o)) this.writes.set(rowKey(o),o.job); else this.writes.delete(rowKey(o));
    if (yes && o.status==='error') this.acceptedOld.add(rowKey(o)); else this.acceptedOld.delete(rowKey(o));
    this.persist();
  }

  async refresh() {
    clearTimeout(this.timer);
    const index=++this.fetchNumber;
    try {
      const data=await this.hooks.request(this.api);
      if (index!==this.fetchNumber) return;
      this.connected=true;
      this.state=data;
      this.current=this.objects.find(o=>rowKey(o)===this.part);
      if (!isBusy(data.status)) this.stopping=false;
      else if (data.stopping) this.stopping=true;
      if (data.status!=='importing' && !this.initialized && data.profile) {
        this.initialized=true;
        this.hooks.defaults(this.board?this.prefs.settings:null);
      }
      if (this.board) {
        if (data.status!=='importing' && data.status!=='error') {
          const active=new Map(this.objects.map(o=>[rowKey(o),o]));
          for (const id of this.selected) if (!active.get(id)?.editable) this.selected.delete(id);
          for (const [id,job] of this.writes) {
            const o=active.get(id);
            if (!o || !writable(o) || job!==o.job || (o.status==='error' && !this.acceptedOld.has(id))) {
              this.writes.delete(id);
              this.acceptedOld.delete(id);
            }
          }
          if (this.plate && !data.plates.some(p=>String(p.id)===this.plate)) this.plate='';
        }
        this.render();
      } else {
        this.describe();
        this.hooks.configure();
        if (!this.opened && data.status!=='importing') {
          this.opened=true;
          const o=this.current;
          if (!o) throw Error('这个工程中没有此零件，请返回工程重新选择。');
          const requested=this.hooks.job;
          const id=linked(o,requested)?requested:latestJob(o);
          if (requested && requested!==id) {
            this.switched=true;
            $('partHint').hidden=false;
            $('partHint').textContent=id?'链接中的记录已过期或属于其他零件，已切换到本件最新记录。':'无匹配记录，请返回工程查看此件。';
          }
          if (!id) throw Error(o.reason || '还没有可预览的模型，请返回工程并点击“查看”。');
          this.hooks.detail(id);
        }
      }
    } catch (err) {
      if (index!==this.fetchNumber) return;
      this.connected=false;
      if (this.board) {
        $('projectStage').textContent='暂时无法读取工程';
        $('projectMessage').hidden=false;
        $('projectMessage').className='failure';
        $('projectMessage').textContent=err.message;
      } else this.hooks.alert(err);
      this.syncControls();
      if (err.status===404) return;
    }
    if (index===this.fetchNumber) {
      this.timer=setTimeout(()=>this.refresh(),isBusy(this.state?.status)?950:4000);
    }
  }

  async send(action,body) {
    if (this.pending || !this.connected) throw Error('请等待当前操作完成。');
    this.pending=true;
    clearTimeout(this.timer);++this.fetchNumber;
    this.syncControls();
    try {
      return await this.hooks.request(this.api+'/'+action,post(body));
    } finally {
      this.pending=false;
      // Keep actions disabled until the server state has caught up.
      this.connected=false;
      this.timer=setTimeout(()=>this.refresh(),80);
    }
  }

  async scanControl() {
    try {
      const stop=['scanning','working'].includes(this.state.status);
      await this.send(stop?'stop':'scan',{});
      this.stopping=stop;
    } catch (err) {this.hooks.alert(err);}
  }

  async openObject(o) {
    try {
      let job=latestJob(o);
      if (!job) {
        if (!this.ready) return;
        const data=await this.send('prepare',{object:o.id});
        job=data.job;
      }
      if (!job) throw Error('零件模型准备失败，请重试。');
      this.persist();
      location.assign(go({project:this.id,part:o.id,job}));
    } catch (err) {this.hooks.alert(err);}
  }

  async runSingle(params) {
    if (!this.ready || !this.current?.editable) throw Error('工程正在处理其他零件，请稍后重试。');
    if (!linked(this.current,this.hooks.loaded())) throw Error('记录已更新，请先切换到本件最新结果。');
    const data=await this.send('run',{objects:[this.current.id],params});
    const id=data.jobs[this.part];
    if (!id) throw Error('没有收到修复任务编号。');
    this.markWrite(this.current,false);
    history.replaceState(null,'',go({project:this.id,part:this.part,job:id}));
    return {id};
  }

  async runBatch(params) {
    const rows=this.picked;
    if (!this.ready || !rows.length) return;
    if (params.verify && rows.some(o=>o.verify===false)) return this.hooks.alert(Error('请选择能复切的零件。其余零件请另选一批，关闭复切后单独修复。'));
    try {
      await this.send('run',{objects:rows.map(o=>o.id),params});
      for (const o of rows) {
        this.writes.delete(rowKey(o));
        this.acceptedOld.delete(rowKey(o));
      }
      this.persist();
    } catch (err) {this.hooks.alert(err);}
  }

  describe() {
    const data=this.state;
    $('projectTitle').textContent=this.board?'原工程工艺':'第 '+(this.current?.plate||'—')+' 盘 · 单件预览';
    const p=data.profile;
    if (p) {
      const height=this.current?.layer_height??p.layer_height;
      const printer=p.printer?.replace(/\s+\d+(?:\.\d+)?\s+nozzle$/i,'');
      $('machine').textContent=[printer,p.nozzle!=null?p.nozzle+' mm 喷嘴':'',height!=null?height+' mm 层高':'',
        modeName(this.current?.mode||p.mode),(this.current?.support??p.support)?'已启用支撑':'无支撑'].filter(Boolean).join(' · ');
      const updated=this.current?.result_mode;
      const changed=this.current?.can_export && updated && this.current.mode!==updated;
      const extra=this.example?'第 2 盘的双薄片用于复现缺线。':'';
      $('profileNote').textContent=[extra,changed?'此件修复结果改用 '+modeName(updated)+'，勾选后将随零件写回。':'',p.note].filter(Boolean).join(' ');
      $('profileNote').hidden=!$('profileNote').textContent;
    } else $('machine').textContent='正在读取打印参数…';
    const warnings=this.board ? data.warnings||[] : [this.current?.error,...(this.current?.warnings||[])].filter(Boolean);
    const list=$('projectWarnings');
    const expanded=list.querySelector('details')?.open;
    list.replaceChildren();
    if (warnings.length) {
      const details=el('details');
      details.open=Boolean(expanded);
      details.append(el('summary','查看 '+warnings.length+' 条提示'));
      for (const msg of warnings) details.append(el('p',msg));
      list.append(details);
    }
  }

  render() {
    const d=this.state;
    $('projectName').textContent=d.name;
    $('projectName').title=d.name;
    $('plateTotal').textContent=(d.plates?.length||0)+' 盘 · '+this.objects.length+' 件 · '+this.objects.filter(o=>o.analysis).length+' 件已筛查';
    const active=this.objects.find(o=>rowKey(o)===String(d.running_object));
    const stage=d.stage||statusLabels[d.status]||'';
    $('projectStage').textContent=(active && !stage.includes(active.name)?active.name+' · ':'')+stage;
    $('projectStage').title=$('projectStage').textContent;
    $('projectPercent').textContent=isBusy(d.status)?Math.round(d.progress||0)+'%':d.status==='ready'?this.objects.filter(o=>o.status==='done').length+' 件完成':'';
    $('projectProgress').hidden=!isBusy(d.status);
    $('projectProgress').value=d.progress||0;
    const message=$('projectMessage');
    message.hidden=true;
    if (d.error || d.status==='error') {
      message.className='failure';
      message.textContent=d.error||'无法读取此工程，请检查文件。';
      message.hidden=false;
    }
    $('nExports').textContent=this.exports.length||'';
    const signature=JSON.stringify([d.objects,d.plates,d.profile,d.warnings,d.status,d.running_object]);
    if (signature!==this.rendered) {
      this.rendered=signature;
      this.describe();
      this.renderList();
    } else this.syncControls();
    const pending=this.prefs.pendingExport;
    if (pending && this.exports.some(e=>e.id===pending)) {
      delete this.prefs.pendingExport;
      this.persist();
      this.history(pending);
    } else if (pending && d.error && d.status==='ready') {
      delete this.prefs.pendingExport;
      this.persist();
    }
  }

  renderList(reset=false) {
    if (!this.state) return;
    const {plates=[]}=this.state;
    const list=$('plateList');
    const prevScroll=list.scrollLeft,prevTop=list.scrollTop;
    const focus=document.activeElement?.dataset.key;
    const plateButtons=[{id:'',name:'全部盘'},...plates].map(plate=>{
      const id=String(plate.id);
      const group=this.objects.filter(o=>!id || String(o.plate)===id);
      const b=button('',()=>{this.plate=id;this.renderList(true);});
      b.dataset.plate=id;
      b.dataset.key='plate-'+id;
      b.setAttribute('aria-pressed',id===this.plate);
      b.append(el('span',id?id.padStart(2,'0'):'全','plate-chip'));
      const name=el('div',null,'plate-name');
      const title=el('span',null,'plate-title');
      const label=plate.name || '第 '+id+' 盘';
      title.append(el('span',label));
      const risk=group.filter(risky).length;
      if (risk || plate.warnings?.length) title.append(el('i'));
      const count=el('span',group.length?group.length+' 件':'空盘','plate-count');
      const chosen=group.filter(o=>this.selected.has(rowKey(o))).length;
      if (chosen) count.append(el('em','已选 '+chosen));
      else if (risk) count.append(el('span','风险 '+risk));
      name.append(title,count);
      b.append(name);
      b.title=(id?'第 '+id+' 盘　':'')+label+'　'+group.length+' 件，'+risk+' 件中高风险';
      return b;
    });
    list.replaceChildren(...plateButtons);
    list.scrollLeft=prevScroll;list.scrollTop=prevTop;
    if (list.scrollWidth>list.clientWidth && this.lastPlate!==this.plate) {
      const active=list.querySelector('[aria-pressed=true]');
      if (active) list.scrollLeft=active.offsetLeft-list.offsetLeft-(list.clientWidth-active.offsetWidth)/2;
    }
    this.lastPlate=this.plate;
    const warnings=plates.filter(p=>!this.plate||this.plate===String(p.id))
      .flatMap(p=>(p.warnings||[]).map(w=>'第 '+p.id+' 盘　'+w));
    const warn=$('plateWarnings');
    warn.hidden=!warnings.length;
    if (warnings.length>1) {
      const details=el('details');
      details.open=Boolean(warn.querySelector('details')?.open);
      details.append(el('summary','有 '+warnings.length+' 条排盘提示，展开查看'));
      for (const text of warnings) details.append(el('div',text));
      warn.replaceChildren(details);
    } else warn.textContent=warnings[0]||'';
    const query=$('partSearch').value.trim().toLowerCase();
    const filter=$('partFilter').value;
    const visible=this.visible=this.objects.filter(o=>{
      if (this.plate && String(o.plate)!==this.plate) return false;
      if (query && !o.name.toLowerCase().includes(query)) return false;
      if (filter==='risk') return risky(o);
      if (filter==='selected') return this.selected.has(rowKey(o));
      if (filter==='processed') return ['done','error'].includes(o.status);
      if (filter==='write') return this.writes.has(rowKey(o));
      if (filter==='done') return writable(o);
      if (filter==='error') return !o.editable || o.status==='error';
      return true;
    });
    if (filter==='priority') {
      const rank=o=>o.status==='error'?0:o.status==='done'?1:inQueue(o)?2:risky(o)?3:4;
      visible.sort((a,b)=>rank(a)-rank(b));
    }
    const viewport=$('partScroll');
    const top=reset?0:this.prefs.scrollTop||0;
    const parts=$('partRows');
    parts.replaceChildren(...visible.map(o=>this.row(o)));
    $('noParts').hidden=!!visible.length;
    $('noParts').textContent=this.state.status==='importing'?'导入完成后会自动开始筛查':
      this.plate && !this.objects.some(o=>String(o.plate)===this.plate)?'这是一个空盘':'当前条件下没有零件';
    if (this.objects.length) viewport.scrollTop=top;
    if (focus) {
      const candidate=[...$('projectBoard').querySelectorAll('[data-key]')].find(node=>node.dataset.key===focus);
      candidate?.focus({preventScroll:true});
    }
    partialCheck($('selectParts'),visible.filter(o=>o.editable),o=>this.selected.has(rowKey(o)));
    partialCheck($('selectWrites'),visible.filter(o=>writable(o)&&o.status!=='error'),o=>this.writes.has(rowKey(o)));
    $('selectRisk').disabled=!visible.some(o=>o.editable && risky(o) && !this.selected.has(rowKey(o)));
    $('clearParts').disabled=!this.selected.size;
    $('partSummary').textContent='显示 '+visible.length+' 件　已选修复 '+this.selected.size+' 件';
    this.persist();
    this.syncControls();
  }

  row(o) {
    const tr=el('tr'),id=rowKey(o);
    tr.dataset.object=id;
    if (this.selected.has(id)) tr.classList.add('chosen');
    const checkbox=write=>{
      const td=el('td');
      const label=el('label');
      const input=el('input');
      input.type='checkbox';
      input.dataset.key=(write?'write-':'pick-')+id;
      input.setAttribute('aria-label',(write?'写回 ':'修复 ')+o.name);
      input.disabled=write?!writable(o):!o.editable;
      input.checked=write?this.writes.get(id)===o.job && writable(o):this.selected.has(id);
      if (write && input.checked) td.className='chosen-write';
      if (input.disabled) td.title=write?'有可用修复结果后可勾选':o.reason||'此件无法修复';
      else if (write && o.status==='error') td.title='本次失败，勾选会使用上一次的成功结果。';
      input.onchange=()=>{
        if (write) this.markWrite(o,input.checked); else this.setSelected(o,input.checked);
        this.renderList();
      };
      label.append(input,el('span',write?'写回':'修复','small-label'));
      td.append(label);
      return td;
    };
    const name=el('td');
    name.append(el('div',o.name,'part-name'));
    name.append(el('span','第 '+o.plate+' 盘'+(o.faces!=null?' · '+num(o.faces)+' 面':''),'part-note'));
    if (o.verify===false && o.editable) name.append(el('span','仅几何修复','part-note caution'));
    const risk=el('td'),a=o.analysis;
    const level=Object.hasOwn(risks,a?.risk)?a.risk:'unknown';
    risk.append(el('span',a?risks[level]:'待筛查','risk-mark '+level));
    if (a?.thin_area!=null) risk.append(el('span',Number(a.thin_area).toFixed(2)+' mm²','part-note'));
    else if (a?.thin_count!=null) risk.append(el('span',num(a.thin_count)+' 个窄点','part-note'));
    if (a) risk.title=[a.method,a.threshold_mm!=null?'线宽 '+a.threshold_mm+' mm':'',
        a.thin_percent!=null?'薄壁占比 '+Number(a.thin_percent).toFixed(2)+'%':'',
        a.severe_count!=null?'低于半线宽 '+num(a.severe_count)+' 处':'',
        a.min_width!=null?'最小估计厚度 '+Number(a.min_width).toFixed(3)+' mm':'',
        a.sampled_layers!=null?'有效抽查 '+a.valid_layers+' / '+a.sampled_layers+' 层':'',
        a.peak_layer_z!=null?'峰值层 Z '+a.peak_layer_z+' mm':''].filter(Boolean).join('\n');
    const state=el('td');
    const active=o.status==='scanning'||inQueue(o);
    const failed=o.status==='error';
    const label=active?objectLabels[o.status]:!o.editable?'只读':o.status==='done' && !writable(o)?'保留原件':
      o.status==='ready' && o.source?'可查看':objectLabels[o.status]||'未处理';
    state.append(el('span',label,failed?'failure':active?'status-active':o.status==='done'?'pass':'muted'));
    if (o.reason && !o.editable) state.append(el('span',o.reason,'part-note'));
    if (o.error) state.append(el('span',o.error,'part-note error'));
    if (o.stats && o.job && !active) {
      const s=o.stats;
      let text=s.baseline_unavailable?'仅修复件已复切，剩余缺失 '+num(s.remaining)+' 点':
        s.missing==null?'未复切':('缺失点 '+num(s.missing)+' → '+num(s.remaining??s.missing-s.recovered+s.lost));
      if (s.selection) text=s.selection.missing==null?'仅选区 · '+text:
        '选区缺失点 '+num(s.selection.missing)+' → '+num(s.selection.remaining);
      if (failed) text='上次结果 · '+text;
      state.append(el('span',text,'part-note'));
      const c=s.continuity_after;
      if(c) state.append(el('span','断线 '+c.split_layers+' 层 · 折返 '+c.return_layers+' 层'+(s.raft_lift_mm?' · 底筏 '+Number(s.raft_lift_mm).toFixed(2)+' mm':''),'part-note'+(c.split_layers||c.regions?' caution':'')));
      if (writable(o) && o.result_mode && o.result_mode!==o.mode) state.append(el('span','写回改用 '+modeName(o.result_mode),'part-note caution'));
      if (o.status==='done' && !writable(o) && o.stats.passes<3) state.append(el('span','可增加轮数重试','part-note caution'));
    }
    const messages=[...new Set([...(a?.warnings||[]),...(o.warnings||[])])];
    if (messages.length) {
      const list=el('details');
      list.append(el('summary',messages.length+' 条提示'));
      for (const message of messages) list.append(el('div',message));
      list.open=this.expanded.has(id);
      list.ontoggle=()=>{if (!list.isConnected) return;if (list.open) this.expanded.add(id);else this.expanded.delete(id);};
      state.append(list);
    }
    const action=el('td');
    const b=button('查看',()=>this.openObject(o));
    b.dataset.key='show-'+id;
    b.dataset.inspect=id;
    b.setAttribute('aria-label','查看 '+o.name);
    b.title=o.job||o.source?'进入单件三维预览':'准备单件三维预览和笔刷';
    action.append(b);
    tr.append(checkbox(false),name,risk,state,checkbox(true),action);
    return tr;
  }

  syncControls() {
    if (!this.state) {
      if (this.board) for (const id of ['run','selectRisk','clearParts','selectParts','selectWrites','writeAll','exportHistory']) $(id).disabled=true;
      return;
    }
    const d=this.state;
    const p=d.profile;
    const locked=this.hooks.locked();
    $('layer_height').disabled=true;
    const layer=this.current?.layer_height??p?.layer_height;
    if (layer!=null) {
      const value=Number(layer).toFixed(3).replace(/(\.\d\d)0$/,'$1')+' mm';
      if (![...$('layer_height').options].some(o=>o.value===value)) $('layer_height').add(new Option(value,value));
      $('layer_height').value=value;
    } else $('layer_height').selectedIndex=-1;
    if (!this.canVerify) $('verify').checked=false;
    $('verify').disabled=!this.canVerify||locked;
    const verify=$('verify').checked;
    $('slicer').disabled=!verify;
    const choice=$('mode').value;
    const printer=verify?'按工程工艺单件复切。'+(choice==='project'?'沿用每件的墙生成器。':'写回时仅将所选零件的墙生成器改为 '+modeName(choice)+'。'):
      (this.canVerify?'仅做一轮几何增厚。':!this.hooks.bbs?'本机未检测到 Bambu Studio，仅可做几何修复。':'原工艺不支持单件复切，仅可做几何修复。');
    $('conditions').textContent=printer+'导出后请重新切片整盘。';
    if (!verify) $('max_passes').value='1';
    const busy=!this.ready || locked;
    if (!this.board) {
      const old=this.hooks.loaded();
      const stale=!locked && old && !linked(this.current,old);
      $('latest').hidden=!stale || !latestJob(this.current);
      if (stale) {
        $('latest').href=go({project:this.id,part:this.part,job:latestJob(this.current)});
        $('partHint').hidden=false;
        $('partHint').textContent='当前记录已过期，请切换到本件最新结果再操作。';
        $('save').disabled=true;
      } else if (!this.switched) {
        const inactive=this.current?.status==='done' && !writable(this.current);
        $('partHint').hidden=!inactive;
        $('partHint').textContent=inactive?(this.current?.stats?.passes<3?'没有可写回的改变，可增加修复轮数后重试。':'已保留原件，请调整参数或笔刷后重试。'):'';
      }
      this.hooks.syncSingleRun(busy || stale || !this.current?.editable || !old,!this.ready);
      $('writeOne').hidden=!this.current || !writable(this.current) || this.hooks.loaded()!==this.current.job;
      $('writePart').disabled=busy||this.hooks.dirty();
      $('writePart').checked=this.writes.get(this.part)===this.current?.job;
      $('writeOne').lastChild.textContent=this.current?.status==='error'?'勾选上次成功结果用于写回':'将此结果写回新 3MF';
      return;
    }
    const selected=this.picked;
    const incompatible=verify?selected.filter(o=>o.verify===false):[];
    const canWrite=this.objects.filter(o=>writable(o)&&o.status!=='error');
    const writeCount=this.edited.length;
    $('writeScope').textContent='已选写回 '+writeCount+' 件';
    $('writeAll').disabled=(!canWrite.length && !writeCount) || this.pending;
    $('writeAll').textContent=writeCount && canWrite.every(o=>this.writes.has(rowKey(o)))?'清空写回选择':'全选可写回';
    $('exportProject').disabled=busy || !writeCount;
    $('exportProject').querySelector('span').textContent=d.status==='exporting'?'正在导出…':'导出新 3MF'+(writeCount?' · '+writeCount+' 件':'');
    $('exportHistory').disabled=!this.exports.length;
    $('run').disabled=busy || !selected.length || !!incompatible.length;
    $('run').querySelector('span').textContent=d.status==='working'?'处理中…':'批量修复'+(selected.length?' · '+selected.length+' 件':'');
    $('repairScope').classList.toggle('failure',!!incompatible.length);
    $('repairScope').textContent=incompatible.length?
      '所选 '+incompatible.length+' 件仅支持几何修复，请分批选择并关闭这些件的复切。':
      selected.length?'已选 '+new Set(selected.map(o=>o.plate)).size+' 盘 · '+selected.length+' 件。'+(d.status==='scanning'?'初筛结束后可开始修复。':'修复后勾选「写回」导出。'):
      '勾选待修复零件，可跨盘选择。';
    const stop=['scanning','working'].includes(d.status);
    const pending=this.objects.filter(o=>o.status==='pending' && !o.analysis);
    $('scanControl').hidden=!(stop || d.status==='ready' && pending.length);
    $('scanControl').disabled=this.pending || this.stopping || !this.connected;
    $('scanControl').textContent=this.stopping?'正在收尾…':stop?'完成当前件后停止':
      pending.every(o=>!o.editable)?'抽查大件':'继续筛查';
    const objects=new Map(this.objects.map(o=>[rowKey(o),o]));
    for (const b of $('partRows').querySelectorAll('button[data-inspect]')) {
      const o=objects.get(b.dataset.inspect);
      b.disabled=!o || this.pending || !this.connected || locked || inQueue(o) || (!o.source&&!o.job&&(!o.editable||busy));
    }
  }

  confirmExport() {
    const parts=this.edited;
    if (!parts.length || !this.ready) return;
    const snapshot={objects:parts.map(o=>o.id),jobs:Object.fromEntries(parts.map(o=>[o.id,o.job]))};
    const body=modal('导出新的 3MF 工程');
    body.append(el('p','仅写回以下 '+parts.length+' 件，其余零件保留原样。原工程不会被覆盖。'));
    const list=el('ul');
    for (const o of parts) list.append(el('li','第 '+o.plate+' 盘　'+o.name+
      (o.result_mode && o.result_mode!==o.mode?' · 墙生成器改为 '+modeName(o.result_mode):'')+
      (o.status==='error'?'（上一次成功结果）':'')));
    const verify=el('input');
    verify.type='checkbox'; verify.id='verifyPlates';
    verify.disabled=!this.canVerify;
    verify.checked=this.canVerify && $('verify').checked;
    const label=el('label');
    label.append(verify,' 导出后整盘复切（仅检查写回的 '+new Set(parts.map(o=>o.plate)).size+' 盘）');
    body.append(list,label,el('p',verify.disabled?'当前工程或本机切片器不支持整盘复切。':'按原排盘逐盘切片，复核写回件的断线与折返。只生成工程副本，不发送打印。'));
    const confirm=button('生成新 3MF',async()=>{
      if (!this.ready) return;
      if (parts.some(o=>!this.edited.some(newer=>rowKey(newer)===rowKey(o) && newer.job===o.job))) {
        dismiss();this.hooks.alert(Error('修复结果已更新，请重新勾选后导出。'));return;
      }
      dismiss();
      try {
        const result=await this.send('export',{...snapshot,verify_plates:verify.checked});
        this.prefs.pendingExport=result.export;
        this.persist();
      } catch (err) {this.hooks.alert(err);}
    },'primary');
    $('dialogActions').append(button('取消',dismiss),confirm);
  }

  history(first=null) {
    const body=modal(first?'新工程已生成':'导出记录');
    body.append(el('p','保留原排盘与组装。复切按写回盘检查，打印前仍请核对支撑与装配。'));
    const entries=[...this.exports].sort((a,b)=>Number(b.id===first)-Number(a.id===first)||String(b.created).localeCompare(String(a.created)));
    for (const e of entries) {
      const row=el('div',null,'export-row');
      const text=el('div',null,'line-text');
      text.append(el('strong',e.name),el('p',[stamp(e.created),(e.objects||[]).length+' 件写回'].filter(Boolean).join(' · ')));
      const report=e.plate_review;
      const labels={passed:'整盘复切通过',review:'已复切 · 需复核',failed:'整盘复切失败',skipped:'未整盘复切'};
      text.append(el('strong',labels[report?.status]||labels.skipped,report?.status==='passed'?'pass':'caution'));
      for(const p of report?.plates||[]) {
        text.append(el('p','第 '+p.plate+' 盘 · '+labels[p.status]+(p.message?'　'+p.message:'')));
        for(const m of p.objects||[]) {
          text.append(el('p',m.name+'　断线 '+m.split_layers+' 层 · 折返 '+m.return_layers+' 层'+
            (m.raft_lift_mm?' · 底筏 '+Number(m.raft_lift_mm).toFixed(2)+' mm':'')+
            (m.first_z!=null?' · 首处 Z '+Number(m.first_z).toFixed(2)+' mm':'')));
        }
      }
      const a=el('a','下载 3MF');
      a.href=this.hooks.url(e.url);
      a.download='';
      const open=button('在 Bambu Studio 中打开',async()=>{
        if (!window.confirm('请先保存正在编辑的工程。副本需要整盘重新切片。\n\n现在用 Bambu Studio 打开？')) return;
        open.disabled=true;
        try {
          await this.hooks.request(this.api+'/exports/'+encodeURIComponent(e.id)+'/open',post({}));
          dismiss();
        } catch (err) {dismiss();this.hooks.alert(err);}
        finally {open.disabled=false;}
      });
      open.hidden=!this.hooks.bbs;
      row.append(text,a,open);
      body.append(row);
    }
  }
}


