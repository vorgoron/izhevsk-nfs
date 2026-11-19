// ИЖ-13. Размеры и линии панелей подобраны по четырём фотографиям музейной машины.
// Из корня: node tools/models/izh13.mjs. Игровые оси: X поперёк, Y вверх, Z к передку.
import { fileURLToPath } from 'node:url';
import { hex, simplify, writeGlb } from './lib.mjs';

const groups = { paint: {}, detail: {}, lights: {}, wheel: {} };
const paint = '#ffffff', rubber = '#17191b', glass = '#26333f', steel = '#c8ccd0';
const wheels = { r: 0.295, front: 1.27, rear: -1.18, track: 0.677 };
const mix = (a, b, t) => a + (b - a) * t;
const range = (a, b, n) => Array.from({ length: n + 1 }, (_, i) => mix(a, b, i / n));
function interp(rows, v) {
  for (let i = 1; i < rows.length; i++) {
    const [a, b] = rows.slice(i - 1, i + 1);
    if (v <= b[0]) return mix(a[1], b[1], Math.max(0, (v - a[0]) / (b[0] - a[0])));
  }
  return rows.at(-1)[1];
}
function face(color, pts, normal, role = color === paint ? 'paint' : 'detail') {
  const g = groups[role][color] ??= { pos: [], idx: [], color: hex(color) };
  const first = g.pos.length / 3;
  for (const p of pts) g.pos.push(...p);
  for (let i = 1; i < pts.length - 1; i++) {
    const a = pts[i].map((v, j) => v - pts[0][j]), b = pts[i+1].map((v,j) => v - pts[0][j]);
    const dot = normal.reduce((s,v,j) => s + v * (a[(j+1)%3]*b[(j+2)%3] - a[(j+2)%3]*b[(j+1)%3]), 0);
    if (Math.abs(dot) > 1e-12) g.idx.push(first, first + (dot > 0 ? i : i+1), first + (dot > 0 ? i+1 : i));
  }
}
function grid(us, vs, point, color, normal, role) {
  for (let i=1; i<us.length; i++) for (let j=1; j<vs.length; j++)
    face(color, [[i-1,j-1],[i,j-1],[i,j],[i-1,j]].map(([u,v]) => point(us[u],vs[v])), normal, role);
}
const profile = [[-1.94,.796],[-1.90,.876],[-1.78,.965],[-1.54,1.112],[-1.25,1.284],[-.99,1.405],[-.78,1.45],[-.42,1.472],[.03,1.463],[.25,1.435],[.39,1.383],[.95,.951],[1.01,.926],[1.66,.89],[1.91,.855],[1.95,.824]];
const height = z => interp(profile,z);
const halfWidth = z => interp([[-1.94,.712],[-1.81,.77],[-1.48,.796],[-.65,.802],[.94,.802],[1.58,.787],[1.95,.739]],z);
const sideWidth = (z,y) => halfWidth(z) + interp([[.20,-.075],[.35,-.027],[.54,0],[.79,0],[.94,-.018],[1.5,-.159]],y);
const crown = u => .024*(1-u*u) - .019*Math.pow(Math.abs(u),10);
const deck = (z,u,d=0) => [u*sideWidth(z,height(z)),height(z)+crown(u)+d,z];
const axles = [wheels.front,wheels.rear];
const archR = .365;
function bottom(z) {
  for (const axle of axles) {
    const dz = Math.abs(z-axle);
    if (dz < archR) return .285 + Math.sqrt(archR**2-dz**2);
    if (dz < archR+.018) return mix(.285,.216,(dz-archR)/.018);
  }
  return .216 + Math.max(0, Math.abs(z)-1.63)*.39;
}
const stations = [...new Set([...range(-1.94,1.95,80), ...profile.map(p=>p[0]),
  ...axles.flatMap(z => [...range(0,Math.PI,32).map(a=>z+archR*Math.cos(a)),z-archR-.018,z+archR+.018])])].sort((a,b)=>a-b);
