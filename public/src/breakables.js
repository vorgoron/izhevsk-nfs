// Ломаемое у дорог: фонарные столбы, светофоры, камеры, рекламные щиты, остановки, лёгкие заборы кусками (деревья — тоже здесь, но не ломаются). Машина сносит их ударом быстрее
// breakV (по нормали), медленнее — упирается, как в стену. Снесённое — отдельный меш на тех же
// геометриях: падает от удара (поворот вокруг основания под тяжестью), скользит и ложится; экземпляр
// на месте спрятан. Обратно встаёт, когда игрок уехал далеко. Сбитые машины трафика тоже сносят.
import * as THREE from 'three';
import { HitFX } from './effects.js';
import { World } from './world.js';

// r — радиус стойки, h — высота (до верха), tip — запас верха над землёй лёжа, breakV — м/с по нормали,
// loss — доля скорости по нормали, которую теряет машина, kick — доля скорости машины, с которой летит основание.
// Необязательные: over — на сколько ниже верха машина ещё задевает (1 м), hop — доля подскока основания (1),
// lift — подъём упавшего над землёй (0).
const KINDS = {
  pole: { r: 0.18, h: 9, tip: 0.15, breakV: 3, loss: 0.25, kick: 0.35 },
  signal: { r: 0.12, h: 4.1, tip: 0.2, breakV: 2, loss: 0.12, kick: 0.3 },
  camera: { r: 0.11, h: 5.6, tip: 0.2, breakV: 3, loss: 0.15, kick: 0.3 },
  board: { r: 0.5, h: 8.55, tip: 0.3, breakV: 6, loss: 0.45, kick: 0.15 },
  tree: { r: 0.3, h: 6, breakV: Infinity }, // не сбить: упираешься на любой скорости; r — на масштаб 1
  // Кусок забора (≤ 5 м): отрезок толщиной 2r, высота — своя у куска; падает плашмя поперёк.
  fence: { r: 0.08, tip: 0.04, breakV: 3, loss: 0.12, kick: 0.25, over: 0.4, hop: 0, lift: 0.04 },
  // Мелочи из OSM (props.js): знаки, столбики, детские площадки; шлагбаум — стрела отрезком (как забор).
  sign: { r: 0.06, h: 2.9, tip: 0.3, breakV: 1.5, loss: 0.05, kick: 0.35 },
  bollard: { r: 0.12, h: 0.9, tip: 0.1, breakV: 4, loss: 0.2, kick: 0.3, over: 0.2 },
  play: { r: 1.2, h: 2.4, tip: 0.3, breakV: 4, loss: 0.25, kick: 0.2 },
  gate: { r: 0.06, h: 1.1, tip: 0.04, breakV: 1.5, loss: 0.05, kick: 0.3, over: 0.2, hop: 0, lift: 0.04 },
  // Остановка (build.js: buildStopChunk): павильон — отрезок вдоль него толщиной 2r (4,6 × 1,8 м), опрокидывается
  // назад или вперёд; знак — стойка, как у знаков из OSM.
  pavilion: { r: 0.9, h: 2.7, tip: 0.4, breakV: 5, loss: 0.35, kick: 0.15, over: 0.4, hop: 0.3 },
  stopSign: { r: 0.06, h: 2.9, tip: 0.3, breakV: 1.5, loss: 0.05, kick: 0.35 },
};
const CELL = 16;          // м: клетка сетки поиска
const MAX_DEBRIS = 40;    // больше — самое старое встаёт на место
const RESPAWN_AGE = 20;   // с: не раньше этого
const RESPAWN_DIST = 150; // м: и только если игрок дальше
const G = 9.8, SLIDE = 6; // тяжесть; торможение основания о землю, м/с²

const _m = new THREE.Matrix4();
const _qt = new THREE.Quaternion(), _qy = new THREE.Quaternion(), _axis = new THREE.Vector3();
const UP = new THREE.Vector3(0, 1, 0);
const ZERO = new THREE.Matrix4().makeScale(0, 0, 0);

