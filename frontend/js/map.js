// 高德 JS API 2.0 封装：编号标记、分方式路线、选中联动。
import { api } from './api.js';

export const MODE_COLORS = {
  walking: '#009c81', transit: '#2166ff', driving: '#1F3FA8', railway: '#13211B', ferry: '#1F3FA8',
};

let loader;
function loadAMap() {
  loader ??= (async () => {
    const cfg = await api.config();
    if (!cfg.amap_js_key) throw new Error('未配置高德 JS Key，地图不可用');
    window._AMapSecurityConfig = cfg.amap_proxy ? { serviceHost: new URL('../_AMapService',document.baseURI).href } : { securityJsCode: cfg.amap_js_security };
    await new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(cfg.amap_js_key)}`;
      s.onload = resolve;
      s.onerror = () => reject(new Error('高德地图加载失败，请检查网络'));
      document.head.append(s);
    });
    return window.AMap;
  })().catch((e) => { loader = undefined; throw e; });
  return loader;
}

const validPoint = (p) => Array.isArray(p) && Number.isFinite(p[0]) && Number.isFinite(p[1]);

// stops: [{id, no, name, lng, lat}]，legs: [{mode, polyline, source}]
export async function createMap(el, { onSelect } = {}) {
  const AMap = await loadAMap();
  const map = new AMap.Map(el, { zoom: 12, viewMode: '2D', mapStyle: 'amap://styles/whitesmoke' });
  let dot = null;
  let markers = new Map();
  let all = [];

  return {
    setDot(lnglat) {
      if (!lnglat) {
        if (dot) map.remove(dot);
        dot = null;
      } else if (dot) {
        dot.setPosition(lnglat);
      } else {
        dot = new AMap.Marker({ position: lnglat, anchor: 'center', zIndex: 999,
          content: '<div class="playback-dot"></div>' });
        map.add(dot);
      }
    },
    render(stops, legs) {
      map.clearMap();
      markers = new Map();
      all = [];
      const overlays = [];
      for (const leg of legs) {
        const path = (leg?.polyline ?? []).filter(validPoint);
        if (path.length < 2) continue;
        overlays.push(new AMap.Polyline({
          path,
          strokeColor: MODE_COLORS[leg.mode] ?? '#777',
           strokeWeight: leg.mode === 'walking' ? 2 : leg.mode === 'railway' ? 4 : 5,
          strokeOpacity: 0.85,
           strokeStyle: leg.source === 'estimate' || leg.schematic || leg.mode === 'railway' ? 'dashed' : 'solid',
          lineJoin: 'round',
          lineCap: 'round',
        }));
      }
      const byPosition = new Map(); // 起终点常是同一处，合并成一个标记，如 1·5
      for (const s of stops) {
        if (!validPoint([s.lng, s.lat])) continue;
        const spot = `${s.lng},${s.lat}`;
        const same = byPosition.get(spot);
        if (same) {
          same.pin.textContent += `·${s.no}`;
          same.pin.classList.add('is-wide');
          if (!markers.has(s.id)) markers.set(s.id, same);
          continue;
        }
        const pin = document.createElement('button');
        pin.type = 'button';
        pin.className = 'pin';
        pin.textContent = s.no;
        pin.title = s.name;
        pin.setAttribute('aria-label', s.name);
        const marker = new AMap.Marker({ position: [s.lng, s.lat], content: pin, anchor: 'center' });
        marker.on('click', () => onSelect?.(s.id));
        const entry = { marker, pin };
        byPosition.set(spot, entry);
        if (!markers.has(s.id)) markers.set(s.id, entry);
        all.push(entry);
        overlays.push(marker);
      }
      map.add(overlays);
      if (overlays.length) map.setFitView(overlays, true, [84, 48, 48, 48]);
    },
    select(id, fly = true) {
      const target = markers.get(id);
      for (const entry of all) {
        const { marker, pin } = entry;
        const on = entry === target;
        pin.classList.toggle('is-active', on);
        marker.setzIndex(on ? 200 : 100);
        if (on && fly) map.setZoomAndCenter(Math.max(map.getZoom(), 15), marker.getPosition(), false, 250);
      }
    },
    destroy: () => map.destroy(),
  };
}

// 拍照指南里的小地图：地点一个点，有独立坐标的机位各一个点并连线。
export async function createSpotMap(el, place, spots) {
  if (!validPoint([place.lng, place.lat])) throw new Error('这个地点没有坐标');
  const AMap = await loadAMap();
  const origin = [place.lng, place.lat];
  const map = new AMap.Map(el, { zoom: 16, center: origin, viewMode: '2D', mapStyle: 'amap://styles/whitesmoke' });
  const pin = (text, title, cls = '') => {
    const node = document.createElement('span');
    node.className = `pin ${cls}`;
    node.textContent = text;
    node.title = title;
    return node;
  };
  const overlays = [new AMap.Marker({ position: origin, content: pin('地点', place.name, 'is-wide'), anchor: 'center' })];
  for (const s of spots) {
    overlays.push(
      new AMap.Polyline({ path: [s.lnglat, origin], strokeColor: '#0F5257', strokeWeight: 3, strokeStyle: 'dashed' }),
      new AMap.Marker({ position: s.lnglat, content: pin(s.no, s.name), anchor: 'center' }));
  }
  map.add(overlays);
  if (spots.length) map.setFitView(overlays, true, [40, 40, 40, 40]);
  return { destroy: () => map.destroy() };
}
