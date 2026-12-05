// 3D scene: a Texas slab with one gauge per zone. A gauge is a glass tube as tall as the zone's
// design peak; the solid fill is the median forecast (q50) and the translucent part above it reaches
// the q90. Anything that rises past the rim of the tube is above the zone's record load.
// Objects are built once per zone set; changing the hour only moves targets, and the render loop
// eases everything towards them. The sun follows the hour of day of the selected forecast hour.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { fmtMW, isNum } from './util.js';

// Rough Texas outline as [lat, lon], clockwise from the north-west corner of the panhandle. Only a fallback.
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
const BACKDROP = 0x0a0e14; // same as --bg in style.css
const EASE = 0.22;
const LIGHT_EASE = 0.06;
const SLAB_DEPTH = 0.15, SLAB_BEVEL = 0.03;
const SLAB_COLOR = 0x27405a, OUTSIDE_COLOR = 0x17222d;
const TINT = { ok: 0.08, warn: 0.2, blocked: 0.3 }; // how far a zone tile leans towards its status colour
const GROUND_Y = -(SLAB_DEPTH + 2 * SLAB_BEVEL);
const WHITE = new THREE.Color(0xffffff);
const project = (lat, lon) => ({ x: (lon - LON0) * KX, z: -(lat - LAT0) }); // north is -z, east is +x

// Soft round texture for the status glow on the ground under each gauge.
function glowTexture() {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 128;
  const ctx = canvas.getContext('2d');
  const gradient = ctx.createRadialGradient(64, 64, 0, 64, 64, 64);
  gradient.addColorStop(0, 'rgba(255,255,255,0.9)');
  gradient.addColorStop(0.35, 'rgba(255,255,255,0.32)');
  gradient.addColorStop(1, 'rgba(255,255,255,0)');
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, 128, 128);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

function circleLine(radius, material) {
  const points = [];
  for (let i = 0; i < 64; i++) {
    const a = (i / 64) * Math.PI * 2;
    points.push(new THREE.Vector3(Math.cos(a) * radius, 0, Math.sin(a) * radius));
  }
  return new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(points), material);
}

