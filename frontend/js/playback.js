// 一日走车：时刻线扫过运行图，地图圆点沿路线前进。位置全部由计划时刻推算，不是定位。
import { h } from './util.js';
import { itemName } from './plan.js';

const NS = 'http://www.w3.org/2000/svg';
export function s(tag, attrs, ...children) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs ?? {})) if (v != null && v !== false) el.setAttribute(k, v);
  el.append(...children.flat(Infinity).filter((c) => c != null && c !== false));
  return el;
}

export const minuteOf = (date, t) => (new Date(t) - new Date(`${date}T00:00`)) / 60000;
export const clock = (m) => {
  const v = ((Math.floor(m) % 1440) + 1440) % 1440;
  return `${String(Math.floor(v / 60)).padStart(2, '0')}:${String(v % 60).padStart(2, '0')}`;
};

// 把一天拆成首尾相接的段：move 赶路，ride 乘车票，stay 停留或等候。时间是当天零点起的分钟数。
export function dayTrack(plan, day) {
  const segs = [];
  let prev = null;
  for (const it of day.items ?? []) {
    if (it.status === 'skipped') continue;
    const start = minuteOf(day.date, it.start);
    const end = minuteOf(day.date, it.end);
    if (!Number.isFinite(start) || !Number.isFinite(end)) continue;
    const rideFrom = it.from_place_id ?? it.ticket?.from_place_id;
    const rideTo = it.to_place_id ?? it.ticket?.to_place_id;
    const ride = it.kind === 'ticket' && plan.places?.[rideFrom] && plan.places?.[rideTo];
    const place = ride ? rideFrom : it.place_id ?? prev?.place;
    if (!place) continue;
    if (prev) {
      const arrive = Number.isFinite(it.leg?.minutes) ? prev.t + it.leg.minutes : start;
      const t1 = Math.max(prev.t, Math.min(arrive, start));
      if (it.leg || place !== prev.place) {
        segs.push({ type: 'move', t0: prev.t, t1, from: prev.place, to: place, leg: it.leg, item: it, late: arrive > start + 1 });
      }
      if (start > t1) segs.push({ type: 'stay', wait: true, t0: t1, t1: start, from: place, to: place, item: it });
    }
    if (ride) segs.push({ type: 'ride', t0: start, t1: end, from: rideFrom, to: rideTo, item: it });
    else if (end > start) segs.push({ type: 'stay', t0: start, t1: end, from: place, to: place, item: it });
    prev = { t: end, place: ride ? rideTo : place };
  }
  return segs;
}

const point = (p) => (Number.isFinite(p?.lng) && Number.isFinite(p?.lat) ? [p.lng, p.lat] : null);

function along(path, k) {
  const sizes = path.slice(1).map((p, i) => Math.hypot(p[0] - path[i][0], p[1] - path[i][1]));
  let rest = sizes.reduce((a, b) => a + b, 0) * k;
  for (let i = 0; i < sizes.length; i += 1) {
    if (rest <= sizes[i] && sizes[i] > 0) {
      const f = rest / sizes[i];
      return [path[i][0] + (path[i + 1][0] - path[i][0]) * f, path[i][1] + (path[i + 1][1] - path[i][1]) * f];
    }
    rest -= sizes[i];
  }
  return path.at(-1);
}

function whereAt(plan, segs, t) {
  const seg = segs.find((x) => t < x.t1) ?? segs.at(-1);
  const from = point(plan.places?.[seg.from]);
  const to = point(plan.places?.[seg.to]);
  const k = seg.t1 > seg.t0 ? Math.min(1, Math.max(0, (t - seg.t0) / (seg.t1 - seg.t0))) : 1;
  if (seg.type === 'stay') {
    return { lnglat: to, text: seg.wait ? `在${plan.places?.[seg.to]?.name ?? '下一站'}等候` : itemName(plan, seg.item) };
  }
  const line = (seg.leg?.polyline ?? []).filter((p) => Array.isArray(p) && Number.isFinite(p[0]) && Number.isFinite(p[1]));
  const path = line.length > 1 ? line : [from, to].filter(Boolean);
  const rough = seg.type === 'ride' || seg.leg?.source === 'estimate' || line.length < 2;
  return {
    lnglat: path.length ? along(path, k) : null,
    text: `${t >= seg.t1 ? '到达' : '前往'}${plan.places?.[seg.to]?.name ?? '下一站'}${rough ? '（路线为示意）' : ''}`,
  };
}

// 运行图的时间轴：优先读 svg 上的 data-*，没有就从整点刻度反推。
function axisOf(svg, date) {
  if (svg?.dataset.t0) {
    const d = svg.dataset;
    return { axis0: minuteOf(date, d.t0), axis1: minuteOf(date, d.t1), x0: +d.x0, x1: +d.x1, y0: +d.y0, y1: +d.y1 };
  }
  const ticks = [...(svg?.querySelectorAll('.diagram-time') ?? [])]
    .map((el) => ({ x: Number(el.getAttribute('x')), t: Number(el.textContent.slice(0, 2)) * 60 }));
  if (ticks.length < 2) return {};
  // 过了零点的刻度会从 00:00 重新数
  ticks.forEach((k, i) => { while (i && k.t <= ticks[i - 1].t) k.t += 1440; });
  const first = ticks[0];
  const last = ticks.at(-1);
  return { axis0: first.t, axis1: last.t, x0: first.x, x1: last.x, y0: 0, y1: svg.viewBox.baseVal.height };
}