const across = range(-1,1,20);
grid(stations,across,deck,paint,[0,1,0]);
for (const s of [-1,1]) {
  const side = (z,y,d=0) => [s*(sideWidth(z,y)+d),y,z];
  // Each station shares the roof edge; the lower bands follow the wheel opening.
  const column = z => {
    const lo=bottom(z), hi=deck(z,1)[1];
    return [lo,lo+.014,...[.35,.54,.79,.94].map(y=>Math.min(hi,Math.max(lo+.016,y))),hi];
  };
  grid(stations,range(0,6,6),(z,i)=>{
    const y=column(z)[i];
    if (i===6) return deck(z,s);
    return side(z,y,i===1?.004:0);
  },paint,[s,0,0]);
  grid(stations,[0,1],(z,t)=>[mix(.46,sideWidth(z,bottom(z)),t)*s,bottom(z),z],rubber,[0,-1,0]);
  grid(stations,[0,1],(z,t)=>[s*.46,mix(Math.min(bottom(z),.218+Math.max(0,Math.abs(z)-1.63)*.39),bottom(z),t),z],rubber,[s,0,0]);
  // Window openings are sampled against the curved flanks, including the rounded corners.
  function window(rows) {
    for (const [margin,color,d] of [[0,rubber,.004],[.012,glass,.006]]) {
      const lo=rows[0][0]+margin, hi=rows.at(-1)[0]-margin;
      const zs=[lo,...rows.map(p=>p[0]).filter(z=>z>lo && z<hi),hi];
      const edge=(z,k)=>interp(rows.map(p=>[p[0],p[k]]),z);
      grid(zs,[0,.5,1],(z,t)=>side(z,mix(edge(z,1)+margin,edge(z,2)-margin,t),d),color,[s,0,0]);
    }
  }
  window([[-.154,.971,1.37],[-.136,.951,1.397],[.10,.948,1.387],[.237,.949,1.356],[.343,.950,1.314],[.73,.956,1.023],[.803,.966,.988]]);
  window([[-1.075,1.16,1.324],[-1.054,1.095,1.349],[-.98,1.012,1.37],[-.87,.977,1.385],[-.71,.965,1.394],[-.265,.953,1.402],[-.237,.958,1.386],[-.222,.979,1.362]]);
  function stripe(path,width,color,d=.006) {
    for (let i=1;i<path.length;i++) {
      const [a,b]=path.slice(i-1,i+1), dz=b[0]-a[0],dy=b[1]-a[1], k=width/2/Math.hypot(dz,dy);
      grid(range(0,1,Math.ceil(Math.hypot(dy,dz)/.035)),[-1,1],
        (t,n)=>side(mix(a[0],b[0],t)-n*dy*k,mix(a[1],b[1],t)+n*dz*k,d),color,[s,0,0]);
    }
  }
  for(const path of [[[.934,.922],[.94,.76],[.925,.35],[.90,.262],[-.202,.262],[-.198,.8],[-.187,1.423]],
    [[-.202,.262],[-.78,.262],[-.811,.32],[-.84,.48],[-.931,.621],[-1.087,.71],[-1.113,1.363]]]) stripe(path,.007,'#584332');
  for(const z of [-.111,-1.023]) {
    stripe([[z-.052,.866],[z+.052,.866]],.053,rubber);
    stripe([[z-.052,.876],[z+.052,.876]],.037,steel,.014);
  }
  for (const z of [-1.19,-1.44,-1.68]) {
    const a=z-.078,b=z+.078;
    stripe([[a,height(a)-.085],[b,height(b)-.085]],.043,rubber);
    for(const t of [.23,.50,.77]){
      const p=mix(a,b,t);
      stripe([[p-.008,height(p)-.085],[p+.008,height(p)-.085]],.024,'#08090a',.009);
    }
  }
  if(s===1) stripe([[-1.84,.48],[-1.84,.63],[-1.65,.63],[-1.65,.48],[-1.84,.48]],.006,'#795538');
}
grid(stations,[-.46,.46],(z,x)=>[x,.218+Math.max(0,Math.abs(z)-1.63)*.39,z],rubber,[0,-1,0]);
// The front panel stops around the lamp bay. A solid cap here would cover the recessed lenses.
const frontZ = 1.95;
const noseDepth = x => frontZ - .052 * (Math.abs(x) / .74) ** 2;
const fasciaBottom = .476, fasciaTop = .791;
for (const [y0,y1] of [[0,fasciaBottom],[fasciaTop,1]]) {
  grid(across,[0,1],(u,t)=>{
    const y=mix(y0===0?bottom(frontZ):y0,y1===1?deck(frontZ,u)[1]:y1,t);
    const edge=sideWidth(frontZ,y);
    return [u*mix(edge,sideWidth(frontZ,height(frontZ)),y1===1?t:0),y,frontZ];
  },paint,[0,0,1]);
}
const rearZ = -1.94;
grid(across,[0,.45,1],(u,t)=>[mix(u*sideWidth(rearZ,bottom(rearZ)),deck(rearZ,u)[0],t),
  mix(bottom(rearZ),deck(rearZ,u)[1],t),rearZ],paint,[0,0,-1]);
