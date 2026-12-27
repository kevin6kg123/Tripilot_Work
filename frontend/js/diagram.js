// Lightweight time-distance diagram shared by the home page and trip workspace.
import { placeOf, itemName } from './plan.js';

const NS = 'http://www.w3.org/2000/svg';
const minutes = (value) => {
  const text = String(value ?? '');
  const match = text.match(/(?:T|^)(\d{2}):(\d{2})/);
  return match ? Number(match[1]) * 60 + Number(match[2]) : NaN;
};
const svg = (name, attrs = {}) => {
  const node = document.createElementNS(NS, name);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
};

export function renderDiagram(el, plan, opts = {}) {
  const day = plan.days?.[opts.day ?? 0];
  const items = opts.items ?? day?.items ?? [];
  const date = day?.date ?? items[0]?.start.slice(0, 10);
  const time = value => minutes(value) + (value?.includes('T') && value.slice(0, 10) > date ? 1440 : 0);
  const key = it => it.place_id ?? itemName(plan, it);
  const unique = [...new Map(items.map(it => [key(it), it])).values()];
  const width = el.clientWidth || 900;
  const height = Math.max(240, 48 + (unique.length - 1) * 21);
  const left = width < 600 ? 90 : 150, right = 22, top = 32, bottom = 16;
  const times = items.flatMap((it) => [time(it.start), time(it.end)]).filter(Number.isFinite);
  if (!times.length) { el.replaceChildren(); return null; }
  const deadline = plan.request?.latest_home;
  const latest = deadline?.startsWith(date) && day === plan.days.at(-1) ? minutes(deadline) : NaN;
  const start = Math.floor(Math.min(...times) / 60) * 60;
  const end = Math.ceil(Math.max(...times, Number.isFinite(latest) ? latest : 0, start + 60) / 60) * 60;
  const span = Math.max(60, end - start);
  const x = (t) => left + (t - start) / span * (width - left - right);
  const root = svg('svg', { viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': '行程时间与地点运行图' });
  root.style.height = `${height}px`;
  const stamp = t => new Date(Date.parse(`${date}T00:00Z`) + t * 60000).toISOString().slice(0, 16);
  Object.assign(root.dataset, { t0: stamp(start), t1: stamp(end), x0: left, x1: width - right, y0: 16, y1: height - 6 });
  const step = 60 * Math.ceil(42 / (x(start + 60) - left));
  for (let t = Math.ceil(start / 15) * 15; t <= end; t += 15) {
    const major = t % 60 === 0;
    root.append(svg('line', { x1: x(t), x2: x(t), y1: 12, y2: height - 16, class: major ? 'diagram-hour' : 'diagram-grid' }));
    if ((t - start) % step === 0) {
      const label = svg('text', { x: x(t), y: 12, 'text-anchor': 'middle', class: 'diagram-time' });
      label.textContent = `${String(Math.floor(t / 60) % 24).padStart(2, '0')}:00`;
      root.append(label);
    }
  }
  if (Number.isFinite(latest)) root.append(svg('line', { x1: x(latest), x2: x(latest), y1: 16, y2: height - 14, class: 'diagram-deadline' }));
  const home = placeOf(plan, items.find(it => it.kind === 'home')) ?? plan.request?.home ?? plan.request?.origin;
  const distanceFromHome = (item) => {
    const place = placeOf(plan, item);
    if (!place || !Number.isFinite(home?.lng) || !Number.isFinite(home?.lat)
      || !Number.isFinite(place.lng) || !Number.isFinite(place.lat)) return 0;
    const rad = (deg) => deg * Math.PI / 180;
    const dLat = rad(place.lat - home.lat), dLng = rad(place.lng - home.lng);
    const a = Math.sin(dLat / 2) ** 2 + Math.cos(rad(home.lat)) * Math.cos(rad(place.lat)) * Math.sin(dLng / 2) ** 2;
    return 6371 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  };
  const rank = it => it.kind === 'home' ? -1 : distanceFromHome(it);
  unique.sort((a, b) => rank(a) - rank(b));
  const levels = new Map();
  el.replaceChildren(root);
  unique.forEach((item, i) => {
    const y = height - bottom - i * (height - top - bottom) / Math.max(1, unique.length - 1);
    levels.set(key(item), y);
    const name = itemName(plan, item);
    const label = svg('text', { x: left - 10, y: y + 4, 'text-anchor': 'end', class: 'diagram-place', title: name });
    label.textContent = name;
    root.append(label, svg('line', { x1: left, x2: width - right, y1: y, y2: y, class: 'diagram-grid' }));
    const chars = Array.from(name);
    while (chars.length && label.getComputedTextLength() > left - 18) {
      chars.pop(); label.textContent = chars.join('') + '…';
    }
    const title = svg('title'); title.textContent = name; label.append(title);
  });
  const rows = items.map(item => ({ item, y: levels.get(key(item)), x: x(time(item.start)), endX: x(time(item.end)) }));
  rows.forEach((point, i) => {
    const next = rows[i + 1];
    if (!next) return;
    point.route = svg('line', { x1: point.endX, y1: point.y, x2: next.x, y2: next.y, class: `diagram-route${next.item.leg?.source === 'estimate' || next.item.leg?.schematic ? ' is-estimate' : ''}` });
    root.append(point.route);
  });
  rows.forEach(row => {
    const { x: sx, endX, y: rowY, item } = row;
    row.stop = svg('line', { x1: sx, x2: endX, y1: rowY, y2: rowY, class: `diagram-stop${item.kind === 'home' ? ' is-home' : ''}`, 'data-item': item.id });
    row.point = svg('circle', { cx: sx, cy: rowY, r: 3, class: 'diagram-point' });
    root.append(row.stop, row.point);
    if (opts.draggable && item.kind !== 'home' && !item.locked && ['visit', 'meal'].includes(item.kind)) {
      const handle = svg('circle', { cx: endX, cy: rowY, r: 9, class: 'diagram-handle', tabindex: 0, role: 'slider', 'aria-label': `调整${itemName(plan, item)}停留时间`, 'data-item': item.id });
      const min = Math.max(-120, -Math.max(0, Math.floor((time(item.end) - time(item.start) - 15) / 15)) * 15);
      handle.setAttribute('aria-valuemin',min);
      handle.setAttribute('aria-valuemax',180);
      handle.setAttribute('aria-valuenow',0);
      handle.addEventListener('keydown',event=>{
        const delta = {ArrowLeft:-15,ArrowDown:-15,ArrowRight:15,ArrowUp:15}[event.key];
        if (!delta) return;
        event.preventDefault();
        opts.onPreview?.(item.id,Math.max(min, Math.min(180,(row.delta||0)+delta)));
      });
      handle.addEventListener('pointerdown', (event) => {
        event.preventDefault(); handle.setPointerCapture(event.pointerId);
        const scale = root.getScreenCTM().a * (width - left - right) / span;
        const initial = row.delta || 0;

        const move = e => {
          const delta = initial + Math.round((e.clientX - event.clientX) / scale / 15) * 15;
          opts.onPreview?.(item.id, Math.max(min, Math.min(180, delta)));
        };
        handle.addEventListener('pointermove', move);
        handle.addEventListener('lostpointercapture', () => handle.removeEventListener('pointermove', move), { once: true });
      });
      row.handle = handle; root.append(handle);
    }
  });
  root.preview = deltas => {
    let shift = 0;
    for (const row of rows) {
      row.stop.setAttribute('x1', row.x + shift);
      row.point.setAttribute('cx', row.x + shift);
      row.delta = deltas[row.item.id] ?? 0;
      shift += row.delta * (width - left - right) / span;
      row.stop.setAttribute('x2', row.endX + shift);
      row.stop.classList.toggle('is-preview', !!row.delta || shift !== 0);
      row.handle?.setAttribute('cx', row.endX + shift);
      row.handle?.setAttribute('aria-valuenow',row.delta);
      row.route?.setAttribute('transform', `translate(${shift} 0)`);
      row.route?.classList.toggle('is-preview', shift !== 0);
    }
  };
  return root;
}

export function diagramPreview(el, plan, deltaByItem = {}) {
  el.querySelector('svg')?.preview(deltaByItem);
}