export class Breakables {
  constructor(world, scene) {
    this.world = world;
    this.grid = new Map();   // клетка → предметы
    this.owners = new Map(); // меш-источник → его предметы
    this.debris = [];
    this.smashes = [];       // снесли за кадр: { x, z, s } — забирает Sound.smash
    this.group = new THREE.Group();
    this.group.userData.perf = 'обломки';
    scene.add(this.group);
    this.sparks = new HitFX(scene);
    this.lampOff = new THREE.MeshBasicMaterial({ color: '#1e1f21' });
  }

  #cell(x, z) { return Math.floor(x / CELL) * 100000 + Math.floor(z / CELL); }

  #add(owner, items) {
    if (!items.length) return;
    this.owners.set(owner, items);
    for (const it of items) {
      const k = this.#cell(it.x, it.z);
      let list = this.grid.get(k);
      if (!list) this.grid.set(k, (list = []));
      list.push(it);
    }
  }

  // Квадрат выгружен: его предметы и обломки — прочь (заново построенный квадрат — целый).
  remove(owner) {
    const items = this.owners.get(owner);
    if (!items) return;
    this.owners.delete(owner);
    const gone = new Set(items);
    // По клеткам, а не по предметам: два предмета в одной клетке — второй найдёт её уже удалённой.
    for (const k of new Set(items.map((it) => this.#cell(it.x, it.z)))) {
      const list = this.grid.get(k);
      if (!list) continue;
      const rest = list.filter((o) => !gone.has(o));
      if (rest.length) this.grid.set(k, rest);
      else this.grid.delete(k);
    }
    this.debris = this.debris.filter((d) => {
      if (!gone.has(d.item)) return true;
      this.#drop(d);
      return false;
    });
  }

  // Фонарные столбы квадрата (buildPoleChunk): один InstancedMesh, геометрия от основания.
  // Пятно света под фонарём (glow[1], свои матрицы) гаснет и возвращается вместе со столбом.
  addPoles(mesh) {
    const pool = mesh.userData.glow?.[1];
    const cables = mesh.userData.cables?.userData;
    this.#add(mesh, mesh.userData.spots.map(([x, y, z, a], i) => {
      let pm = null;
      return {
        kind: KINDS.pole, x, y, z, a,
        hide: () => { cables?.setDown(i, true); if (pool) pm = hideInstance(pool, i); return hideInstance(mesh, i); },
        show: (m) => { cables?.setDown(i, false); if (pm) showInstance(pool, i, pm); pm = null; showInstance(mesh, i, m); },
        make: () => new THREE.Mesh(mesh.geometry, mesh.material),
      };
    }));
  }

  // Опоры контактной сети троллейбусов (wires.js): InstancedMesh единичной высоты, spots — [x, низ, z, верх].
  addTrolleyPoles(mesh) {
    this.#add(mesh, mesh.userData.spots.map(([x, y, z, top], i) => ({
      kind: KINDS.pole, x, y, z, a: 0, h: top - y, top,
      hide: () => hideInstance(mesh, i),
      show: (m) => showInstance(mesh, i, m),
      make: () => { const o = new THREE.Mesh(mesh.geometry, mesh.material); o.scale.y = top - y; return o; },
    })));
  }

  // Мелочи квадрата (buildPropChunk): InstancedMesh, геометрия от основания, вид — mesh.userData.breakKind.
  addProps(mesh) {
    const kind = KINDS[mesh.userData.breakKind];
    this.#add(mesh, mesh.userData.spots.map(([x, y, z, a], i) => ({
      kind, x, y, z, a,
      hide: () => hideInstance(mesh, i),
      show: (m) => showInstance(mesh, i, m),
      make: () => new THREE.Mesh(mesh.geometry, mesh.material),
    })));
  }

  // Шлагбаумы квадрата: стойка (posts) и стрела (posts.userData.arms, растянута на длину len вдоль своей оси x).
  // Бьётся стрела — отрезок от стойки поперёк дороги; падает вместе со стойкой.
  addGates(posts) {
    const arms = posts.userData.arms;
    this.#add(posts, posts.userData.spots.map(([x, y, z, a, len], i) => {
      let am = null;
      const ux = Math.cos(a), uz = -Math.sin(a); // ось x экземпляра в мире
      return {
        kind: KINDS.gate, x, y, z, a, top: y + 1.1, low: y,
        seg: { ax: x, az: z, bx: x + ux * len, bz: z + uz * len },
        hide: () => { am = hideInstance(arms, i); return hideInstance(posts, i); },
        show: (m) => { if (am) showInstance(arms, i, am); am = null; showInstance(posts, i, m); },
        make: () => {
          const g = new THREE.Group();
          g.add(new THREE.Mesh(posts.geometry, posts.material));
          const arm = new THREE.Mesh(arms.geometry, arms.material);
          arm.scale.set(len, 1, 1);
          g.add(arm);
          return g;
        },
      };
    }));
  }

  // Лёгкий забор квадрата (buildFenceChunk): куски — отрезки, вершины куска v0…v1 в общей геометрии.
  addFences(mesh) {
    const geo = mesh.geometry, pos = geo.attributes.position;
    this.#add(mesh, mesh.userData.pieces.map((p) => {
      let saved = null;
      return {
        kind: KINDS.fence, x: p.x, y: p.y, z: p.z, a: p.a, h: p.h, top: p.top, low: p.y0,
        seg: { ax: p.ax, az: p.az, bx: p.bx, bz: p.bz },
        hide: () => {
          saved = pos.array.slice(p.v0 * 3, p.v1 * 3);
          pos.array.fill(0, p.v0 * 3, p.v1 * 3);
          pos.needsUpdate = true;
          return null;
        },
        show: () => {
          if (saved) { pos.array.set(saved, p.v0 * 3); pos.needsUpdate = true; }
        },
        make: () => {
          const g = new THREE.BufferGeometry();
          const attr = (name, n) => new THREE.Float32BufferAttribute(geo.attributes[name].array.slice(p.v0 * n, p.v1 * n), n);
          g.setAttribute('position', new THREE.Float32BufferAttribute(saved, 3));
          for (const [name, n] of [['normal', 3], ['uv', 2], ['color', 3]]) g.setAttribute(name, attr(name, n));
          g.applyMatrix4(_m.makeRotationY(-p.a).multiply(new THREE.Matrix4().makeTranslation(-p.x, -p.y, -p.z)));
          const o = new THREE.Mesh(g, mesh.material);
          o.userData.own = g;
          return o;
        },
      };
    }));
  }

  // Остановки квадрата: каркас павильона или стойка знака (mesh.userData.stop — вид) и меши с той же матрицей
  // экземпляра (стёкла, лица знака — userData.parts). Павильон — отрезок вдоль своей оси x (4,6 м).
  addStop(mesh) {
    const kind = KINDS[mesh.userData.stop], meshes = [mesh, ...mesh.userData.parts];
    this.#add(mesh, mesh.userData.spots.map(([x, y, z, a], i) => {
      let saved = null;
      const ux = Math.cos(a) * 2.3, uz = -Math.sin(a) * 2.3; // ось x экземпляра в мире, полдлины
      return {
        kind, x, y, z, a,
        seg: kind === KINDS.pavilion ? { ax: x - ux, az: z - uz, bx: x + ux, bz: z + uz } : undefined,
        hide: () => { saved = meshes.map((o) => hideInstance(o, i)); return saved[0]; },
        show: () => meshes.forEach((o, k) => showInstance(o, i, saved[k])),
        make: () => {
          const g = new THREE.Group();
          for (const o of meshes) g.add(new THREE.Mesh(o.geometry, o.material));
          return g;
        },
      };
    }));
  }

  // Деревья квадрата (buildTreeChunk): стволы — препятствие, радиус по масштабу дерева.
  addTrees(trunks) {
    this.#add(trunks, trunks.userData.spots.map(([x, y, z, s]) => ({ kind: KINDS.tree, x, y, z, r: KINDS.tree.r * s })));
  }

  // Щиты квадрата (buildBillboardChunk): рамы — InstancedMesh, плакаты — геометрия на рекламодателя (faces[adv]),
  // по 8 вершин на щит (k — номер щита в ней).
  addBoards(frames, ...faceList) {
    this.#add(frames, frames.userData.spots.map(({ x, y, z, dx, dz, adv, k }, i) => {
      const a = Math.atan2(dx, dz);
      const faces = faceList[adv], pos = faces.geometry.attributes.position;
      let saved = null;
      return {
        kind: KINDS.board, x, y, z, a,
        hide: () => {
          saved = pos.array.slice(k * 24, k * 24 + 24);
          pos.array.fill(0, k * 24, k * 24 + 24); // все вершины в одной точке — треугольников не видно
          pos.needsUpdate = true;
          return hideInstance(frames, i);
        },
        show: (m) => {
          if (saved) { pos.array.set(saved, k * 24); pos.needsUpdate = true; }
          showInstance(frames, i, m);
        },
        // Плакаты — свой кусок геометрии в осях щита (UV те же, поэтому смена плаката идёт и на обломке).
        make: () => {
          const g = new THREE.Group();
          g.add(new THREE.Mesh(frames.geometry, frames.material));
          const fg = new THREE.BufferGeometry();
          const attr = (name, n) => new THREE.Float32BufferAttribute(faces.geometry.attributes[name].array.slice(k * 8 * n, (k + 1) * 8 * n), n);
          fg.setAttribute('position', new THREE.Float32BufferAttribute(saved, 3));
          fg.setAttribute('normal', attr('normal', 3));
          fg.setAttribute('uv', attr('uv', 2));
          fg.setIndex([0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7]);
          fg.applyMatrix4(_m.makeRotationY(-a).multiply(new THREE.Matrix4().makeTranslation(-x, -y, -z)));
          g.add(new THREE.Mesh(fg, faces.material));
          g.userData.own = fg;
          return g;
        },
      };
    }));
  }

  // Светофоры (signals.js): столб и корпус — общая матрица от основания, лампы — свои матрицы в мире.
  addSignals(signals) {
    const items = [];
    for (const ap of signals.list) {
      if (!ap.cell) continue; // столба нет
      const meshes = ap.cell.meshes, i = ap.slot; // [столб с корпусом, лампы ×3] его ячейки
      meshes[0].getMatrixAt(i, _m);
      const e = _m.elements;
      const x = e[12], y = e[13], z = e[14], a = Math.atan2(e[8], e[10]);
      let saved = null;
      items.push({
        kind: KINDS.signal, x, y, z, a,
        hide: () => {
          saved = meshes.map((mesh) => hideInstance(mesh, i));
          return saved[0];
        },
        show: () => meshes.forEach((mesh, k) => showInstance(mesh, i, saved[k])),
        make: () => {
          const g = new THREE.Group();
          g.add(new THREE.Mesh(meshes[0].geometry, meshes[0].material));
          const inv = saved[0].clone().invert();
          for (let k = 1; k < meshes.length; k++) { // лампы — погасшие
            const l = new THREE.Mesh(meshes[k].geometry, this.lampOff);
            new THREE.Matrix4().multiplyMatrices(inv, saved[k]).decompose(l.position, l.quaternion, l.scale);
            g.add(l);
          }
          return g;
        },
      });
    }
    this.#add(signals, items);
  }

  // Камеры (cameras.js): столб, консоль, корпус и объектив — одна матрица на камеру. Снесена — не снимает
  // (c.broken), встала на место — снова работает.
  addCameras(cameras) {
    const meshes = cameras.meshes ?? [];
    if (!meshes.length) return;
    this.#add(cameras, cameras.list.map((c, i) => {
      meshes[0].getMatrixAt(i, _m);
      const e = _m.elements;
      let saved = null;
      return {
        kind: KINDS.camera, x: e[12], y: e[13], z: e[14], a: Math.atan2(e[8], e[10]),
        hide: () => { c.broken = true; saved = meshes.map((mesh) => hideInstance(mesh, i)); return saved[0]; },
        show: () => { c.broken = false; meshes.forEach((mesh, k) => showInstance(mesh, i, saved[k])); },
        make: () => {
          const g = new THREE.Group();
          for (const mesh of meshes) g.add(new THREE.Mesh(mesh.geometry, mesh.material));
          return g;
        },
      };
    }));
  }

  #near(x, z, fn) {
    const ci = Math.floor(x / CELL), cj = Math.floor(z / CELL);
    for (let i = ci - 1; i <= ci + 1; i++) {
      for (let j = cj - 1; j <= cj + 1; j++) {
        const list = this.grid.get(i * 100000 + j);
        if (list) for (const it of list) if (!it.broken) fn(it);
      }
    }
  }

  // Целые предметы рядом с точкой (клетки 3×3 вокруг неё): посты ДПС отходят от столбов (police.js).
  around(x, z, fn) { this.#near(x, z, fn); }

  // Каждый шаг физики: машина игрока — прямоугольник кузова против круга стойки.
  collide(car) {
    const hl = (car.model.userData.length ?? 4.2) / 2, hw = (car.model.userData.width ?? 1.8) / 2;
    const f = car.forward, r = car.right, cx = car.pos.x, cz = car.pos.y;
    this.#near(cx, cz, (it) => {
      const k = it.kind;
      if (car.y > (it.top ?? it.y + k.h) - (k.over ?? 1) || car.y < (it.low ?? it.y) - 1.5) return; // выше или ниже
      const hit = it.seg ? segHit(it.seg, k.r, cx, cz, f, r, hl, hw) : postHit(it, it.r ?? k.r, cx, cz, f, r, hl, hw);
      if (!hit) return;
      const { nx, nz, depth, px, pz } = hit;
      const vn = car.vel.x * nx + car.vel.y * nz;
      if (-vn >= k.breakV) {
        const dv = -vn * k.loss;
        car.push(nx * dv, nz * dv, px, pz);
        car.impact = Math.max(car.impact, Math.min(1, -vn / 30));
        this.#break(it, car.vel.x, car.vel.y, nx, nz, car.y, px, pz);
        return;
      }
      // Медленно (или дерево) — упёрлись; из зажатия о столб выезжаем, как с машинами (сквозь забор — нет).
      if (car.ghostVehicles > 0 && k !== KINDS.tree && k !== KINDS.fence) return;
      car.contact = true;
      car.pos.x += nx * depth;
      car.pos.y += nz * depth;
      if (vn < 0) {
        car.vel.x -= 1.2 * vn * nx;
        car.vel.y -= 1.2 * vn * nz;
        car.impact = Math.max(car.impact, Math.min(1, -vn / 20));
      }
    });
  }

  // Сбитые машины трафика (свободные тела) сносят то, во что влетели, и теряют скорость.
  #collideTraffic(traffic) {
    for (const v of traffic.vehicles) {
      const kn = v.knock;
      if (!v.active || !kn) continue;
      for (const vo of v.circles) {
        const cx = v.x + v.dx * vo, cz = v.z + v.dz * vo;
        this.#near(cx, cz, (it) => {
          const ir = it.r ?? it.kind.r;
          const c = it.seg ? World.closest(it.seg, cx, cz) : { px: it.x, pz: it.z, d: Math.hypot(cx - it.x, cz - it.z) };
          const d = c.d;
          if (d >= v.r + ir || d < 1e-6) return;
          const nx = (cx - c.px) / d, nz = (cz - c.pz) / d, vn = kn.vx * nx + kn.vz * nz;
          if (it.kind === KINDS.tree) { // от дерева — отскок
            v.x += nx * (v.r + ir - d);
            v.z += nz * (v.r + ir - d);
            if (vn < 0) { kn.vx -= 1.25 * vn * nx; kn.vz -= 1.25 * vn * nz; }
            return;
          }
          if (-vn < it.kind.breakV) return; // медленно — стоит (сбитая и так тормозит)
          const loss = it.kind.loss * (v.bus ? 0.3 : 1);
          kn.vx -= vn * loss * nx;
          kn.vz -= vn * loss * nz;
          this.#break(it, kn.vx, kn.vz, nx, nz, it.y, c.px + nx * ir, c.pz + nz * ir);
        });
      }
    }
  }

  // (px, pz) — точка удара (искры).
  #break(it, vx, vz, nx, nz, y, px, pz) {
    it.broken = true;
    const m = it.hide();
    const obj = it.make();
    obj.traverse((o) => { if (o.isMesh) o.castShadow = !o.material.alphaTest && !o.material.transparent; }); // решётка и стёкла — без тени-плиты
    this.group.add(obj);
    const sp = Math.hypot(vx, vz), k = it.kind;
    // Падает по ходу удара; основание отлетает с долей скорости, вверх — подскок. Забор — плашмя, поперёк себя.
    let fx = sp > 0.1 ? vx / sp : -nx, fz = sp > 0.1 ? vz / sp : -nz;
    if (it.seg) {
      const s = it.seg, L = Math.hypot(s.bx - s.ax, s.bz - s.az) || 1;
      const ux = (s.bx - s.ax) / L, uz = (s.bz - s.az) / L, sg = Math.sign(fx * uz - fz * ux) || 1;
      fx = uz * sg;
      fz = -ux * sg;
    }
    const h = it.h ?? k.h;
    const d = {
      item: it, obj, m, age: 0,
      x: it.x, y: it.y, z: it.z, vx: vx * k.kick, vz: vz * k.kick, vy: (k.hop ?? 1) * (1 + sp * 0.04 * k.kick * 3),
      fx, fz, th: 0, w: (0.4 + sp * 0.07) * Math.sqrt(6 / h), yaw: it.a, yawV: (Math.random() - 0.5) * 1.2,
      rest: false,
    };
    this.debris.push(d);
    if (this.debris.length > MAX_DEBRIS) this.#drop(this.debris.shift(), true);
    const s = Math.min(1, sp / 25);
    this.sparks.burst(px, y + 0.6, pz, nx, nz, s);
    this.smashes.push({ x: px, z: pz, s: Math.max(0.3, s) });
    this.#pose(d);
  }

  // Убрать обломок; restore — поставить экземпляр обратно (квадрат ещё загружен).
  #drop(d, restore = false) {
    this.group.remove(d.obj);
    d.obj.userData.own?.dispose();
    if (restore) {
      d.item.show(d.m);
      d.item.broken = false;
    }
  }

  #pose(d) {
    _axis.set(d.fz, 0, -d.fx); // вокруг этой оси «верх» наклоняется к (fx, fz)
    _qt.setFromAxisAngle(_axis, d.th);
    _qy.setFromAxisAngle(UP, d.yaw);
    d.obj.position.set(d.x, d.y + (d.item.kind.lift ?? 0), d.z); // лежащий забор — чуть над землёй, без мерцания
    d.obj.quaternion.multiplyQuaternions(_qt, _qy);
  }

  update(dt, car, traffic) {
    if (traffic?.enabled) this.#collideTraffic(traffic);
    this.sparks.update(dt);
    const w = this.world;
    for (const d of this.debris) {
      d.age += dt;
      if (d.rest) continue;
      const k = d.item.kind, h = d.item.h ?? k.h;
      // Основание: летит, пока выше земли, потом скользит с трением.
      const gy = w.terrain(d.x, d.z);
      d.vy -= G * dt;
      d.y += d.vy * dt;
      let onGround = false;
      if (d.y <= gy) { d.y = gy; d.vy = 0; onGround = true; }
      if (onGround) {
        const v = Math.hypot(d.vx, d.vz), nv = Math.max(0, v - SLIDE * dt);
        if (v > 0) { d.vx *= nv / v; d.vz *= nv / v; }
        d.yawV *= Math.exp(-3 * dt);
      }
      d.x += d.vx * dt;
      d.z += d.vz * dt;
      d.yaw += d.yawV * dt;
      // Наклон: как стержень на шарнире, θ'' = 3g / 2h · sin θ.
      d.w += (1.5 * G / h) * Math.sin(d.th + 0.05) * dt;
      d.th += d.w * dt;
      const tx = d.x + d.fx * h * Math.sin(d.th), tz = d.z + d.fz * h * Math.sin(d.th);
      const tipY = d.y + h * Math.cos(d.th);
      if (d.w > 0 && (tipY <= w.terrain(tx, tz) + k.tip || d.th >= Math.PI / 2)) {
        d.th = Math.min(d.th, Math.PI / 2); // дальше плашмя — уже в земле
        d.w = -d.w * 0.2; // лёг — чуть подпрыгнул верхом
        if (Math.abs(d.w) < 0.25) d.w = 0;
      }
      if (d.w === 0 && onGround && Math.hypot(d.vx, d.vz) < 0.05) d.rest = true;
      this.#pose(d);
    }
    // Далеко и давно — снова стоит.
    this.debris = this.debris.filter((d) => {
      if (d.age < RESPAWN_AGE || Math.hypot(d.item.x - car.pos.x, d.item.z - car.pos.y) < RESPAWN_DIST) return true;
      this.#drop(d, true);
      return false;
    });
  }
}

