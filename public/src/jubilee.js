import * as THREE from 'three';
import { buildPlayerModel, CORIANDER } from './vehicles.js';
import { buildJubileeStand, JUBILEE_LABEL, JUBILEE_REWARD } from './jubilee-art.js';

// Площадка перед проходной и подъезд со стороны улицы Ленина у салона «Иж-Лада».
const PICKUP = { x: 5784, z: -3622, heading: 0.28, name: 'Проходная автозавода' };
const DESTINATION = { x: 6078, z: 875, name: 'Автосалон «Иж-Лада»' };
const PICKUP_RADIUS = 18, FINISH_RADIUS = 11;
const stopped = (car) => !car.air && !car.sink && car.vel.lengthSq() < 4;
const distance = (car, point) => Math.hypot(car.pos.x - point.x, car.pos.y - point.z);
const formatDistance = (d) => d < 1000 ? `${Math.round(d)} м` : `${(d / 1000).toFixed(1)} км`;

export class JubileeDelivery {
  constructor({ world, scene, citymap, car, el, wallet, notice, onPickup, onReturn }) {
    Object.assign(this, { world, citymap, car, el, wallet, notice, onPickup, onReturn });
    this.stage = null;
    this.target = null;
    this.label = el.querySelector('span');
    this.button = el.querySelector('button');
    this.button.addEventListener('click', () => {
      if (this.driving) this.#route(DESTINATION);
      else if (this.canPick) this.#pickup();
      else if (this.stage === 'pickup') this.#route(PICKUP);
    });

    this.stand = buildJubileeStand();
    this.stand.position.set(5788, world.ground(5788, -3614), -3614);
    this.stand.rotation.y = -1.29;
    scene.add(this.stand);
    this.parked = buildPlayerModel('largus', CORIANDER);
    this.parked.name = 'Юбилейный Largus';
    this.parked.position.set(PICKUP.x, world.ground(PICKUP.x, PICKUP.z), PICKUP.z);
    this.parked.rotation.y = PICKUP.heading;
    scene.add(this.parked);
    this.beacon = new THREE.Group();
    const glow = new THREE.MeshBasicMaterial({ color: '#ffc168', transparent: true, opacity: 0.4, depthWrite: false, side: THREE.DoubleSide });
    const pillar = new THREE.Mesh(new THREE.CylinderGeometry(0.7, 0.7, 26, 16, 1, true), glow);
    pillar.position.y = 13;
    const ring = new THREE.Mesh(new THREE.RingGeometry(3.2, 3.6, 40), glow);
    ring.rotation.x = -Math.PI / 2;
    ring.position.y = 0.15;
    this.beacon.add(pillar, ring);
    this.beacon.visible = false;
    scene.add(this.beacon);
    for (const mesh of [this.stand, this.parked, this.beacon]) mesh.userData.perf = 'юбилей Ларгуса';
  }

  get driving() { return this.stage === 'delivery'; }

  toggle(blocked) {
    if (this.stage) {
      this.#end();
      this.notice('Юбилейный рейс отменён');
    } else if (blocked) {
      this.notice('Юбилейный рейс доступен после гонки');
    } else {
      this.stage = 'pickup';
      this.#mark(PICKUP);
      this.#route(PICKUP);
      this.notice('Подъедьте к проходной автозавода и заберите Largus');
    }
  }

  #mark({ x, z }) {
    this.beacon.position.set(x, this.world.ground(x, z), z);
    this.beacon.visible = true;
  }

  #route({ x, z, name }) {
    if (this.citymap.go(x, z, name)) this.target = this.citymap.target;
    else this.notice(`Маршрут не найден · ${name}`);
  }

  #pickup() {
    if (!this.canPick || !stopped(this.car) || distance(this.car, PICKUP) >= PICKUP_RADIUS) return;
    this.stage = 'delivery';
    this.parked.visible = false;
    this.onPickup(PICKUP, CORIANDER);
    this.#mark(DESTINATION);
    this.#route(DESTINATION);
    this.notice('Ларгус у вас. Доставьте его в «Иж-Лада» и остановитесь у метки');
  }

  #end() {
    const restoreCar = this.driving;
    this.stage = null;
    if (this.target && this.citymap.target === this.target) this.citymap.clear();
    this.target = null;
    this.beacon.visible = false;
    this.el.hidden = true;
    if (restoreCar) this.onReturn();
  }

  update(blocked) {
    const driving = this.driving;
    const d = distance(this.car, driving ? DESTINATION : PICKUP);
    const nearPickup = !driving && d < PICKUP_RADIUS;
    this.canPick = !blocked && nearPickup && stopped(this.car);
    this.parked.visible = !driving && d < 280;
    if (driving && d < FINISH_RADIUS && stopped(this.car)) {
      this.#end();
      if (this.wallet.owns(JUBILEE_REWARD)) {
        this.notice('Ларгус доставлен');
      } else {
        this.wallet.grant([JUBILEE_REWARD]);
        this.notice(`Ларгус доставлен · Наклейка «${JUBILEE_LABEL}» открыта в гараже`);
      }
      return;
    }
    this.el.hidden = blocked || (!this.stage && !nearPickup);
    if (this.el.hidden) return;
    const label = driving
      ? d < FINISH_RADIUS ? 'Остановитесь у автосалона' : `«Иж-Лада» · ${formatDistance(d)}`
      : nearPickup ? 'Юбилейный Largus у проходной' : `Автозавод · ${formatDistance(d)}`;
    if (this.label.textContent !== label) this.label.textContent = label;
    const button = nearPickup ? 'Забрать Ларгус' : 'Маршрут';
    if (this.button.textContent !== button) this.button.textContent = button;
    this.button.hidden = !nearPickup && !!this.target && this.target === this.citymap.target;
    this.button.disabled = nearPickup && !this.canPick;
  }
}
