// Solar plant map. Plant rows come from GET /api/solar; the basemap is Mapbox.
const $ = (id) => document.getElementById(id);

const state = {
  plants: [],
  zones: [],
  notes: [],
  source: '',
  scope: 'texas',
  showZones: true,
  map: null,
};

function el(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === 'text') node.textContent = v;
    else if (k === 'class') node.className = v;
    else node.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false && kid !== '') node.append(kid);
  return node;
}

function showError(message) {
  const box = $('solar-error');
  box.hidden = !message;
  box.textContent = message || '';
}

function fmtMW(value) {
  if (!Number.isFinite(value)) return '-';
  if (Math.abs(value) >= 1000) return `${(value / 1000).toFixed(1)} GW`;
  return `${value.toFixed(0)} MW`;
}

function inScope(plant) {
  return state.scope === 'us' || plant.texas;
}

function visiblePlants() {
  return state.plants.filter(inScope);
}

function siteKey(plant) {
  return `${plant.lat.toFixed(2)},${plant.lon.toFixed(2)}`;
}

function plantFeature(plant) {
  return {
    type: 'Feature',
    geometry: { type: 'Point', coordinates: [plant.lon, plant.lat] },
    properties: {
      id: plant.id,
      subset: plant.subset,
      state: plant.state,
      capacity_mw: plant.capacity_mw,
      mean_power_mw: plant.mean_power_mw,
      peak_power_mw: plant.peak_power_mw,
      texas: plant.texas ? 1 : 0,
    },
  };
}

function renderStats() {
  const plants = visiblePlants();
  const sites = new Set(plants.map(siteKey));
  const capacity = plants.reduce((sum, plant) => sum + plant.capacity_mw, 0);
  const meanPower = plants.reduce((sum, plant) => sum + plant.mean_power_mw, 0);
  $('n-plants').textContent = plants.length.toLocaleString();
  $('n-sites').textContent = sites.size.toLocaleString();
  $('n-cap').textContent = fmtMW(capacity);
  $('n-cf').textContent = capacity > 0 ? `${((100 * meanPower) / capacity).toFixed(1)}%` : '-';

  const byState = new Map();
  for (const plant of plants) {
    const row = byState.get(plant.state) || { state: plant.state, plants: 0, capacity: 0 };
    row.plants += 1;
    row.capacity += plant.capacity_mw;
    byState.set(plant.state, row);
  }
  const top = [...byState.values()].sort((a, b) => b.capacity - a.capacity).slice(0, 8);
  const list = $('state-list');
  list.replaceChildren();
  for (const row of top) {
    list.append(el('li', { text: `${row.state}: ${row.plants.toLocaleString()} plants, ${fmtMW(row.capacity)}` }));
  }
  if (!top.length) list.append(el('li', { text: 'No plants in this view.' }));
}

function renderNotes() {
  const list = $('note-list');
  list.replaceChildren(...state.notes.map((note) => el('li', { text: note })));
  $('solar-source').textContent = state.source;
}

function geojson(plants) {
  return { type: 'FeatureCollection', features: plants.map(plantFeature) };
}

function zoneGeojson() {
  const zones = state.showZones ? state.zones : [];
  return {
    type: 'FeatureCollection',
    features: zones.map((zone) => ({
      type: 'Feature',
      geometry: { type: 'Point', coordinates: [zone.lon, zone.lat] },
      properties: { id: zone.id, name: zone.name },
    })),
  };
}

function fitView() {
  if (!state.map) return;
  const bounds = new mapboxgl.LngLatBounds();
  let any = false;
  for (const plant of visiblePlants()) {
    bounds.extend([plant.lon, plant.lat]);
    any = true;
  }
  if (state.showZones && state.scope === 'texas') {
    for (const zone of state.zones) {
      bounds.extend([zone.lon, zone.lat]);
      any = true;
    }
  }
  if (!any) return;
  state.map.fitBounds(bounds, { padding: 64, maxZoom: state.scope === 'texas' ? 5.6 : 4, duration: 0 });
  state.map.resize();
}

function refreshMap() {
  renderStats();
  if (!state.map || !state.map.getSource('plants')) return;
  state.map.getSource('plants').setData(geojson(visiblePlants()));
  state.map.getSource('zones').setData(zoneGeojson());
  fitView();
}

function popupNode(properties) {
  const capacity = Number(properties.capacity_mw);
  const mean = Number(properties.mean_power_mw);
  const factor = capacity > 0 ? `${((100 * mean) / capacity).toFixed(1)}%` : '-';
  return el(
    'div',
    {},
    el('b', { text: `Plant ${properties.id}` }),
    el('div', { text: `${properties.state} · ${properties.subset}` }),
    el('div', { text: `Capacity ${capacity.toFixed(1)} MW` }),
    el('div', { text: `2006 mean ${mean.toFixed(1)} MW, peak ${Number(properties.peak_power_mw).toFixed(1)} MW` }),
    el('div', { text: `Capacity factor ${factor}` }),
  );
}

function zonePopup(properties) {
  return el(
    'div',
    {},
    el('b', { text: properties.name }),
    el('div', { text: properties.id }),
    el('div', { text: 'Representative city for this ERCOT weather zone. Not a substation.' }),
  );
}

