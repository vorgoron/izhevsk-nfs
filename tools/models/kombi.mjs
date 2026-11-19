// ИЖ-2125: низ кузова, передок и колёса от Москвича. Задняя часть салона и пятая дверь — Blender.
// Из корня проекта:
//   node tools/models/kombi.mjs --base
//   Blender -b --factory-startup --python tools/models/blender/kombi.py
//   node tools/models/kombi.mjs
import { writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { bbox, clip, hex, pick, readGltf, simplify, writeGlb } from './lib.mjs';
import { MOSKVICH_CREDIT, MOSKVICH_SRC, loadMoskvich, moskvichParts, root, wheelSpec } from './moskvich.mjs';

// Шов: плоскость поперёк машины сразу за средней стойкой. Дальше −0,45 у седана верх окна и крыша уже опускаются
// к задней стойке — сечение оттуда, протянутое назад ровным, даёт излом в шве.
const Z_CUT = -0.36;
// Низ оболочки (подоконная линия): у дверей — по низу стёкол, к корме опускается на крышку багажника.
const BASE = [[Z_CUT, 0.955], [-1.3, 0.955], [-1.9, 0.915], [-2.0, 0.89]];
// Фонари «Комби» — крупные, по углам кормы, верх оранжевый, низ красный (у седана — узкие и «плавники»).
const TAIL = { x: [0.37, 0.67], y: [0.61, 0.71, 0.8], z: -2.04, depth: 0.015, colors: ['#ff2a1a', '#ff8a1e'] };
const PLATE_UP = 0.1; // задний номер — между фонарями, выше, чем у седана
const lerp = (table, z) => {
  for (let i = 1; i < table.length; i++) {
    const [z0, a] = table[i - 1], [z1, b] = table[i];
    if (z >= z1) return a + ((b - a) * (z - z0)) / (z1 - z0);
  }
  return table[table.length - 1][1];
};
const base = (z) => (z >= Z_CUT ? BASE[0][1] : lerp(BASE, z));

const model = loadMoskvich(resolve(process.argv.slice(2).find(arg => arg !== '--base') || MOSKVICH_SRC));
const body = (mat) => model.prims.filter((p) => p.mat === mat);

// ---------------------------------------------------------------- сечение салона в шве

// Отрезки пересечения плоскости z = Z_CUT с треугольниками кузова, стёкол и хрома.
const y0 = base(Z_CUT);
const segs = [];
for (const mat of ['Carpaint', 'Glass', 'Chrome']) for (const p of body(mat)) {
  for (let t = 0; t < p.idx.length; t += 3) {
    const v = [0, 1, 2].map((j) => [0, 1, 2].map((k) => p.pos[p.idx[t + j] * 3 + k]));
    const cut = [];
    for (let j = 0; j < 3; j++) {
      const a = v[j], b = v[(j + 1) % 3];
      if ((a[2] - Z_CUT) * (b[2] - Z_CUT) >= 0) continue;
      const u = (Z_CUT - a[2]) / (b[2] - a[2]);
      cut.push([a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u]);
    }
    if (cut.length === 2) {
      const [a, b, c] = v;
      const u = b.map((n, i) => n - a[i]), w = c.map((n, i) => n - a[i]);
      const normal = [u[1]*w[2] - u[2]*w[1], u[2]*w[0] - u[0]*w[2]];
      segs.push({ a: cut[0], b: cut[1], mat, normal });
    }
  }
}
// Внешний контур правой половины. Борт — горизонтальными лучами снаружи (самое дальнее пересечение на высоте y):
// так в контур попадает утопленная рамка окна под кромкой водостока; крыша — вертикальными сверху (самое
// высокое на ширине x). Лучи из одного центра водосток рамку заслоняет, и оболочка выходит толще седана в шве.
const cross = (axis, v) => {
  let best = null;
  for (const { a, b, mat } of segs) {
    if ((a[axis] - v) * (b[axis] - v) > 0 || a[axis] === b[axis]) continue;
    const u = (v - a[axis]) / (b[axis] - a[axis]), w = a[1 - axis] + (b[1 - axis] - a[1 - axis]) * u;
    if (!best || w > best.w) best = { w, mat };
  }
  return best;
};
const SIDE_TOP = 1.36, ROOF_EDGE = 0.58; // где кончается борт и начинается крыша
const dense = [];
for (let y = y0; y <= SIDE_TOP + 1e-6; y += 0.005) {
  const h = cross(1, y);
  if (h) dense.push({ x: h.w, y, mat: h.mat });
}
for (let x = ROOF_EDGE; x >= -1e-6; x -= 0.01) {
  const h = cross(0, Math.max(0, x));
  if (h && h.w > SIDE_TOP) dense.push({ x: Math.max(0, x), y: h.w, mat: h.mat });
}
// ---------------------------------------------------------------- седан без верха позади шва

// Остаётся всё ниже подоконной линии и всё впереди шва (верх, пересекающий шов, обрезается по нему).
const trim = (p) => {
  const low = pick(p, ([, y, z]) => y <= base(z) + 0.004);
  const high = clip(pick(p, ([, y, z]) => y > base(z) + 0.004), 2, Z_CUT, 1);
  const lowPos = low.pos, n = lowPos.length / 3;
  const pos = new Float32Array(lowPos.length + high.pos.length);
  pos.set(lowPos); pos.set(high.pos, lowPos.length);
  return { pos, idx: Uint32Array.from([...low.idx, ...Array.from(high.idx, (i) => i + n)]) };
};
// Фонари седана (узкие красные и оранжевые «плавники» на углах) с хромом «плавников» — вон, номер — выше, между новыми фонарями.
for (const p of model.prims) {
  if (p.mat === 'material_10') p.idx = new Uint32Array(0);
  if (p.mat === 'Lgt_2') p.idx = pick(p, ([, , z]) => z > -1.5).idx;
  if (p.mat === 'Chrome') p.idx = pick(p, ([x, y, z]) => !(z < -1.95 && Math.abs(x) > 0.6 && y > 0.58 && y < 0.95)).idx; // окантовка «плавников»
  if (p.mat === 'material_12') for (let i = 1; i < p.pos.length; i += 3) p.pos[i] += PLATE_UP;
}
const { parts } = moskvichParts(model, { trim, lockBorder: true });
// Фонарь — плоский блок на задней стенке: лицевая грань и боковины до стенки.
const geo = (arr) => ({ pos: new Float32Array(arr), idx: Uint32Array.from({ length: arr.length / 3 }, (_, i) => i) });

const box = (x0, x1, y0_, y1, z, d) => {
  const f = [[x0, y0_], [x1, y0_], [x1, y1], [x0, y1]].map(([x, y]) => [x, y, z]), b = f.map(([x, y]) => [x, y, z + d]);
  const tris = [];
  const q = (a, b2, c, e) => tris.push(...a, ...b2, ...c, ...a, ...c, ...e);
  q(f[0], f[3], f[2], f[1]); // лицом назад (−z)
  for (let i = 0; i < 4; i++) { const j = (i + 1) % 4; q(f[i], f[j], b[j], b[i]); }
  return tris;
};
for (const sx of [1, -1]) {
  const [xa, xb] = TAIL.x.map((x) => x * sx), [x0, x1] = sx > 0 ? [xa, xb] : [xb, xa];
  for (let k = 0; k < 2; k++) {
    parts.lights.push({ ...geo(box(x0, x1, TAIL.y[k], TAIL.y[k + 1], TAIL.z, TAIL.depth)), color: hex(TAIL.colors[k]) });
  }
}
const dir = `${root}/3d-models/kombi`;
const wheels = wheelSpec(model);
const width = bbox(body('Carpaint')).size[0];
const options = { cull: true, copyright: MOSKVICH_CREDIT, extras: { wheels, length: +model.length.toFixed(3), width: +width.toFixed(3), hub: true } };
if (process.argv.includes('--base')) {
  writeGlb(`${dir}/base.glb`, parts, options);
  // Preserve the folded gutter as well as the roof skin. An outer envelope
  // loses the return underneath the gutter, leaving a notch at the joint.
  const roof = segs.filter(({ mat, a, b }) => mat === 'Carpaint' && Math.min(a[1], b[1]) >= 1.3387);
  writeFileSync(`${dir}/section.json`, JSON.stringify({ side: dense, roof }));
} else {
  for (const p of readGltf(`${dir}/rear.gltf`)) {
    const [role, color] = p.mat.split(':');
    parts[role].push({ ...simplify([p], 1), color: hex(color) });
  }
  writeGlb(`${root}/public/models/kombi.glb`, parts, options);
}
