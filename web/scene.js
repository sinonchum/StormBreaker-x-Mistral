// 3D scene: a flat Texas outline with one column per zone. Objects are built once per zone set;
// changing the hour only moves targets, and the render loop eases the columns towards them.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { fmtMW, isNum } from './util.js';

// Rough Texas outline as [lat, lon], clockwise from the north-west corner of the panhandle.
const TEXAS = [
  [36.5, -103.04], [36.5, -100.0], [34.56, -100.0], [34.2, -98.6], [33.85, -97.2], [33.9, -96.0],
  [33.65, -94.6], [33.55, -94.04], [32.0, -94.04], [31.0, -93.55], [29.75, -93.85], [29.3, -94.8],
  [28.6, -96.0], [27.75, -97.0], [26.6, -97.3], [25.9, -97.15], [26.1, -98.3], [26.4, -99.1],
  [27.5, -99.5], [28.7, -100.5], [29.4, -101.0], [29.8, -102.3], [29.0, -103.1], [29.3, -104.0],
  [30.0, -104.7], [30.7, -105.1], [31.75, -106.6], [32.0, -106.6], [32.0, -103.06],
];
const LAT0 = 31.2, LON0 = -100;
const KX = Math.cos((LAT0 * Math.PI) / 180); // shrink longitude so the map is not stretched
const H = 3; // world-space height of 100% of design peak
const COLORS = { ok: 0x2dd4bf, warn: 0xf59e0b, blocked: 0xef4444 };
const NEUTRAL = 0x64748b;
const EASE = 0.22;
const project = (lat, lon) => ({ x: (lon - LON0) * KX, z: -(lat - LAT0) }); // north is -z