// Glazing on the sloped panels, slightly bowed at the upper and lower seals.
function roofPanel(z0,z1,width,d,color,round=.022) {
  const us=range(-1,1,24);
  const zs=[...new Set([z0,...profile.map(p=>p[0]).filter(z=>z>z0&&z<z1),...range(z0,z1,28),z1])].sort((a,b)=>a-b);
  grid(zs,us,(z,u)=>{
    const end=Math.min(1,(z-z0)/round,(z1-z)/round);
    return deck(z,u*(width-.041*(1-end)**2),d);
  },color,[0,1,0]);
}
for(const [a,b,w] of [[.389,.926,.964],[-1.817,-1.044,.864]]) {
  roofPanel(a,b,w,.004,rubber);
  roofPanel(a+.014,b-.014,w-.017,.007,glass);
}
// The black hood insert has a shallow sloping lip and longitudinal slots on its sides.
function scoopWidth(z) {
  return interp([[1.015,.606],[1.046,.651],[1.70,.651],[1.766,.612]],z);
}
const scoopZ=[1.015,1.046,1.70,1.766];
grid(scoopZ,range(-1,1,20),(z,u)=>deck(z,u*(scoopWidth(z)-.037),.044),'#24262a',[0,1,0]);
for (const s of [-1,1]) {
  const flank=(z,t)=>deck(z,s*(scoopWidth(z)-.037*t),mix(.002,.044,t));
  grid(scoopZ,[0,1],flank,'#343639',[s,1,0]);
  for(const [a,b] of [[1.082,1.216],[1.246,1.406],[1.439,1.610]]) {
    grid([a,b],[.21,.73],(z,t)=>{
      const p=flank(z,t);
      return [p[0]+s*.0008,p[1]+.0008,p[2]];
    },'#0d0e10',[s,1,0]);
  }
}
for(const [z,dir] of [[1.015,-1],[1.766,1]]) {
  grid(range(-1,1,20),[0,1],(u,t)=>deck(z+dir*.022*(1-t),u*(scoopWidth(z)-.037*t),mix(.002,.044,t)),rubber,[0,1,dir]);
}
// Wipers rest on the lower windscreen seal.
for (const offset of [-.43,.44]) {
  grid(range(0,1,12),[-.007,.007],(t,w)=>deck(.885-.044*t+w,offset+mix(-.36,.34,t),.014),rubber,[0,1,0]);
}
function box(x,y,z,w,h,l,color,role) {
  const axes=[w,h,l], center=[x,y,z];
  for(let k=0;k<3;k++) for(const s of [-1,1]){
    const n=[0,0,0]; n[k]=s;
    grid([-1,1],[-1,1],(a,b)=>center.map((v,i)=>v+axes[i]/2*(i===k?s:i===(k+1)%3?a:b)),color,n,role);
  }
}
// Bumpers wrap around both corners; the headlamps share the grille's dark surround.
for (const [z,dir] of [[1.95,1],[-1.94,-1]]) {
  box(0,.416,z,1.51,.106,.10,rubber);
  for(const s of [-1,1]) box(s*.747,.416,z-dir*.087,.052,.106,.208,rubber);
}
// Front fascia in cross section. Depth is measured from the nose towards the cabin.
// Rounded loops connect the opening, its shadowed reveal and the pillow-shaped glass.
function lampLoop(cx,cy,w,h,r,depth) {
  const points=[];
  for (const [sx,sy,start] of [[1,1,0],[-1,1,90],[-1,-1,180],[1,-1,270]]) {
    for (const deg of range(start,start+90,5)) {
      const rad=deg*Math.PI/180;
      const x=cx+sx*(w/2-r)+r*Math.cos(rad);
      points.push([x,cy+sy*(h/2-r)+r*Math.sin(rad),noseDepth(x)-depth]);
    }
  }
  return points;
}
function connectLoops(a,b,color,role) {
  for(let i=0;i<a.length;i++) {
    const j=(i+1)%a.length;
    face(color,[a[i],a[j],b[j],b[i]],[0,0,1],role);
  }
}
function fasciaPatch(x0,x1,y0,y1,depth,color) {
  grid(range(x0,x1,12),[y0,y1],(x,y)=>[x,y,noseDepth(x)-depth],color,[0,0,1]);
}
fasciaPatch(-.735,.735,fasciaBottom,fasciaTop,.087,rubber);
fasciaPatch(-.337,.337,.495,.783,.012,'#101114');
for (const x of range(-.327,.327,44)) {
  const z=noseDepth(x);
  face('#414347',[[x-.003,.505,z-.010],[x+.002,.505,z-.002],[x+.002,.770,z-.002],[x-.003,.770,z-.010]],[0,0,1]);
}
for (const y of [fasciaBottom,fasciaTop]) {
  const inner=y===fasciaTop ? -.009 : .011;
  grid(range(-.735,.735,32),[0,1],(x,t)=>[x,y+inner*t,mix(frontZ,noseDepth(x)-.08,t)],y===fasciaTop?'#423229':rubber,[0,y===fasciaTop?-1:1,0]);
}
for(const s of [-1,1]){
  const cx=s*.493, cy=.636;
  const socket=lampLoop(cx,cy,.310,.301,.014,0);
  const lip=lampLoop(cx,cy,.261,.213,.025,.002);
  const well=lampLoop(cx,cy,.244,.189,.035,.059);
  const seal=lampLoop(cx,cy,.230,.177,.034,.059);
  const lens=lampLoop(cx,cy,.201,.149,.033,.046);
  connectLoops(socket,lip,'#24262a');
  connectLoops(lip,well,'#101215');
  connectLoops(well,seal,'#464c4e');
  connectLoops(seal,lens,'#85918e','lights');
  // Shallow reflector bowl behind the ribbed lens. The silver lower lip catches light.
  const reflector=lampLoop(cx,cy+.001,.175,.115,.027,.047);
  const lightShelf=lampLoop(cx,cy-.001,.130,.077,.020,.050);
  for(let i=0;i<lens.length;i++){
    const j=(i+1)%lens.length;
    const ny=(lens[i][1]-cy)/.075;
    const c=ny<-.5?'#d0d4c3':ny>.5?'#8b9896':'#abb5ac';
    face(c,[lens[i],lens[j],reflector[j],reflector[i]],[0,0,1],'lights');
    face(ny<-.45?'#b0b9ae':'#768583',[reflector[i],reflector[j],lightShelf[j],lightShelf[i]],[0,0,1],'lights');
  }
  face('#929f98',lightShelf,[0,0,1],'lights');
  const bulb=lampLoop(cx,cy-.011,.068,.027,.010,.044);
  face('#c3c6b7',bulb,[0,0,1],'lights');
  for(const dx of range(-.093,.093,31)) {
    const x=cx+dx, h=.104+.027*(1-(dx/.094)**2);
    fasciaPatch(x-.0006,x+.0006,cy-h/2,cy+h/2,.043,'#a0ada6');
  }
  for(const [y,h,c] of [[.717,.106,'#bdc0af'],[.561,.164,'#a8501c']]){
    const x=s*.689;
    const surround=lampLoop(x,y,.095,h+.016,.009,.004);
    const edge=lampLoop(x,y,.080,h,.007,.005);
    const lens=lampLoop(x,y,.071,h-.012,.008,-.003);
    connectLoops(surround,edge,rubber);
    connectLoops(edge,lens,c,'lights');
    face(c,lens,[0,0,1],'lights');
  }
  // Narrow orange return at the fender ends and a dark hood shut line.
  grid([0,1],range(.477,.791,8),(t,y)=>[s*mix(.736,sideWidth(frontZ,y),t),y,mix(noseDepth(.736)-.016,frontZ,t)],paint,[0,0,1]);
  grid(range(1.02,1.936,24),[-.004,.004],(z,w)=>deck(z,s*(.876+w),.0018),'#4f3324',[0,1,0]);
  box(s*.596,.628,-1.952,.222,.257,.046,'#472f32');
  for(const [dx,y,w,h,c] of [[0,.691,.198,.102,'#91232a'],[.056,.571,.079,.101,'#bf651e'],[-.05,.571,.089,.101,'#d5c7a8']])
    box(s*(.596+dx),y,-1.979,w,h,.014,c,'lights');
}
box(0,.416,1.998,.525,.112,.009,'#b3b5ae');
box(0,.62,-1.942,.525,.112,.009,'#b3b5ae');
box(0,.645,1.951,.084,.034,.008,steel);
box(0,.766,-1.957,.048,.034,.026,rubber);
// Stamped wheel with a rolled outer lip, dished steel centre, cooling slots and four lugs.
const angle=range(0,2*Math.PI,48);
function ring(x,r,a) {return [x,r*Math.cos(a),r*Math.sin(a)];}
const rimProfile=[[-.083,.001],[-.083,.219],[-.076,.268],[-.057,.295],[.057,.295],[.077,.275],[.084,.239],[.085,.18],[.09,.171],[.086,.161],[.068,.15],[.054,.135],[.072,.10],[.083,.074],[.085,.042],[.08,.034],[.08,0]];
for(let i=1;i<rimProfile.length;i++){
  const [[x0,r0],[x1,r1]]=rimProfile.slice(i-1,i+1);
  for(let j=1;j<angle.length;j++){
    const a=angle[j-1],b=angle[j],m=(a+b)/2;
    face(i<=7?rubber:i===16?'#363638':'#a9adae',[ring(x0,r0,a),ring(x1,r1,a),ring(x1,r1,b),ring(x0,r0,b)],
      [(r0-r1),(x1-x0)*Math.cos(m),(x1-x0)*Math.sin(m)],'wheel');
  }
}
for(const [count,r,w,h,x,col] of [[8,.139,.024,.009,.066,rubber],[4,.056,.009,.009,.09,'#717779']])
  for(let j=0;j<count;j++) {
    const a=2*Math.PI*j/count;
    face(col,range(0,2*Math.PI,14).slice(0,-1).map(t=>{
      const rad=r+h*Math.cos(t),tan=w*Math.sin(t);
      return [x,rad*Math.cos(a)-tan*Math.sin(a),rad*Math.sin(a)+tan*Math.cos(a)];
    }),[1,0,0],'wheel');
  }
const parts=Object.fromEntries(Object.entries(groups).map(([part,colors])=>[part,Object.values(colors).map(g=>({...simplify([g],1),color:g.color}))]));
writeGlb(fileURLToPath(new URL('../../public/models/izh13.glb',import.meta.url)),parts,{
  copyright:'Izh Car — Izh-13 model built from reference photos', extras:{wheels,length:3.99,width:1.604,hub:true}
});
