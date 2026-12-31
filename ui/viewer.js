import * as THREE from 'three';
import { OrbitControls } from './vendor/OrbitControls.js';
import { BrushSurface } from './brush.js';

const $ = id => document.getElementById(id);
const colors = ['#d9dddf', '#ff861d', '#ee3138', '#00b671', '#8ab3ca', '#1867fe', '#ab39ed','#ad0062'];
const labels = ['', '薄壁候选', '缺失', '已恢复', '局部调整', '保护', '指定修复', '新增缺失'];
const palette = colors.map(c => {
  const rgb = new THREE.Color(c).toArray().map(x => Math.round(x * 255));
  return new Uint8Array([...rgb, ...rgb, ...rgb]);
});
const svgNS = 'http://www.w3.org/2000/svg';
function svg(tag, attrs) {
  const elem = document.createElementNS(svgNS, tag);
  for (const [key, val] of Object.entries(attrs)) elem.setAttribute(key, val);
  return elem;
}

// Non-indexed, face order exactly as stored in the input STL and the flags file.
function meshFromSTL(buffer, count) {
  const data = new DataView(buffer);
  const vertices = new Float32Array(count * 9);
  if (buffer.byteLength === count * 50 + 84 && data.getUint32(80, true) === count) {
    let index = 0;
    for (let i = 0, p = 96; i < count; i++, p += 50) {
      for (let k = 0; k < 36; k += 4) vertices[index++] = data.getFloat32(p + k, true);
    }
  } else {
    const text = new TextDecoder().decode(buffer);
    let index = 0;
    for (const m of text.matchAll(/\bvertex\s+(\S+)\s+(\S+)\s+(\S+)/gi)) {
      for (let k = 1; k <= 3; k++) vertices[index++] = Number(m[k]);
    }
    if (index !== vertices.length || !vertices.every(Number.isFinite)) throw Error('模型和检测结果的面数不一致，请重新导入。');
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(vertices, 3));
  geometry.setAttribute('color', new THREE.BufferAttribute(new Uint8Array(vertices.length), 3, true));
  geometry.computeVertexNormals();
  geometry.computeBoundingBox();
  return geometry;
}

// The empty-state sculpture is procedural, never uploaded or passed to the slicer.
function sculpture() {
  const points = [], indices = [], tint = [];
  const sides = 320, levels = 75;
  for (let j = 0; j <= levels; j++) {
    const t = j / levels;
    for (let i = 0; i < sides; i++) {
      const a = 2 * Math.PI * i / sides;
      const ridge = Math.sin(14 * (a - 1.0 * t));
      const r = 9 + 6 * Math.sin(t * 5.6) + 6 * t + 1.7 * ridge;
      const z = t * (29 + 4 * Math.cos(3 * a));
      points.push(r * Math.cos(a), r * Math.sin(a), z);
      const c = new THREE.Color(j > levels - 5 ? '#f39850' : '#6fccc1');
      tint.push(c.r, c.g, c.b);
      if (j === levels) continue;
      const k = j * sides + i, next = j * sides + (i + 1) % sides;
      indices.push(k, next, k + sides, next, next + sides, k + sides);
    }
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(points,3));
  g.setAttribute('color', new THREE.Float32BufferAttribute(tint,3));
  g.setIndex(indices);
  g.computeVertexNormals();
  return g;
}

function makeMesh(geometry) {
  const material = new THREE.MeshStandardMaterial({ vertexColors:true, roughness:.78, metalness:0, side:THREE.DoubleSide });
  return new THREE.Mesh(geometry, material);
}

function dispose(obj) {
  obj?.removeFromParent();
  obj?.geometry?.dispose();
  obj?.material?.dispose();
}

