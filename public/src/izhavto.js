import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { cachedURL } from './cached.js';

const WALLS = ['podium', 'wing', 'west_return', 'low_hall', 'ramp_wall'];
const FLAGS = ['flag_poles', 'flag_feet', 'white_flag', 'orange_flag', 'blue_flag'];

function roofLettering(bounds) {
  const c = document.createElement('canvas');
  c.width = 1024;
  c.height = 128;
  const ctx = c.getContext('2d');
  ctx.textBaseline = 'middle';
  const wordmark = 'LADA';
  const city = 'ИЖЕВСК';
  ctx.font = '900 89px Arial, sans-serif';
  const first = ctx.measureText(wordmark).width;
  ctx.font = '400 89px Arial, sans-serif';
  const left = (c.width - first - 18 - ctx.measureText(city).width) / 2;
  ctx.fillStyle = '#202a30';
  ctx.font = '900 89px Arial, sans-serif';
  ctx.fillText(wordmark, left, 45);
  ctx.fillStyle = '#a34529';
  ctx.font = '400 89px Arial, sans-serif';
  ctx.fillText(city, left + first + 18, 45);
  ctx.textAlign = 'center';
  ctx.font = 'bold 29px Arial, sans-serif';
  ctx.fillStyle = '#2c3437';
  ctx.fillText('ИЖЕВСКИЙ АВТОМОБИЛЬНЫЙ ЗАВОД', c.width / 2, 107);

  const map = new THREE.CanvasTexture(c);
  map.colorSpace = THREE.SRGBColorSpace;
  map.anisotropy = 4;
  const material = new THREE.MeshLambertMaterial({ map, alphaTest: 0.4 });
  const center = bounds.getCenter(new THREE.Vector3());
  const height = 2.62;
  const front = new THREE.Mesh(new THREE.PlaneGeometry(23.5, height), material);
  front.position.set(center.x, center.y, bounds.max.z + 0.03);
  const side = new THREE.Mesh(new THREE.PlaneGeometry(21.3, height), material);
  side.position.set(bounds.min.x - 0.03, center.y, center.z);
  side.rotation.y = -Math.PI / 2;
  return [front, side];
}

export async function loadIzhavto() {
  try {
    const { scene } = await new GLTFLoader().loadAsync(await cachedURL('models/izhavto.glb'));
    for (const name of [...WALLS, 'tower', 'roof_band']) {
      const mesh = scene.getObjectByName(name);
      if (!mesh?.isMesh) throw new Error(`В GLB отсутствует ${name}`);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
    }
    const flags = new THREE.Group();
    flags.name = 'flag_group';
    for (const name of FLAGS) {
      const mesh = scene.getObjectByName(name);
      if (!mesh?.isMesh) throw new Error(`В GLB отсутствует ${name}`);
      flags.add(mesh);
    }
    const roof = scene.getObjectByName('roof_band');
    scene.add(flags);
    scene.add(...roofLettering(new THREE.Box3().setFromObject(roof)));
    scene.name = 'izhavto';
    return scene;
  } catch (e) {
    console.warn('Не загрузилась модель Ижевского автозавода:', e);
    return null;
  }
}

export function placeIzhavtoDetails(world, model) {
  model.updateWorldMatrix(true, true);
  const flags = model.getObjectByName('flag_group');
  const feet = model.getObjectByName('flag_feet');
  const flagCenter = new THREE.Box3().setFromObject(feet).getCenter(new THREE.Vector3());
  flags.position.y = world.terrain(flagCenter.x, flagCenter.z) - model.position.y;
  for (const name of WALLS) {
    // Углы локального меша, повёрнутого вместе с фасадом. Мировой AABB накрыл бы и дорогу.
    const mesh = model.getObjectByName(name);
    mesh.geometry.computeBoundingBox();
    const { min, max } = mesh.geometry.boundingBox;
    const corners = [[min.x, min.z], [max.x, min.z], [max.x, max.z], [min.x, max.z]];
    world.addCollider(corners.map(([x, z]) => {
      const point = mesh.localToWorld(new THREE.Vector3(x, 0, z));
      return [point.x, point.z];
    }));
  }
}