function bindMap() {
  const map = state.map;
  map.addSource('plants', { type: 'geojson', data: geojson([]), cluster: true, clusterRadius: 42, clusterMaxZoom: 9 });
  map.addSource('zones', { type: 'geojson', data: zoneGeojson() });

  map.addLayer({
    id: 'clusters',
    type: 'circle',
    source: 'plants',
    filter: ['has', 'point_count'],
    paint: {
      'circle-color': '#334155',
      'circle-radius': ['step', ['get', 'point_count'], 14, 20, 18, 100, 24],
      'circle-stroke-width': 1,
      'circle-stroke-color': '#94a3b8',
    },
  });
  map.addLayer({
    id: 'cluster-count',
    type: 'symbol',
    source: 'plants',
    filter: ['has', 'point_count'],
    layout: { 'text-field': ['get', 'point_count_abbreviated'], 'text-size': 11 },
    paint: { 'text-color': '#e2e8f0' },
  });
  map.addLayer({
    id: 'plants',
    type: 'circle',
    source: 'plants',
    filter: ['!', ['has', 'point_count']],
    paint: {
      'circle-color': ['case', ['==', ['get', 'texas'], 1], '#f59e0b', '#60a5fa'],
      'circle-radius': ['interpolate', ['linear'], ['get', 'capacity_mw'], 0, 4, 40, 7, 120, 12, 250, 16],
      'circle-stroke-width': 1,
      'circle-stroke-color': '#0b1016',
      'circle-opacity': 0.9,
    },
  });
  map.addLayer({
    id: 'zones',
    type: 'circle',
    source: 'zones',
    paint: {
      'circle-radius': 6,
      'circle-color': '#2dd4bf',
      'circle-stroke-width': 2,
      'circle-stroke-color': '#042f2e',
    },
  });
  map.addLayer({
    id: 'zone-labels',
    type: 'symbol',
    source: 'zones',
    layout: { 'text-field': ['get', 'name'], 'text-size': 11, 'text-offset': [0, 1.1], 'text-anchor': 'top' },
    paint: { 'text-color': '#99f6e4', 'text-halo-color': '#0b1016', 'text-halo-width': 1 },
  });

  const popup = new mapboxgl.Popup({ closeButton: false, maxWidth: '240px' });
  map.on('click', 'plants', (event) => {
    const feature = event.features && event.features[0];
    if (!feature) return;
    popup.setLngLat(feature.geometry.coordinates).setDOMContent(popupNode(feature.properties)).addTo(map);
  });
  map.on('click', 'zones', (event) => {
    const feature = event.features && event.features[0];
    if (!feature) return;
    popup.setLngLat(feature.geometry.coordinates).setDOMContent(zonePopup(feature.properties)).addTo(map);
  });
  map.on('click', 'clusters', (event) => {
    const feature = event.features && event.features[0];
    if (!feature) return;
    const clusterId = feature.properties.cluster_id;
    map.getSource('plants').getClusterExpansionZoom(clusterId, (err, zoom) => {
      if (err) return;
      map.easeTo({ center: feature.geometry.coordinates, zoom });
    });
  });
  for (const layer of ['plants', 'clusters', 'zones']) {
    map.on('mouseenter', layer, () => { map.getCanvas().style.cursor = 'pointer'; });
    map.on('mouseleave', layer, () => { map.getCanvas().style.cursor = ''; });
  }
  refreshMap();
}

function setScope(scope) {
  state.scope = scope;
  $('view-texas').classList.toggle('active', scope === 'texas');
  $('view-us').classList.toggle('active', scope === 'us');
  refreshMap();
}

async function main() {
  $('view-texas').addEventListener('click', () => setScope('texas'));
  $('view-us').addEventListener('click', () => setScope('us'));
  $('show-zones').addEventListener('change', (event) => {
    state.showZones = event.target.checked;
    refreshMap();
  });

  let payload;
  try {
    const response = await fetch('/api/solar');
    if (!response.ok) throw new Error(`Solar data request failed (${response.status})`);
    payload = await response.json();
  } catch (err) {
    $('solar-status').textContent = 'Could not load solar plants.';
    showError(err.message || String(err));
    return;
  }

  state.plants = payload.plants || [];
  state.zones = payload.zones || [];
  state.notes = payload.notes || [];
  state.source = payload.source || '';
  $('solar-status').textContent = `${state.plants.length.toLocaleString()} plants loaded. Circles cluster as you zoom out.`;
  renderNotes();
  renderStats();

  if (typeof mapboxgl === 'undefined') {
    showError('Mapbox GL failed to load.');
    return;
  }
  if (!payload.mapbox_token) {
    showError('Set MAPBOX_ACCESS_TOKEN in .env and restart the server to show the basemap.');
    return;
  }
  mapboxgl.accessToken = payload.mapbox_token;
  state.map = new mapboxgl.Map({
    container: 'map',
    style: 'mapbox://styles/mapbox/dark-v11',
    projection: 'mercator',
    center: [-99.9, 31.5],
    zoom: 5,
    attributionControl: true,
  });
  state.map.addControl(new mapboxgl.NavigationControl(), 'top-right');
  state.map.on('load', () => {
    state.map.resize();
    bindMap();
  });
  state.map.on('error', (event) => {
    const message = event.error && event.error.message;
    if (message) showError(message);
  });
}

main();