export class Viewer {
  constructor(onPaint) {
    this.onPaint = onPaint;
    this.host = $('canvas');
    this.renderer = new THREE.WebGLRenderer({alpha:true, antialias:true, powerPreference:'high-performance'});
    this.renderer.setPixelRatio(Math.min(devicePixelRatio,1.6));
    this.host.append(this.renderer.domElement);
    this.scene = new THREE.Scene();
    this.camera = new THREE.OrthographicCamera(-50,50,50,-50,.01,10000);
    this.camera.up.set(0,0,1);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.minZoom = .17;
    this.controls.maxZoom = 160;
    this.controls.zoomToCursor = true;
    this.controls.addEventListener('change', () => {
      this.pickCache = null;
      this.render();
    });
    this.scene.add(new THREE.HemisphereLight(0xf3fbff,0xd0dcf1,1.5));
    this.scene.add(this.camera);
    for (const [x,y,z,strength,color] of [[-5,7,6,2.05,0xfff9ea],[5,0,3,.5,0xcfeaff],[1,5,-6,1.3,0xf2fafb]]) {
      const l = new THREE.DirectionalLight(color,strength);
      l.position.set(x,y,z);
      this.camera.add(l,l.target);
    }
    this.intro = makeMesh(sculpture());
    this.scene.add(this.intro);
    this.gridOn = true;
    this.showSpots = true;
    this.mode = 'orbit';
    this.view = 'original';
    this.history = [];
    this.marks = new Map();
    this.size = 50;
    this.center = new THREE.Vector3(0,0,-2);
    this.buildGrid(0);
    this.buildGizmo();
    new ResizeObserver(() => this.resize()).observe(this.host);
    this.bindBrush();
    this.resize();
    this.fit();
  }

  buildGrid(z) {
    dispose(this.grid);
    const unit = 10 ** Math.floor(Math.log10(this.size / 4));
    this.grid = new THREE.GridHelper(unit * 160, 160, 0x91a6b6, 0xb2c3ce);
    this.grid.rotation.x = Math.PI / 2;
    this.grid.position.set(this.center.x,this.center.y,z - this.size * .0008);
    this.grid.material.transparent = true;
    this.grid.material.opacity = .42;
    this.grid.material.depthWrite = false;
    this.grid.visible = this.gridOn;
    this.scene.add(this.grid);
  }

  toggleGrid() {
    this.gridOn = !this.gridOn;
    this.grid.visible = this.gridOn;
    $('grid').setAttribute('aria-pressed', this.gridOn);
    this.render();
  }

  resize() {
    const w = Math.max(1,this.host.clientWidth), h = Math.max(1,this.host.clientHeight);
    this.renderer.setSize(w, h, false);
    const scale = this.size * (this.intro ? 2.10 : 1.58) / Math.min(w,h);
    Object.assign(this.camera, {left:-w*scale*.5,right:w*scale*.5,top:h*scale*.5,bottom:-h*scale*.5});
    this.camera.updateProjectionMatrix();
    this.pickCache = null;
    this.render();
  }

  fit(direction) {
    const topDown = this.view === 'paths';
    const dir = direction || (topDown ? new THREE.Vector3(0,-.00001,1) :
      this.intro ? new THREE.Vector3(.54,-1,.55) : new THREE.Vector3(-.70,.65,.36));
    this.camera.zoom = topDown ? 1.13 : 1;
    this.camera.near = Math.max(.001,this.size * .002);
    this.camera.far = this.size * 40;
    this.camera.position.copy(this.center).addScaledVector(dir.clone().normalize(),this.size * 5);
    this.controls.target.copy(this.center);
    this.camera.updateProjectionMatrix();
    this.controls.update();
    if (this.model) this.fitSilhouette();
    this.render();
  }

  // Fit the projected outline, not the 3D diagonal. Keep the layer panel clear.
  fitSilhouette() {
    this.camera.updateMatrixWorld();
    const m=this.camera.matrixWorldInverse.elements;
    const pos=this.model.geometry.attributes.position.array;
    let left=Infinity, bottom=Infinity, right=-Infinity, top=-Infinity;
    for (let k=0;k<pos.length;k+=3) {
      const x=pos[k],y=pos[k+1],z=pos[k+2];
      const u=m[0]*x+m[4]*y+m[8]*z+m[12], v=m[1]*x+m[5]*y+m[9]*z+m[13];
      left=Math.min(left,u); right=Math.max(right,u); bottom=Math.min(bottom,v); top=Math.max(top,v);
    }
    const path=this.view==='paths', cam=this.camera;
    const width=(cam.right-cam.left), height=cam.top-cam.bottom;
    this.camera.zoom=Math.min(.76*width/Math.max(.01,right-left),(path ? .62 : .72)*height/Math.max(.01,top-bottom),30);
    const shift=new THREE.Vector3((left+right)/2,(bottom+top)/2+(path ? -.055 : .018)*height/cam.zoom,0);
    shift.applyQuaternion(cam.quaternion);
    cam.position.add(shift);
    this.controls.target.add(shift);
    cam.updateProjectionMatrix();
    this.controls.update();
    this.pickCache = null;
  }