export function createScene(container, labelLayer, onSelect) {
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  const canvas = renderer.domElement;
  container.prepend(canvas);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0b1016);
  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 200);
  camera.position.set(0, 9.5, 11.5);
  const controls = new OrbitControls(camera, canvas);
  controls.target.set(0, 0.8, 0);
  controls.enableDamping = true;
  controls.minDistance = 4;
  controls.maxDistance = 40;
  controls.maxPolarAngle = Math.PI / 2 - 0.05;

  scene.add(new THREE.AmbientLight(0xffffff, 1.3));
  const sun = new THREE.DirectionalLight(0xffffff, 2.2);
  sun.position.set(6, 12, 8);
  scene.add(sun);

  // Ground: an extruded Texas slab whose top face sits at y = 0, plus a crisp outline.
  const shape = new THREE.Shape();
  TEXAS.forEach(([lat, lon], i) => {
    const p = project(lat, lon);
    if (i) shape.lineTo(p.x, -p.z); else shape.moveTo(p.x, -p.z);
  });
  const slab = new THREE.ExtrudeGeometry(shape, { depth: 0.15, bevelEnabled: false });
  slab.rotateX(-Math.PI / 2);
  slab.translate(0, -0.15, 0);
  scene.add(new THREE.Mesh(slab, new THREE.MeshStandardMaterial({ color: 0x1a2733, roughness: 1 })));
  const outline = TEXAS.map(([lat, lon]) => {
    const p = project(lat, lon);
    return new THREE.Vector3(p.x, 0.01, p.z);
  });
  scene.add(new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(outline), new THREE.LineBasicMaterial({ color: 0x5b7c96 })));

  const group = new THREE.Group();
  scene.add(group);
  let cols = [];
  let signature = '';
  let hour = 0;
  let selectedId = null;

  function build(zones) {
    for (const c of cols) {
      group.remove(c.root);
      c.label.remove();
      c.root.traverse((o) => { o.geometry?.dispose(); o.material?.dispose(); });
    }
    const maxPeak = Math.max(1, ...zones.map((z) => z.design_peak_mw || 0));
    cols = zones.map((z) => {
      const [lat, lon] = isNum(z.lat) && isNum(z.lon) ? [z.lat, z.lon] : [LAT0, LON0]; // map centre if missing
      const p = project(lat, lon);
      const r = Math.max(0.14, 0.55 * Math.sqrt((z.design_peak_mw || 0) / maxPeak)); // footprint ~ sqrt(design peak)
      const root = new THREE.Group();
      root.position.set(p.x, 0, p.z);

      const geo = new THREE.CylinderGeometry(r, r, 1, 40);
      geo.translate(0, 0.5, 0); // base at y = 0, so scale.y is the height
      const solid = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ color: NEUTRAL, roughness: 0.55, metalness: 0.1 }));
      const cap = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ color: NEUTRAL, transparent: true, opacity: 0.38, depthWrite: false }));
      const limit = new THREE.Mesh(new THREE.TorusGeometry(r * 1.3, 0.025, 8, 48), new THREE.MeshBasicMaterial({ color: 0xf1f5f9 }));
      limit.rotation.x = Math.PI / 2;
      limit.position.y = H; // design peak
      const halo = new THREE.Mesh(new THREE.RingGeometry(r * 1.45, r * 1.45 + 0.09, 48), new THREE.MeshBasicMaterial({ color: 0xffffff, side: THREE.DoubleSide }));
      halo.rotation.x = -Math.PI / 2;
      halo.position.y = 0.02;
      halo.visible = false;
      solid.userData.zoneId = cap.userData.zoneId = z.id;
      root.add(solid, cap, limit, halo);
      group.add(root);

      const label = document.createElement('div');
      const name = document.createElement('b');
      const value = document.createElement('span');
      name.textContent = z.name ?? z.id;
      label.append(name, value);
      labelLayer.append(label);
      return { id: z.id, zone: z, root, solid, cap, halo, label, value, h50: 0.001, h90: 0.001, t50: 0.001, t90: 0.001, color: new THREE.Color(NEUTRAL), flag: 'na' };
    });
  }

  // New twin object (initial load, what-if, reset). Rebuilds only if the zone set itself changed.
  function setData(zones) {
    const sig = zones.map((z) => `${z.id}:${z.design_peak_mw}:${z.lat}:${z.lon}`).join('|');
    if (sig !== signature) {
      build(zones);
      signature = sig;
    }
    cols.forEach((c, i) => { c.zone = zones[i]; });
    setHour(hour);
    select(selectedId);
  }

  function setHour(idx) {
    hour = idx;
    for (const c of cols) {
      const h = c.zone.hours?.[idx];
      const peak = c.zone.design_peak_mw;
      const ok = !!h && isNum(h.q50) && isNum(peak) && peak > 0;
      c.t50 = ok ? Math.max(0.001, (h.q50 / peak) * H) : 0.001;
      c.t90 = ok && isNum(h.q90) ? Math.max(c.t50, (h.q90 / peak) * H) : c.t50;
      c.flag = ok && Object.hasOwn(COLORS, h.flag) ? h.flag : 'na';
      c.color.set(COLORS[c.flag] ?? NEUTRAL);
      c.value.textContent = ok ? `${fmtMW(h.q50)} MW` : 'n/a';
      c.label.className = `zone-label ${c.flag}${c.id === selectedId ? ' selected' : ''}`;
    }
  }

  function select(id) {
    selectedId = id;
    for (const c of cols) {
      c.halo.visible = c.id === id;
      c.label.classList.toggle('selected', c.id === id);
    }
  }

  // Click (not drag) on a column selects its zone.
  const ray = new THREE.Raycaster();
  const ptr = new THREE.Vector2();
  let down = null;
  const pick = (e) => {
    const rect = canvas.getBoundingClientRect();
    ptr.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
    ray.setFromCamera(ptr, camera);
    const hit = ray.intersectObjects(cols.flatMap((c) => [c.solid, c.cap]), false)[0];
    return hit ? hit.object.userData.zoneId : null;
  };
  canvas.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; });
  canvas.addEventListener('pointerup', (e) => {
    const moved = down ? Math.hypot(e.clientX - down[0], e.clientY - down[1]) : Infinity;
    down = null;
    const id = moved < 5 ? pick(e) : null;
    if (id) onSelect(id);
  });
  canvas.addEventListener('pointermove', (e) => {
    if (!e.buttons) canvas.style.cursor = pick(e) ? 'pointer' : 'grab';
  });

  let width = 0, height = 0;
  function resize() {
    width = container.clientWidth;
    height = container.clientHeight;
    if (!width || !height) return;
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    renderer.render(scene, camera); // resizing clears the canvas; redraw now instead of waiting for the next frame
  }
  new ResizeObserver(resize).observe(container);
  resize();

  const v = new THREE.Vector3();
  function frame() {
    requestAnimationFrame(frame);
    controls.update();
    for (const c of cols) {
      c.h50 += (c.t50 - c.h50) * EASE;
      c.h90 += (c.t90 - c.h90) * EASE;
      c.solid.scale.y = c.h50; // solid part: q50 / design peak
      c.cap.position.y = c.h50; // translucent part: q50 up to q90
      c.cap.scale.y = Math.max(0.001, c.h90 - c.h50);
      c.solid.material.color.lerp(c.color, EASE);
      c.cap.material.color.copy(c.solid.material.color);
      c.solid.material.emissive.copy(c.solid.material.color).multiplyScalar(c.id === selectedId ? 0.35 : 0);
    }
    renderer.render(scene, camera);
    // CSS labels follow the columns; they sit just above the design-peak ring (or the q90 top).
    for (const c of cols) {
      v.set(c.root.position.x, Math.max(H, c.h90) + 0.3, c.root.position.z).project(camera);
      const visible = v.z > -1 && v.z < 1;
      c.label.style.display = visible ? '' : 'none';
      if (visible) c.label.style.transform = `translate(${((v.x + 1) / 2) * width}px, ${((1 - v.y) / 2) * height}px) translate(-50%, -100%)`;
    }
  }
  frame();

  return { setData, setHour, select };
}