// mapApi 可为空；有 setDot(lnglat | null) 时圆点才会动。plan.days 传当前显示的那一天。
export function startPlayback(mapApi, diagramEl, plan, { duration = 20000, onEnd } = {}) {
  const svg = diagramEl?.matches?.('svg') ? diagramEl : diagramEl?.querySelector('svg');
  const day = plan.days?.find((d) => svg?.dataset.t0?.startsWith(d.date)) ?? plan.days?.[0];
  const segs = day ? dayTrack(plan, day) : [];
  if (!segs.length) return { stop() {}, toggle() {} };

  const { axis0, axis1, x0, x1, y0, y1 } = axisOf(svg, day.date);
  const onChart = [axis0, axis1, x0, x1, y0, y1].every(Number.isFinite) && axis1 > axis0;
  const from = segs[0].t0;
  // 住宿跨夜，不必播到第二天早上
  const lastSeg = segs.at(-1);
  const to = Math.max(from + 1, Math.min(lastSeg.t1, onChart ? axis1 : Infinity, lastSeg.item.kind === 'hotel' ? lastSeg.t0 + 30 : Infinity));

  const head = onChart && s('g', { class: 'playhead', 'pointer-events': 'none' },
    s('rect', { x: -2, y: y0, width: 4, height: y1 - y0, fill: '#FFD21F' }),
    s('rect', { x: -23, y: y0, width: 46, height: 20, fill: '#FFD21F' }),
    s('text', { x: 0, y: y0 + 15, 'text-anchor': 'middle', fill: '#13211B', style: 'font:600 15px "Barlow Condensed",var(--sans);font-variant-numeric:tabular-nums' }));
  if (head) svg.append(head);

  const label = h('span', { style: 'flex:1 1 200px;min-width:0' });
  const range = h('input', { type: 'range', min: Math.ceil(from), max: Math.floor(to), step: 1, 'aria-label': '时刻', style: 'flex:1 1 120px;min-width:0;accent-color:var(--teal)' });
  const button = h('button', { type: 'button', class: 'btn' });
  const close = h('button', { type: 'button', class: 'btn' }, '收起');
  // 工作台是网格，控制条叠在地图格的下沿，底部留出高德版权的位置；其他页面按普通流排在运行图后面
  const bar = h('div', {
    class: 'playback',
    style: 'grid-area:map;align-self:end;z-index:3;display:flex;flex-wrap:wrap;align-items:center;gap:6px 14px;margin:0 12px 32px;padding:8px 12px;border:1px solid var(--ink);background:var(--paper);font-size:14px',
  }, button, range, label, close);
  diagramEl?.after(bar);
  bar.scrollIntoView({ block: 'nearest' }); // 手机上控制条在首屏以下

  let t = from;
  let playing = !matchMedia('(prefers-reduced-motion: reduce)').matches;
  let last = 0;
  let frame = 0;
  let stopped = false;

  function draw() {
    const { lnglat, text } = whereAt(plan, segs, t);
    mapApi?.setDot?.(lnglat);
    if (head) {
      const x = x0 + ((Math.min(axis1, Math.max(axis0, t)) - axis0) / (axis1 - axis0)) * (x1 - x0);
      head.setAttribute('transform', `translate(${x.toFixed(1)} 0)`);
      head.lastChild.textContent = clock(t);
    }
    range.value = Math.round(t);
    range.setAttribute('aria-valuetext', clock(t));
    label.textContent = `${clock(t)} ${text} · 按计划推算`;
    button.textContent = playing ? '暂停' : t >= to ? '重播' : '播放';
  }
  function tick(now) {
    if (stopped || !playing) return;
    t = Math.min(to, t + (Math.min(100, now - (last || now)) * (to - from)) / duration);
    last = now;
    if (t >= to) playing = false;
    draw();
    if (playing) frame = requestAnimationFrame(tick);
    else onEnd?.();
  }
  function play(on) {
    cancelAnimationFrame(frame);
    if (on && t >= to) t = from;
    playing = on;
    last = 0;
    draw();
    if (on) frame = requestAnimationFrame(tick);
  }
  button.addEventListener('click', () => play(!playing));
  range.addEventListener('input', () => { t = Number(range.value); play(false); });
  function stop() {
    if (stopped) return;
    stopped = true;
    cancelAnimationFrame(frame);
    if (head) head.remove();
    bar.remove();
    mapApi?.setDot?.(null);
  }
  close.addEventListener('click', stop);
  play(playing);

  return { toggle: () => { if (!stopped) play(!playing); }, stop };
}