export function createScene(container, labelLayer, onSelect) {
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  const canvas = renderer.domElement;
  container.prepend(canvas);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(BACKDROP);
  scene.fog = new THREE.Fog(BACKDROP, 24, 55);
  const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 200);
  camera.position.set(0.6, 9.2, 11.8);
  const controls = new OrbitControls(camera, canvas);
  controls.target.set(0, 0.9, 0);
  controls.enableDamping = true;
  controls.minDistance = 4;
  controls.maxDistance = 40;
  controls.maxPolarAngle = Math.PI / 2 - 0.05;
  // A slow orbit until the operator first touches the scene.
  controls.autoRotate = true;
  controls.autoRotateSpeed = 0.35;
  let fly = null; // camera move towards a selected gauge: { target, dist }
  const stopOrbit = () => { controls.autoRotate = false; fly = null; };
  canvas.addEventListener('pointerdown', stopOrbit);
  canvas.addEventListener('wheel', stopOrbit, { passive: true });

  // Light: sky light plus one sun that casts soft shadows. `light` holds the targets for the hour.
  const hemi = new THREE.HemisphereLight(0xcfe3ff, BACKDROP, 1.0);
  scene.add(hemi);
  const sun = new THREE.DirectionalLight(0xffffff, 2.2);
  sun.position.set(6, 12, 8);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.camera.left = sun.shadow.camera.bottom = -10;
  sun.shadow.camera.right = sun.shadow.camera.top = 10;
  sun.shadow.camera.near = 1;
  sun.shadow.camera.far = 70;
  sun.shadow.bias = -0.0004;
  sun.shadow.normalBias = 0.02;
  sun.shadow.radius = 5;
  scene.add(sun, sun.target);
  const light = { position: sun.position.clone(), sun: 2.2, sky: 1.0, color: new THREE.Color(0xffffff) };

  // Sun for an hour of day (0-23, as written in the data). East is +x, the sun stays in the southern sky.
  function setSun(hourOfDay) {
    const t = (hourOfDay - 6.5) / 14;
    if (t > 0 && t < 1) {
      const s = Math.sin(Math.PI * t);
      const elevation = THREE.MathUtils.degToRad(12 + 55 * s);
      const reach = 22;
      light.position.set(
        Math.cos(Math.PI * t) * Math.cos(elevation) * reach,
        Math.sin(elevation) * reach,
        0.6 * Math.cos(elevation) * reach + 4,
      );
      light.sun = 1.7 + 0.9 * s;
      light.sky = 0.95 + 0.25 * s;
      light.color.set(0xffc58f).lerp(WHITE, Math.min(1, s * 1.4));
    } else {
      light.position.set(-5, 14, 7); // night: dim, cool light from above so the gauges stay readable
      light.sun = 0.7;
      light.sky = 0.72;
      light.color.set(0x9db8ff);
    }
  }

  // Ground, a faint 2-degree graticule, and the Texas slab whose top face sits at y = 0.
  const ground = new THREE.Mesh(new THREE.CircleGeometry(60, 64), new THREE.MeshStandardMaterial({ color: 0x0f1822, roughness: 1 }));
  ground.rotation.x = -Math.PI / 2;
  ground.position.y = GROUND_Y;
  ground.receiveShadow = true;
  scene.add(ground);
  const grid = [];
  const at = (lat, lon) => {
    const p = project(lat, lon);
    return new THREE.Vector3(p.x, GROUND_Y + 0.005, p.z);
  };
  for (let lon = -110; lon <= -90; lon += 2) grid.push(at(22, lon), at(40, lon));
  for (let lat = 22; lat <= 40; lat += 2) grid.push(at(lat, -110), at(lat, -90));
  scene.add(new THREE.LineSegments(
    new THREE.BufferGeometry().setFromPoints(grid),
    new THREE.LineBasicMaterial({ color: 0x6f93b5, transparent: true, opacity: 0.32 }),
  ));

  // The map. web/geo/texas_zones.json holds real county boundaries dissolved into the ERCOT weather
  // zones (see scripts/build_zone_geometry.py). Until it has loaded, or if it is missing, the rough
  // hand-drawn outline above is shown instead.
  const mapGroup = new THREE.Group();
  scene.add(mapGroup);
  const tiles = new Map(); // zone id -> { mesh, target colour }
  const edgeMaterial = new THREE.LineBasicMaterial({ color: 0xa9cde8 });
  const seamMaterial = new THREE.LineBasicMaterial({ color: 0x86aecb, transparent: true, opacity: 0.5 });

  function toShape(polygon) {
    const trace = (path, ring) => ring.forEach(([lon, lat], i) => {
      const p = project(lat, lon);
      if (i) path.lineTo(p.x, -p.z); else path.moveTo(p.x, -p.z);
    });
    const shape = new THREE.Shape();
    trace(shape, polygon.outer);
    for (const hole of polygon.holes ?? []) {
      const path = new THREE.Path();
      trace(path, hole);
      shape.holes.push(path);
    }
    return shape;
  }

  // A slab whose top face sits at y = -drop. The bevel is cut inwards, which leaves a fine groove between neighbours.
  function addTile(polygons, color, drop = 0) {
    const geometry = new THREE.ExtrudeGeometry(polygons.map(toShape), {
      depth: SLAB_DEPTH, bevelEnabled: true, bevelThickness: SLAB_BEVEL, bevelSize: SLAB_BEVEL, bevelOffset: -SLAB_BEVEL, bevelSegments: 2,
    });
    geometry.rotateX(-Math.PI / 2);
    geometry.translate(0, -(SLAB_DEPTH + SLAB_BEVEL) - drop, 0);
    const mesh = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ color, roughness: 0.78, metalness: 0.05 }));
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    mapGroup.add(mesh);
    return mesh;
  }

  function addEdges(polygons, material, y) {
    for (const polygon of polygons) {
      for (const ring of [polygon.outer, ...(polygon.holes ?? [])]) {
        const points = ring.map(([lon, lat]) => {
          const p = project(lat, lon);
          return new THREE.Vector3(p.x, y, p.z);
        });
        mapGroup.add(new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(points), material));
      }
    }
  }

  function buildMap(geo) {
    for (const child of [...mapGroup.children]) {
      mapGroup.remove(child);
      child.geometry?.dispose();
      if (child.isMesh) child.material.dispose();
    }
    tiles.clear();
    const zoneIds = Object.keys(geo.zones ?? {});
    if (zoneIds.length) {
      if (geo.outside?.length) addTile(geo.outside, OUTSIDE_COLOR, 0.05); // parts of Texas that are not in ERCOT
      for (const id of zoneIds) {
        const mesh = addTile(geo.zones[id].polygons, SLAB_COLOR);
        mesh.userData.zoneId = id;
        tiles.set(id, { mesh, target: new THREE.Color(SLAB_COLOR) });
        addEdges(geo.zones[id].polygons, seamMaterial, 0.01);
      }
    } else {
      addTile(geo.outline, SLAB_COLOR);
    }
    addEdges(geo.outline, edgeMaterial, 0.014);
  }

  buildMap({ outline: [{ outer: TEXAS.map(([lat, lon]) => [lon, lat]), holes: [] }] });
  fetch(new URL('./geo/texas_zones.json', import.meta.url))
    .then((response) => (response.ok ? response.json() : Promise.reject(new Error(`HTTP ${response.status}`))))
    .then(buildMap)
    .catch((error) => console.warn('Zone boundaries not loaded, keeping the rough outline:', error.message));

  const glowMap = glowTexture();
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

      const unit = new THREE.CylinderGeometry(r, r, 1, 64);
      unit.translate(0, 0.5, 0); // base at y = 0, so scale.y is the height
      const solid = new THREE.Mesh(unit, new THREE.MeshPhysicalMaterial({
        color: NEUTRAL, roughness: 0.38, metalness: 0.05, clearcoat: 0.5, clearcoatRoughness: 0.3,
      }));
      solid.castShadow = true;
      const cap = new THREE.Mesh(unit, new THREE.MeshStandardMaterial({
        color: NEUTRAL, transparent: true, opacity: 0.36, roughness: 0.25, depthWrite: false,
      }));
      cap.renderOrder = 3;

      // Glass tube up to the design peak, with a bright rim.
      const tubeRadius = r * 1.1;
      const tubeGeometry = new THREE.CylinderGeometry(tubeRadius, tubeRadius, H, 64, 1, true);
      tubeGeometry.translate(0, H / 2, 0);
      const tube = new THREE.Mesh(tubeGeometry, new THREE.MeshBasicMaterial({
        color: 0xcfe0f0, transparent: true, opacity: 0.11, side: THREE.DoubleSide, depthWrite: false,
      }));
      tube.renderOrder = 2;
      const rim = new THREE.Mesh(new THREE.TorusGeometry(tubeRadius, 0.018, 8, 64), new THREE.MeshBasicMaterial({ color: 0xf1f5f9 }));
      rim.rotation.x = Math.PI / 2;
      rim.position.y = H; // design peak

      // Thin edges at the median and at the q90 so both levels read clearly from any angle.
      const midEdge = circleLine(r * 1.003, new THREE.LineBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.55 }));
      const topEdge = circleLine(r * 1.003, new THREE.LineBasicMaterial({ color: NEUTRAL, transparent: true, opacity: 0.95 }));
      midEdge.renderOrder = topEdge.renderOrder = 4;

      const glow = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({
        map: glowMap, color: NEUTRAL, transparent: true, opacity: 0.5, blending: THREE.AdditiveBlending, depthWrite: false,
      }));
      glow.rotation.x = -Math.PI / 2;
      glow.position.y = 0.014;
      glow.scale.setScalar(r * 6.5);
      glow.renderOrder = 1;

      const halo = new THREE.Mesh(new THREE.RingGeometry(r * 1.5, r * 1.5 + 0.07, 64), new THREE.MeshBasicMaterial({ color: 0xffffff, side: THREE.DoubleSide }));
      halo.rotation.x = -Math.PI / 2;
      halo.position.y = 0.02;
      halo.visible = false;

      solid.userData.zoneId = cap.userData.zoneId = tube.userData.zoneId = z.id;
      root.add(glow, solid, cap, tube, rim, midEdge, topEdge, halo);
      group.add(root);

      const label = document.createElement('div');
      const name = document.createElement('b');
      const value = document.createElement('span');
      name.textContent = z.name ?? z.id;
      label.append(name, value);
      labelLayer.append(label);
      return {
        id: z.id, zone: z, root, solid, cap, tube, glow, midEdge, topEdge, halo, label, value,
        h50: 0.001, h90: 0.001, t50: 0.001, t90: 0.001, color: new THREE.Color(NEUTRAL), flag: 'na', phase: Math.random() * 6,
      };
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
    const stamp = String(cols[0]?.zone.hours?.[idx]?.ts ?? '');
    const hourOfDay = Number(stamp.slice(11, 13));
    setSun(stamp.length >= 13 && Number.isFinite(hourOfDay) ? hourOfDay : 12);
  }

  // `focus` also turns the camera towards the gauge and moves in; any drag or scroll cancels the move.
  function select(id, focus = false) {
    selectedId = id;
    for (const c of cols) {
      c.halo.visible = c.id === id;
      c.label.classList.toggle('selected', c.id === id);
    }
    const c = focus && cols.find((col) => col.id === id);
    if (c) {
      controls.autoRotate = false;
      fly = { target: new THREE.Vector3(c.root.position.x * 0.75, 1.3, c.root.position.z * 0.75), dist: 11.5 };
    }
  }

  // Click (not drag) on a gauge or on a zone tile selects that zone.
  const ray = new THREE.Raycaster();
  const ptr = new THREE.Vector2();
  let down = null;
  const pick = (e) => {
    const rect = canvas.getBoundingClientRect();
    ptr.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
    ray.setFromCamera(ptr, camera);
    const targets = [...cols.flatMap((c) => [c.solid, c.cap, c.tube]), ...[...tiles.values()].map((t) => t.mesh)];
    const id = ray.intersectObjects(targets, false)[0]?.object.userData.zoneId;
    return cols.some((c) => c.id === id) ? id : null;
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
  const clock = new THREE.Clock();
  function frame() {
    requestAnimationFrame(frame);
    const time = clock.getElapsedTime();
    if (fly) {
      const offset = camera.position.clone().sub(controls.target), d = offset.length();
      controls.target.lerp(fly.target, 0.07);
      camera.position.copy(controls.target).add(offset.setLength(d + (fly.dist - d) * 0.07));
      if (controls.target.distanceTo(fly.target) < 0.01 && Math.abs(d - fly.dist) < 0.02) fly = null;
    }
    controls.update();
    sun.position.lerp(light.position, LIGHT_EASE);
    sun.color.lerp(light.color, LIGHT_EASE);
    sun.intensity += (light.sun - sun.intensity) * LIGHT_EASE;
    hemi.intensity += (light.sky - hemi.intensity) * LIGHT_EASE;
    for (const c of cols) {
      const selected = c.id === selectedId;
      c.h50 += (c.t50 - c.h50) * EASE;
      c.h90 += (c.t90 - c.h90) * EASE;
      c.solid.scale.y = c.h50; // solid part: q50 / design peak
      c.cap.position.y = c.h50; // translucent part: q50 up to q90
      c.cap.scale.y = Math.max(0.001, c.h90 - c.h50);
      c.midEdge.position.y = c.h50;
      c.topEdge.position.y = c.h90;
      const shade = c.solid.material.color.lerp(c.color, EASE);
      c.cap.material.color.copy(shade);
      c.topEdge.material.color.copy(shade);
      c.glow.material.color.copy(shade);
      c.solid.material.emissive.copy(shade).multiplyScalar(selected ? 0.42 : 0.18); // keeps the status colour readable at night
      c.cap.material.emissive.copy(shade).multiplyScalar(0.25);
      // Blocked zones pulse on the ground, so the state is not carried by colour alone.
      const pulse = c.flag === 'blocked' ? 0.62 + 0.28 * Math.sin(time * 3 + c.phase) : c.flag === 'warn' ? 0.5 : 0.34;
      c.glow.material.opacity += (pulse - c.glow.material.opacity) * 0.2;
      const tile = tiles.get(c.id);
      if (tile) { // the zone's own tile leans towards the status colour and lifts a little when selected
        tile.target.set(SLAB_COLOR).lerp(c.color, TINT[c.flag] ?? 0);
        if (selected) tile.target.lerp(WHITE, 0.12);
        tile.mesh.material.color.lerp(tile.target, 0.12);
        tile.mesh.position.y += ((selected ? 0.06 : 0) - tile.mesh.position.y) * 0.15;
        c.root.position.y = tile.mesh.position.y;
      }
    }
    renderer.render(scene, camera);
    // CSS labels follow the gauges; they sit just above the rim (or the q90 top).
    for (const c of cols) {
      v.set(c.root.position.x, Math.max(H, c.h90) + 0.3, c.root.position.z).project(camera);
      const visible = v.z > -1 && v.z < 1;
      c.label.style.display = visible ? '' : 'none';
      if (!visible) continue;
      // The selected label carries the zone card: keep the whole card inside the scene.
      const sel = c.id === selectedId, lw = sel ? c.label.offsetWidth : 0, lh = sel ? c.label.offsetHeight : 0;
      const x = sel ? Math.min(Math.max(((v.x + 1) / 2) * width, lw / 2 + 8), width - lw / 2 - 8) : ((v.x + 1) / 2) * width;
      const y = Math.max(((1 - v.y) / 2) * height, lh + (sel ? 60 : 8)); // the card stays clear of the legend
      c.label.style.transform = `translate(${x}px, ${y}px) translate(-50%, -100%)`;
    }
  }
  frame();

  return { setData, setHour, select };
}