// Прямоугольник кузова (центр, оси f/r, полуразмеры hl/hw) против круга стойки: нормаль к машине — по оси
// наименьшего перекрытия; px, pz — точка удара на стойке.
function postHit(it, ir, cx, cz, f, r, hl, hw) {
  const dx = it.x - cx, dz = it.z - cz;
  const lon = dx * f.x + dz * f.y, lat = dx * r.x + dz * r.y;
  const plon = hl + ir - Math.abs(lon), plat = hw + ir - Math.abs(lat);
  if (plon <= 0 || plat <= 0) return null;
  const byLon = plon < plat, depth = byLon ? plon : plat;
  const sg = -Math.sign(byLon ? lon : lat) || -1;
  const nx = (byLon ? f.x : r.x) * sg, nz = (byLon ? f.y : r.y) * sg;
  return { nx, nz, depth, px: it.x + nx * ir, pz: it.z + nz * ir };
}

// То же против куска забора — прямоугольника толщиной 2t: разделяющие оси — оси кузова и забора.
function segHit(s, t, cx, cz, f, r, hl, hw) {
  const ex = s.bx - s.ax, ez = s.bz - s.az, L = Math.hypot(ex, ez) || 1;
  const ux = ex / L, uz = ez / L, mx = (s.ax + s.bx) / 2, mz = (s.az + s.bz) / 2;
  const dx = cx - mx, dz = cz - mz; // от забора к машине
  let best = null;
  for (const [ax, az] of [[f.x, f.y], [r.x, r.y], [ux, uz], [-uz, ux]]) {
    const dist = dx * ax + dz * az;
    const rc = hl * Math.abs(f.x * ax + f.y * az) + hw * Math.abs(r.x * ax + r.y * az);
    const rs = (L / 2 + t) * Math.abs(ux * ax + uz * az) + t * Math.abs(-uz * ax + ux * az);
    const depth = rc + rs - Math.abs(dist);
    if (depth <= 0) return null;
    if (!best || depth < best.depth) best = { nx: ax * (Math.sign(dist) || 1), nz: az * (Math.sign(dist) || 1), depth };
  }
  const c = World.closest(s, cx, cz);
  best.px = c.px;
  best.pz = c.pz;
  return best;
}

// Спрятать экземпляр (масштаб 0), вернуть его матрицу.
function hideInstance(mesh, i) {
  const m = new THREE.Matrix4();
  mesh.getMatrixAt(i, m);
  mesh.setMatrixAt(i, ZERO);
  mesh.instanceMatrix.needsUpdate = true;
  return m;
}

function showInstance(mesh, i, m) {
  mesh.setMatrixAt(i, m);
  mesh.instanceMatrix.needsUpdate = true;
}