  buildGizmo() {
    const root = svg('svg',{viewBox:'-50 -50 100 100'});
    this.axes = [];
    for (const [x,y,z,name,fill] of [[1,0,0,'X','#c44942'],[0,1,0,'Y','#248759'],[0,0,1,'Z','#387bcd']]) {
      for (const sign of [-1,1]) {
        const g = svg('g',{role:'button',tabindex:0,'aria-label':'沿 ' + (sign===1?'+':'−') + name + ' 轴查看'});
        const line = svg('line',{x1:0,y1:0,x2:0,y2:0,stroke:fill,'stroke-width':1.8});
        const node = svg('circle',{r:sign === 1 ? 10:5.5,fill:sign===1 ? fill : '#fff',stroke:fill});
        const text = svg('text',{fill:'#fff','font-size':11,'font-weight':600,'text-anchor':'middle'});
        text.textContent = sign === 1 ? name : '';
        const dir = new THREE.Vector3(x*sign,y*sign,z*sign);
        const go = () => this.fit(z ? new THREE.Vector3(0,-.00001,z*sign) : dir);
        g.addEventListener('click',go);
        g.addEventListener('keydown',ev=>{ if (ev.key==='Enter') go(); });
        g.append(line,node,text);
        root.append(g);
        this.axes.push({dir,g,line,node,text});
      }
    }
    $('gizmo').append(root);
  }

  orient() {
    if ($('gizmo').hidden) return;
    const inv = this.camera.quaternion.clone().invert();
    for (const ax of this.axes) ax.p = ax.dir.clone().applyQuaternion(inv);
    this.axes.sort((a,b)=>a.p.z-b.p.z);
    for (const {g,node,line,text,p} of this.axes) {
      const x = p.x * 35, y = -p.y * 35;
      line.setAttribute('x2', x); line.setAttribute('y2',y);
      node.setAttribute('cx', x); node.setAttribute('cy',y);
      text.setAttribute('x',x); text.setAttribute('y',y+4);
      g.parentElement.append(g);
    }
  }

