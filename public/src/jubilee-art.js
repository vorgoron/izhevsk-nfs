import * as THREE from 'three';

export const JUBILEE_LABEL = '100 000 · Ижевск';
export const JUBILEE_REWARD = 'reward:largus-100k';
export const JUBILEE_DECAL = '100k';

function artwork(width, height, paint) {
  const canvas = document.createElement('canvas');
  Object.assign(canvas, { width, height });
  paint(canvas.getContext('2d'));
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 4;
  return texture;
}

let sticker;
export function jubileeStickerMaterial() {
  return sticker ??= new THREE.MeshLambertMaterial({
    map: artwork(512, 128, (ctx) => {
      ctx.fillStyle = '#242321';
      ctx.fillRect(0, 0, 512, 128);
      ctx.strokeStyle = '#e9b86a';
      ctx.lineWidth = 6;
      ctx.strokeRect(10, 10, 492, 108);
      ctx.fillStyle = '#fff2d6';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.font = 'bold 53px Arial, sans-serif';
      ctx.fillText(JUBILEE_LABEL, 256, 68);
    }),
    polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4,
  });
}

export function buildJubileeStand() {
  const group = new THREE.Group();
  group.name = 'Юбилейный стенд LADA Largus';
  const frame = new THREE.MeshLambertMaterial({ color: '#38322d' });
  const posts = new THREE.BoxGeometry(0.13, 2.1, 0.13);
  for (const x of [-1.76, 1.76]) {
    const post = new THREE.Mesh(posts, frame);
    post.position.set(x, 1, 0);
    group.add(post);
  }
  const back = new THREE.Mesh(new THREE.BoxGeometry(4.05, 2.05, 0.14), frame);
  back.position.y = 2.12;
  group.add(back);
  const face = new THREE.Mesh(new THREE.PlaneGeometry(4, 2), new THREE.MeshBasicMaterial({
    map: artwork(1024, 512, (ctx) => {
      const gradient = ctx.createLinearGradient(0, 0, 1024, 512);
      gradient.addColorStop(0, '#222321');
      gradient.addColorStop(1, '#514133');
      ctx.fillStyle = gradient;
      ctx.fillRect(0, 0, 1024, 512);
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillStyle = '#fff2d6';
      ctx.font = 'bold 54px Arial, sans-serif';
      ctx.fillText('LADA LARGUS', 512, 104);
      ctx.fillStyle = '#edbb71';
      ctx.font = 'bold 198px Arial, sans-serif';
      ctx.fillText('100 000', 512, 265);
      ctx.strokeStyle = '#edbb71';
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.moveTo(117, 376);
      ctx.lineTo(907, 376);
      ctx.stroke();
      ctx.fillStyle = '#fff2d6';
      ctx.font = 'bold 48px Arial, sans-serif';
      ctx.fillText('ИЖЕВСК', 512, 434);
    }),
  }));
  face.position.set(0, 2.12, 0.075);
  group.add(face);
  return group;
}
