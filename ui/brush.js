/**
 * Orthographic picking supplement for faces smaller than a pixel.
 * The raster pick still handles strokes across large or partly covered faces.
 * Test a second sample at the exact projected face centre against the triangles
 * in front of it. Never fill holes by dilating the selection through a fold.
 */
export class BrushSurface {
  constructor(vertices, camera, center, w, h) {
    const n=vertices.length/9;
    const pos=this.pos=new Float32Array(vertices.length);
    this.visible=new Int8Array(n); // 0 unknown, +1 visible, -1 occluded
    this.next=new Int32Array(n);
    // Each triangle is stored only once, in the smallest grid whose cell
    // contains its extent. An occluder can lie at most one cell from a ray.
    this.levels=[];
    for (let step=Math.max(2,Math.ceil(Math.max(w,h)/2048));;step*=2) {
      const cols=Math.ceil(w/step)+2,rows=Math.ceil(h/step)+2;
      this.levels.push({step,cols,rows,heads:new Int32Array(cols*rows)});
      if (step>=Math.max(w,h)) break;
    }
    const m=camera.matrixWorldInverse.elements, p=camera.projectionMatrix.elements;
    const sx=p[0]*w/2, sy=-p[5]*h/2;
    const tx=m[12]*sx+(1+p[12])*w/2,ty=m[13]*sy+(1-p[13])*h/2;
    // Relative view depth in model units retains precision on close sheets.
    const tz=m[2]*center.x+m[6]*center.y+m[10]*center.z;
    for (let k=0,id=0; k<pos.length; k+=9,id++) {
      for (let j=k;j<k+9;j+=3) {
        const a=vertices[j],b=vertices[j+1],c=vertices[j+2];
        pos[j]=(m[0]*a+m[4]*b+m[8]*c)*sx+tx;
        pos[j+1]=(m[1]*a+m[5]*b+m[9]*c)*sy+ty;
        pos[j+2]=m[2]*a+m[6]*b+m[10]*c-tz;
      }
      const l=Math.min(pos[k],pos[k+3],pos[k+6]), r=Math.max(pos[k],pos[k+3],pos[k+6]);
      const t=Math.min(pos[k+1],pos[k+4],pos[k+7]), b=Math.max(pos[k+1],pos[k+4],pos[k+7]);
      if (l>w || r<0 || t>h || b<0) continue;
      // Clip only the bounds used for binning, never the depth plane.
      const x0=Math.max(0,l),x1=Math.min(w,r),y0=Math.max(0,t),y1=Math.min(h,b);
      const extent=Math.max(x1-x0,y1-y0);
      let level=0;
      while (this.levels[level].step<extent) level++;
      const {step,cols,heads}=this.levels[level];
      const cell=(1+Math.floor((y0+y1)*.5/step))*cols+1+Math.floor((x0+x1)*.5/step);
      this.next[id]=heads[cell];
      heads[cell]=id+1;
    }
    this.levels=this.levels.filter(({heads})=>heads.some(Boolean));
  }

  inFront(id,x,y) {
    if (this.visible[id]) return this.visible[id]>0;
    const a=this.pos,i=id*9;
    const depth=(a[i+2]+a[i+5]+a[i+8])/3;
    this.visible[id]=-1;
    if ((a[i+3]-a[i])*(a[i+7]-a[i+1])===(a[i+6]-a[i])*(a[i+4]-a[i+1])) return false;
    for (const {step,cols,heads} of this.levels) {
      const start=Math.floor(y/step)*cols+Math.floor(x/step);
      for (let row=start;row<=start+2*cols;row+=cols) for (let j=row;j<=row+2;j++) {
        for (let f=heads[j]-1;f>=0;f=this.next[f]-1) {
          const k=f*9;
          if (id===f || (a[k+2]<depth && a[k+5]<depth && a[k+8]<depth)) continue;
          const ax=a[k],ay=a[k+1],dx=x-ax,dy=y-ay;
          const bx=a[k+3]-ax,by=a[k+4]-ay,cx=a[k+6]-ax,cy=a[k+7]-ay;
          const det=bx*cy-by*cx;
          if (!det) continue;
          const u=(dx*cy-dy*cx)/det;
          if (u<0 || u>1) continue;
          const v=(dy*bx-dx*by)/det;
          if (v<0 || u+v>1) continue;
          const z=a[k+2]+u*(a[k+5]-a[k+2])+v*(a[k+8]-a[k+2]);
          if (z>depth || (z===depth && f>id)) return false;
        }
      }
    }
    this.visible[id]=1;
    return true;
  }

  // Only centres under the swept disk are eligible, even during a fast drag.
  visit(l,t,r,b,inside,needed,mark) {
    const a=this.pos;
    for (const {step,cols,rows,heads} of this.levels) {
      const x0=Math.max(1,Math.floor(l/step)), x1=Math.min(cols-1,Math.floor(r/step)+2);
      const y0=Math.max(1,Math.floor(t/step)), y1=Math.min(rows-1,Math.floor(b/step)+2);
      for (let y=y0;y<=y1;y++) for (let x=x0;x<=x1;x++) {
        for (let f=heads[y*cols+x]-1; f>=0; f=this.next[f]-1) {
          if (this.visible[f]<0) continue;
          const k=f*9, px=(a[k]+a[k+3]+a[k+6])/3,py=(a[k+1]+a[k+4]+a[k+7])/3;
          if (px>=l && px<r && py>=t && py<b && inside(px,py) && needed(f) && this.inFront(f,px,py)) mark(f);
        }
      }
    }
  }
}