  render() {
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = null;
      this.renderer.render(this.scene,this.camera);
      this.orient();
      const px = this.host.clientWidth * this.camera.zoom / (this.camera.right-this.camera.left);
      const step = 10**Math.floor(Math.log10(85/px));
      const mm = [5,2,1].find(a=>step*a*px<=86) * step;
      $('scale').style.width = mm*px + 'px';
      $('scale').firstElementChild.textContent = Number(mm.toPrecision(3)) + ' mm';
    });
  }

  load(original, flags, repaired, fresh = true, repairedFlags = null) {
    this.peekOriginal(false);
    this.finishStroke();
    dispose(this.intro); this.intro = null;
    this.flags = flags;
    if (fresh) {
      const model = makeMesh(meshFromSTL(original,flags.length));
      dispose(this.model);
      this.model = model;
      this.scene.add(model);
      const box = model.geometry.boundingBox;
      this.center = box.getCenter(new THREE.Vector3());
      this.size = Math.max(...box.getSize(new THREE.Vector3()).toArray(),.1);
      this.buildGrid(box.min.z);
      this.marks.clear();
      this.history = [];
      this.savedCamera = null;
      this.resize();
    }
    this.pickCache = null;
    dispose(this.fixed);
    const count = repaired ? new DataView(repaired).getUint32(80,true) : 0;
    if (count*50+84!==repaired?.byteLength && repaired) throw Error('修复件不是完整的二进制 STL。');
    this.fixedFlags = repairedFlags?.length===count ? repairedFlags : count===flags.length ? flags:new Uint8Array(count);
    this.fixed = repaired ? makeMesh(meshFromSTL(repaired,count)) : null;
    if (this.fixed) this.scene.add(this.fixed);
    this.show(repaired ? 'fixed' : 'scan');
    if (fresh) this.fit();
    this.updateCounts();
  }

  show(view) {
    this.peekOriginal(false);
    const paths = view === 'paths';
    dispose(this.spots);
    this.spots=null;
    $('spots').hidden=true;
    if (paths && this.view !== 'paths') {
      this.savedCamera = {position:this.camera.position.clone(), target:this.controls.target.clone(), zoom:this.camera.zoom};
    }
    if (paths || view !== 'scan') this.setMode('orbit');
    this.view = view;
    this.controls.enableRotate = !paths;
    this.controls.mouseButtons.LEFT = paths ? THREE.MOUSE.PAN : THREE.MOUSE.ROTATE;
    this.model.visible = view === 'original' || view === 'scan';
    if (this.fixed) this.fixed.visible = view === 'fixed' || view === 'plain';
    this.clearLayer();
    if (paths) {
      this.fit();
    } else {
      if (this.savedCamera) {
        this.camera.position.copy(this.savedCamera.position);
        this.controls.target.copy(this.savedCamera.target);
        this.camera.zoom = this.savedCamera.zoom;
        this.camera.updateProjectionMatrix();
        this.controls.update();
        this.savedCamera = null;
      }
      this.paintColors();
    }
    $('tools').hidden = paths;
    $('gizmo').hidden = paths;
    $('fitPanel').hidden = false;
    $('scale').hidden = paths;
    $('legend').hidden = paths || view === 'original' || !$('legend').childElementCount;
    this.render();
  }

  // Do not repaint the face buffers or fit the camera while comparing. The
  // original may retain scan / brush colours, so use a plain matching material.
  peekOriginal(enabled) {
    if (Boolean(this.peekState)===enabled) return;
    if (enabled) {
      if (!this.fixed || !['fixed','plain'].includes(this.view)) return;
      this.peekState={material:this.model.material, legend:$('legend').hidden, spots:this.spots?.visible};
      if (!this.gray) {
        this.gray=this.model.material.clone();
        this.gray.vertexColors=false;
        const [r,g,b]=palette[0];
        this.gray.color.setRGB(r/255,g/255,b/255);
      }
      this.model.material=this.gray;
      $('legend').hidden=true;
      if (this.spots) this.spots.visible=false;
    } else {
      this.model.material=this.peekState.material;
      $('legend').hidden=this.peekState.legend;
      if (this.spots) this.spots.visible=this.peekState.spots;
      this.peekState=null;
    }
    this.model.visible=enabled;
    this.fixed.visible=!enabled;
    this.render();
  }

  colorFor(i) {
    if (this.view === 'original' || this.view==='plain') return 0;
    if (this.view === 'fixed') return this.fixedFlags[i];
    const f = this.flags[i];
    // Recovered faces were missing in the original slice. Moved-only faces
    // are labelled on the repaired mesh, not on the baseline.
    return this.marks.get(i) ?? (f===3?2:f===4?0:f===7?1:f);
  }

  paintColors() {
    const g = this.view === 'fixed' || this.view === 'plain' ? this.fixed.geometry : this.model.geometry;
    const attr = g.attributes.color;
    const seen = new Set();
    for (let i=0; i<attr.count/3; i++) {
      const f = this.colorFor(i);
      attr.array.set(palette[f] || palette[0],i*9);
      if (f) seen.add(f);
    }
    attr.needsUpdate = true;
    this.legend(seen);
    this.drawSpots(g,seen);
    this.render();
  }

  toggleSpots() {
    this.showSpots=!this.showSpots;
    $('spots').setAttribute('aria-pressed',this.showSpots);
    if (this.spots) this.spots.visible=this.showSpots && this.mode==='orbit';
    this.render();
  }

  // Dots annotate the triangle being sampled, not the area of a missing wall.
  // Depth testing keeps the back face hidden while orbiting around a thin edge.
  drawSpots(g,seen) {
    dispose(this.spots);
    this.spots=null;
    const relevant = seen.has(2) || seen.has(3) || seen.has(7);
    $('spots').hidden=!relevant || this.mode!=='orbit';
    if (!relevant) return;
    const positions=[], col=[], pos=g.attributes.position.array;
    for (let k=0;k<pos.length;k+=9) {
      const tag=this.colorFor(k/9);
      if (tag!==2 && tag!==3 && tag!==7) continue;
      for (let axis=0;axis<3;axis++) positions.push((pos[k+axis]+pos[k+axis+3]+pos[k+axis+6])/3);
      col.push(palette[tag][0],palette[tag][1],palette[tag][2]);
    }
    const geometry=new THREE.BufferGeometry();
    geometry.setAttribute('position',new THREE.Float32BufferAttribute(positions,3));
    geometry.setAttribute('color',new THREE.Uint8BufferAttribute(col,3,true));
    const material=new THREE.ShaderMaterial({
      vertexColors:true,depthWrite:false,transparent:true,
      uniforms:{size:{value:4.5*this.renderer.getPixelRatio()}},
      vertexShader:`
        varying vec3 tint;
        uniform float size;
        void main(){
          tint=color;
          gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);
          gl_Position.z-=0.00001*gl_Position.w;
          gl_PointSize=size;
        }`,
      fragmentShader:`
        varying vec3 tint;
        void main(){
          float d=length(gl_PointCoord-vec2(.5));
          gl_FragColor=vec4(tint,1.-smoothstep(.34,.50,d));
          #include <colorspace_fragment>
        }`
    });
    this.spots=new THREE.Points(geometry,material);
    this.spots.visible=this.showSpots && this.mode==='orbit';
    this.spots.renderOrder=1;
    this.scene.add(this.spots);
  }

  legend(seen) {
    const legend = $('legend');
    legend.replaceChildren();
    for (const f of [...seen].sort()) {
      if (!labels[f]) continue;
      const entry = document.createElement('span');
      const mark = document.createElement('i');
      mark.style.backgroundColor = colors[f];
      entry.append(mark, labels[f]);
      legend.append(entry);
    }
    legend.hidden = !legend.childElementCount;
  }

  clearLayer() {
    this.ends?.dispose();
    dispose(this.ends);
    this.ends=null;
    dispose(this.centerlines);
    this.centerlines=null;
    dispose(this.filament);
    this.filament = null;
    this.render();
  }

  focusIssue([x,y]) {
    const target=new THREE.Vector3(x,y,this.center.z);
    this.camera.position.copy(target).add(new THREE.Vector3(0,-this.size*.00001,this.size*5));
    this.camera.up.set(0,0,1);
    this.controls.target.copy(target);
    this.camera.zoom=Math.min(this.controls.maxZoom,(this.camera.right-this.camera.left)/6,
        (this.camera.top-this.camera.bottom)/6);
    this.camera.updateProjectionMatrix();
    this.controls.update();
    this.render();
  }

  drawLayer(data,after,lines=false) {
    this.clearLayer();
    if (!data.length) return;
    const pos = new Float32Array(data.length/5 * 18);
    const axis=lines?new Float32Array(data.length/5*6):null;
    let j=0;
    for (let i=0; i<data.length; i+=5) {
      const x=data[i], y=data[i+1], u=data[i+2], v=data[i+3], w=data[i+4];
      const k = w / (2 * Math.max(1e-9,Math.hypot(u-x,v-y)));
      const a=(y-v)*k,b=(u-x)*k,z=this.center.z;
      // Circular end caps below match the capsule distances used by the audit.
      pos.set([x+a,y+b,z,x-a,y-b,z,u+a,v+b,z,u+a,v+b,z,x-a,y-b,z,u-a,v-b,z],j);
      if(axis) axis.set([x,y,z,u,v,z],j/3);
      j+=18;
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position',new THREE.BufferAttribute(pos,3));
    const m = new THREE.MeshBasicMaterial({color:after ? 0x00776c : 0xc65b21,side:THREE.DoubleSide});
    this.filament = new THREE.Mesh(g,m);
    this.scene.add(this.filament);
    const caps=new THREE.InstancedMesh(new THREE.CircleGeometry(1,24),
        new THREE.MeshBasicMaterial({color:m.color,side:THREE.DoubleSide}),data.length/5*2);
    const mat=new THREE.Matrix4();
    for(let i=0,k=0;i<data.length;i+=5){
      const r=data[i+4]/2;
      for(const j of [i,i+2]) caps.setMatrixAt(k++,mat.makeScale(r,r,1).setPosition(data[j],data[j+1],this.center.z));
    }
    this.ends=caps;
    this.scene.add(caps);
    if(axis) {
      const center=new THREE.BufferGeometry();
      center.setAttribute('position',new THREE.BufferAttribute(axis,3));
      this.centerlines=new THREE.LineSegments(center,new THREE.LineBasicMaterial({color:0xfff1b6,depthTest:false}));
      this.centerlines.renderOrder=5;
      this.scene.add(this.centerlines);
    }
    this.render();
  }

  // One non-antialiased face-ID pass per camera pose. The brush edits visible
  // pixels only, avoiding both through-paint and a raycast per triangle per tick.
  pickMap() {
    if (this.pickCache) return this.pickCache;
    const w=this.host.clientWidth,h=this.host.clientHeight;
    const target = new THREE.WebGLRenderTarget(w,h);
    const g = new THREE.BufferGeometry();
    g.setAttribute('position',this.model.geometry.attributes.position);
    const ids = new Uint8Array(9*this.flags.length);
    for (let i=1,j=0; i<=this.flags.length; i++) {
      for (let k=0;k<3;k++) { ids[j++]=i&255; ids[j++]=(i>>8)&255; ids[j++]=(i>>16)&255; }
    }
    g.setAttribute('color',new THREE.BufferAttribute(ids,3,true));
    const pick = new THREE.Mesh(g,new THREE.MeshBasicMaterial({vertexColors:true,side:THREE.DoubleSide,toneMapped:false}));
    const pixels = new Uint8Array(w*h*4);
    try {
      this.camera.updateMatrixWorld();
      this.renderer.setRenderTarget(target);
      this.renderer.render(pick,this.camera);
      this.renderer.readRenderTargetPixels(target,0,0,w,h,pixels);
    } finally {
      this.renderer.setRenderTarget(null);
      target.dispose();
      // The position buffer belongs to the source model.
      g.deleteAttribute('position');
      dispose(pick);
    }
    const surface=new BrushSurface(this.model.geometry.attributes.position.array,this.camera,this.center,w,h);
    this.pickCache = {pixels,w,h,surface};
    return this.pickCache;
  }

  setMode(mode) {
    this.finishStroke();
    this.mode=mode;
    this.controls.mouseButtons.LEFT = mode==='orbit' ? THREE.MOUSE.ROTATE : null;
    for (const b of $('modes').children) b.setAttribute('aria-pressed',b.dataset.mode===mode);
    $('brushSettings').hidden = mode==='orbit';
    $('brush').hidden = true;
    $('brush').className = mode;
    if (this.spots) {
      this.spots.visible=this.showSpots && mode==='orbit';
      $('spots').hidden=mode!=='orbit';
      this.render();
    }
    this.host.style.cursor = mode==='orbit' ? '' : 'crosshair';
  }

  bindBrush() {
    const c = this.renderer.domElement;
    const move = e => {
      if (this.mode==='orbit') return;
      const box = c.getBoundingClientRect();
      const x = (e.clientX - box.left)*this.host.clientWidth/box.width;
      const y = (e.clientY - box.top)*this.host.clientHeight/box.height;
      const r = +$('radius').value;
      const brush = $('brush');
      brush.hidden=false;
      Object.assign(brush.style,{left:x+'px',top:y+'px',width:2*r+'px',height:2*r+'px'});
      if (!this.stroke || e.pointerId !== this.stroke.id) return;
      const start = this.stroke.last || {x,y};
      this.applyBrush(start.x,start.y,x,y,r);
      this.stroke.last={x,y};
      this.updateCounts();
    };
    c.addEventListener('pointerdown', e => {
      if (this.mode==='orbit' || e.button!==0 || this.stroke) return;
      e.stopImmediatePropagation();
      c.setPointerCapture(e.pointerId);
      this.stroke={id:e.pointerId,changes:new Map()};
      move(e);
    },true);
    c.addEventListener('pointermove',move);
    c.addEventListener('pointerleave',()=>{ $('brush').hidden=true; });
    for (const event of ['pointerup','pointercancel','lostpointercapture']) {
      c.addEventListener(event,e=>{
        if(e.pointerId!==this.stroke?.id) return;
        if (event==='pointerup') move(e);
        this.finishStroke();
      });
    }
  }

  applyBrush(x,y,endX,endY,r) {
    const {pixels,w,h,surface}=this.pickMap();
    const val = this.mode==='protect'?5:this.mode==='force'?6:0;
    const attr = this.model.geometry.attributes.color;
    const changes = this.stroke.changes;
    const before=changes.size;
    const needed=face=>{
      const old=this.marks.get(face)||0;
      return old!==val && !(val===6 && old===5);
    };
    const mark=face=>{
      changes.set(face,this.marks.get(face)||0);
      if (val) this.marks.set(face,val); else this.marks.delete(face);
      attr.array.set(palette[this.colorFor(face)] || palette[0],9*face);
    };
    const dx=endX-x,dy=endY-y,len2=dx*dx+dy*dy;
    const inside=(u,v)=>{
      const s=len2 ? Math.min(1,Math.max(0,((u-x)*dx+(v-y)*dy)/len2)) : 0;
      return (u-x-s*dx)**2+(v-y-s*dy)**2<=r*r;
    };
    const left=Math.max(0,Math.floor(Math.min(x,endX)-r)),right=Math.min(w,Math.ceil(Math.max(x,endX)+r));
    const top=Math.max(0,Math.floor(Math.min(y,endY)-r)),bottom=Math.min(h,Math.ceil(Math.max(y,endY)+r));
    for (let j=top;j<bottom;j++) {
      for (let i=left;i<right;i++) {
        if (!inside(i+.5,j+.5)) continue;
        const p=4*((h-1-j)*w+i);
        const face=(pixels[p]|(pixels[p+1]<<8)|(pixels[p+2]<<16))-1;
        if (face>=0 && face<this.flags.length && needed(face)) mark(face);
      }
    }
    surface.visit(left,top,right,bottom,inside,needed,mark);
    if (changes.size===before) return;
    attr.needsUpdate=true;
    this.render();
  }

  finishStroke() {
    if (this.stroke?.changes.size) {
      this.history.push(this.stroke.changes);
      this.trimHistory();
      this.paintColors();
      this.onPaint();
    }
    this.stroke=null;
    this.updateCounts();
  }

  trimHistory() {
    let count = 0;
    for (let i=this.history.length-1;i>=0;i--) {
      count+=this.history[i].size;
      if (count>350000 || this.history.length-i>=30) {
        this.history.splice(0,i);
        break;
      }
    }
  }

  undo() {
    this.finishStroke();
    const changes=this.history.pop();
    if (!changes) return;
    for (const [id,old] of changes) {
      if (old) this.marks.set(id,old); else this.marks.delete(id);
    }
    this.changed();
  }

  clear() {
    this.finishStroke();
    if (!this.marks.size) return;
    this.history.push(this.marks);
    this.trimHistory();
    this.marks=new Map();
    this.changed();
  }

  addOpposite(ids) {
    const changes=new Map();
    for (const id of ids) {
      if (id>=this.flags.length) throw Error('补选结果与当前模型不匹配。');
      if (!this.marks.has(id)) changes.set(id,0);
    }
    if (!changes.size) return false;
    for (const id of changes.keys()) this.marks.set(id,6);
    this.history.push(changes);
    this.trimHistory();
    this.changed();
    return true;
  }

  changed() {
    this.paintColors();
    this.updateCounts();
    this.onPaint();
  }

  updateCounts() {
    let protect=0;
    for (const v of this.marks.values()) if (v===5) protect++;
    $('countProtect').textContent=protect.toLocaleString();
    $('countForce').textContent=(this.marks.size-protect).toLocaleString();
    this.forceCount=this.marks.size-protect;
    $('addOpposite').disabled=!this.forceCount;
    $('undo').disabled=!this.history.length;
    $('clear').disabled=!this.marks.size;
  }

  selection() {
    this.finishStroke();
    const protect=[],force=[];
    for (const [i,v] of this.marks) (v===5 ? protect:force).push(i);
    return {protect, force};
  }
}

