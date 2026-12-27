// 对比页：数字全部来自 /api/compare。
import { api } from './api.js';
import { h, hhmm, duration } from './util.js';
import { createMap } from './map.js';
import { s, dayTrack, minuteOf, clock } from './playback.js';
import { METRICS, STATUS_LABEL, CHECKER_LABEL, allItems, itemName, mapData, demoBadge, groupChecks } from './plan.js';

const slackText = (v) => (v < 0 ? `晚到 ${duration(-v)}` : duration(v));
const ROWS = [
  ...METRICS.map(([key, label, fmt]) => [key, label, key === 'return_slack_min' ? slackText : fmt]),
  ['n_visits', '安排站点', (v) => (Number.isFinite(v) ? `${v} 个` : '未知')],
  ['must_coverage', '必去点覆盖', (v) => (Number.isFinite(v) ? `${Math.round(v * 100)}%` : '未知')],
];

const failsOf = (plan) => (plan.harness?.rounds?.at(-1)?.checks ?? []).filter((c) => c.status === 'FAIL');
const conflicts = (plan) => (plan.harness?.rounds?.length ? failsOf(plan).length : NaN);

// better：差值往哪个方向算更好；差的一项也如实标出
function delta({ label, base, opt, fmt, show = fmt, better }) {
  const diff = opt - base;
  const known = Number.isFinite(diff);
  const tone = !known || diff === 0 ? '' : Math.sign(diff) === better ? 'is-better' : 'is-worse';
  const value = (v) => (Number.isFinite(v) ? show(v) : '未知');
  return h('div', { class: `delta ${tone}` },
    h('h2', {}, label),
    h('strong', {}, !known ? '无法比较' : diff === 0 ? '相同' : `${diff < 0 ? '少' : '多'} ${fmt(Math.abs(diff))}`),
    h('p', {}, h('span', {}, `普通排法 ${value(base)}`), h('span', {}, `Tripilot ${value(opt)}`)));
}

function deltas(base, opt) {
  const legs = allItems(base).filter((it) => it.leg);
  const guessed = legs.filter((it) => it.leg.source === 'estimate').length;
  const pair = (key) => ({ base: base.metrics?.[key], opt: opt.metrics?.[key] });
  return h('section', { class: 'deltas', 'aria-label': 'Tripilot 相对普通排法的差值' },
    h('div', { class: 'delta-row' },
      delta({ label: '冲突', base: conflicts(base), opt: conflicts(opt), fmt: (v) => `${v} 项`, better: -1 }),
      delta({ label: '返程余量', ...pair('return_slack_min'), fmt: duration, show: slackText, better: 1 }),
      delta({ label: '交通时间', ...pair('total_travel_min'), fmt: duration, better: -1 })),
    guessed > 0 && h('p', { class: 'hint' },
      `普通排法有 ${guessed}/${legs.length} 段交通时间是估算值，不是实际路线用时，交通时间的差值仅供参考。`));
}

function column(title, plan, note) {
  const status = plan.harness?.final_status;
  const mapEl = h('div', { class: 'map' });
  const items = allItems(plan);
  const fails = groupChecks(failsOf(plan));
  const el = h('section', { class: 'compare-col' },
    h('h2', {}, title), h('p', { class: 'hint' }, note), mapEl,
    h('dl', { class: 'facts wide' },
      ROWS.map(([key, label, fmt]) => [h('dt', {}, label), h('dd', {}, fmt(plan.metrics?.[key]))]),
      h('dt', {}, '最终核验'), h('dd', {}, status ? h('span', { class: `status ${status}` }, STATUS_LABEL[status] ?? status) : '未知')),
    h('h3', {}, '冲突'),
    fails.length
      ? h('ul', { class: 'fails' }, fails.map((c) => h('li', {},
        h('span', { class: 'status FAIL' }, CHECKER_LABEL[c.checker] ?? c.checker),
        h('span', {}, c.issue, c.count > 1 && `（${c.count} 处）`))))
      : h('p', { class: 'hint fails' }, plan.harness?.rounds?.length ? '没有不通过的检查' : '未核验'),
    h('h3', {}, '顺序'),
    h('ol', { class: 'compact' }, items.map((it) => h('li', {}, h('time', {}, hhmm(it.start)), itemName(plan, it)))));
  return { el, mapEl, plan, items };
}

const STYLE = `
.duel { margin-top: 24px; }
.duel-board { display: grid; grid-template-columns: 1fr 1fr auto; align-items: end; gap: 12px 32px; padding-bottom: 14px; }
.duel-board p { font-size: 14px; }
.duel-board strong { display: block; font: 600 46px/1 "Barlow Condensed", var(--sans); font-variant-numeric: tabular-nums; }
.duel-board .is-late { color: var(--fail); }
.duel-board svg { display: inline-block; width: 34px; height: 8px; margin-right: 8px; vertical-align: middle; }
.duel h2 { margin: 14px 0 4px; font-size: 16px; }
.duel-chart svg { display: block; width: 100%; }
.duel-chart text { font-family: var(--sans); font-size: 12px; fill: var(--ink); }
.duel-chart .num { font-family: "Barlow Condensed", var(--sans); font-size: 14px; font-weight: 600; font-variant-numeric: tabular-nums; }
@media (max-width: 860px) {
  .duel-board { grid-template-columns: 1fr 1fr; gap: 12px 16px; }
  .duel-board strong { font-size: 38px; }
  .duel-chart text { font-size: 11px; }
}`;
const BASE_COLOR = '#7C8B83';

const distanceFrom = (home, p) => (home && p
  ? Math.hypot((p.lng - home.lng) * Math.cos((home.lat * Math.PI) / 180), p.lat - home.lat) : 0);

// 两种排法画在同一张运行图上，共用时间轴和地点行。reveal(分钟) 供“同跑”动画使用
function duelChart(el, plans, index, uid) {
  const days = plans.map((p) => p.days?.[index] ?? { items: [] });
  const date = days.find((d) => d.date)?.date;
  const tracks = plans.map((p, i) => (days[i].date ? dayTrack(p, days[i]) : []));
  const segs = tracks.flat();
  if (!segs.length) return null;
  const places = { ...plans[0].places, ...plans[1].places };
  const req = plans[1].request ?? {};
  const deadline = req.latest_home?.startsWith(date) ? minuteOf(date, req.latest_home) : null;

  const W = Math.max(300, el.clientWidth);
  const narrow = W < 620;
  const labelW = narrow ? 88 : 168;
  const rowH = narrow ? 26 : 32;
  const top = 26;
  const home = req.home ?? places.p_home;
  const rows = [...new Set(segs.flatMap((x) => [x.from, x.to]))]
    .sort((a, b) => distanceFrom(home, places[b]) - distanceFrom(home, places[a]));
  const bottom = top + rows.length * rowH;
  const ends = segs.map((x) => (x.item.kind === 'hotel' && x.type === 'stay' ? x.t0 + 30 : x.t1));
  const cap = (deadline ?? 1440) + 180; // 晚到太多时线冲出纸边，不把整张图压扁
  const t0 = Math.floor(Math.min(...segs.map((x) => x.t0)) / 60) * 60;
  const t1 = Math.ceil((Math.min(cap, Math.max(...ends, deadline ?? 0)) + 10) / 60) * 60;
  const X = (t) => labelW + ((t - t0) / (t1 - t0)) * (W - labelW - 8);
  const Y = (id) => top + (rows.indexOf(id) + 0.5) * rowH;
  const right = X(t1);

  const grid = [];
  for (let t = t0; t <= t1; t += 15) {
    const hour = t % 60 === 0;
    if (!hour && narrow) continue;
    grid.push(s('line', { x1: X(t), x2: X(t), y1: top, y2: bottom, stroke: 'var(--line)', 'stroke-width': hour ? 1.4 : 0.5 }));
    if (hour && (!narrow || (t / 60) % 3 === 0) && t < t1) {
      grid.push(s('text', { x: X(t), y: 16, class: 'num', 'text-anchor': 'middle' }, clock(t)));
    }
  }
  const max = narrow ? 7 : 12;
  for (const r of rows) {
    const name = places[r]?.name ?? '未命名';
    grid.push(
      s('line', { x1: labelW, x2: right, y1: Y(r), y2: Y(r), stroke: 'var(--line)', 'stroke-width': 0.7 }),
      s('text', { x: 0, y: Y(r) + 4 }, s('title', {}, name), name.length > max ? `${name.slice(0, max - 1)}…` : name));
  }

  const stroke = (x, color) => {
    const line = { x1: X(x.t0), y1: Y(x.from), x2: X(x.t1), y2: Y(x.to), stroke: x.late ? 'var(--fail)' : color };
    if (x.type === 'stay') return s('line', { ...line, 'stroke-width': 5 });
    if (x.type === 'ride') {
      return [s('line', { ...line, 'stroke-width': 6 }), s('line', { ...line, stroke: '#fff', 'stroke-width': 3, 'stroke-dasharray': '7 7' })];
    }
    return s('line', { ...line, 'stroke-width': x.leg?.mode === 'walking' ? 2 : 3.5, 'stroke-dasharray': x.leg?.source === 'estimate' ? '6 4' : null });
  };
  const clip = (name, x, width) => s('clipPath', { id: `${uid}-${name}` },
    s('rect', { x, y: 0, width: Math.max(0, width), height: bottom }));
  const limit = deadline == null ? right : X(deadline);
  const run = (track, color) => [
    s('g', { 'clip-path': `url(#${uid}-before)` }, track.map((x) => stroke(x, color))),
    s('g', { 'clip-path': `url(#${uid}-after)` }, track.map((x) => stroke(x, 'var(--fail)'))),
  ];
  const reveal = clip('reveal', 0, right);
  const cursor = s('g', { visibility: 'hidden' },
    s('rect', { x: -2, y: top, width: 4, height: bottom - top, fill: '#FFD21F' }),
    s('rect', { x: -21, y: 1, width: 42, height: 20, fill: '#FFD21F' }),
    s('text', { x: 0, y: 16, class: 'num', 'text-anchor': 'middle', style: 'fill:#13211B' }));
  el.replaceChildren(s('svg', {
    viewBox: `0 0 ${W} ${bottom + 4}`, height: bottom + 4, role: 'img',
    'aria-label': `${date} 两种排法的运行图，逐站时刻见下方列表`,
  },
  s('defs', {}, clip('before', 0, limit), clip('after', limit, right - limit), reveal),
  grid,
  deadline != null && s('line', { x1: limit, x2: limit, y1: top - 4, y2: bottom, stroke: 'var(--fail)', 'stroke-width': 3 }),
  s('g', { 'clip-path': `url(#${uid}-reveal)` }, run(tracks[0], BASE_COLOR), run(tracks[1], 'var(--teal)')),
  cursor));
  return {
    t0, t1,
    reveal(t) {
      const done = t == null;
      reveal.firstChild.setAttribute('width', done ? right : X(t));
      cursor.setAttribute('visibility', done ? 'hidden' : 'visible');
      if (done) return;
      cursor.setAttribute('transform', `translate(${X(t).toFixed(1)} 0)`);
      cursor.lastChild.textContent = clock(t);
    },
  };
}

function boardLine(title, plan, color) {
  const slack = plan.metrics?.return_slack_min;
  const arrival = allItems(plan).at(-1)?.end;
  const date = arrival?.slice(0,10);
  const deadline = plan.request?.latest_home?.slice(0,10);
  const label = date && date !== deadline ? date.slice(5).replace('-','/')+' ' : '';
  const tone = slack < 0 && 'is-late';
  return h('p', {},
    s('svg', { viewBox: '0 0 34 8', 'aria-hidden': 'true' }, s('line', { x1: 0, x2: 34, y1: 4, y2: 4, stroke: color, 'stroke-width': 5 })),
    title,
    h('strong', { class: tone }, hhmm(arrival)),
    h('span', { class: tone }, Number.isFinite(slack) ? `${label}到家，${slack < 0 ? '' : '余 '}${slackText(slack)}` : '到家，余量未知'));
}

function duel(baseline, optimized, signal) {
  const plans = [baseline, optimized];
  const count = Math.max(...plans.map((p) => p.days?.length ?? 0));
  const slots = Array.from({ length: count }, () => h('div', { class: 'duel-chart' }));
  const latest = optimized.request?.latest_home;
  let charts = [];
  let frame = 0;

  function run() {
    cancelAnimationFrame(frame);
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const begin = performance.now();
    const step = (now) => {
      const k = Math.max(0, now - begin) / 4000;
      for (const c of charts) c?.reveal(k >= 1 ? null : c.t0 + (c.t1 - c.t0) * k);
      if (k < 1 && !signal.aborted) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
  }

  const el = h('section', { class: 'duel', 'aria-label': '两种排法的运行图' },
    h('style', {}, STYLE),
    h('div', { class: 'duel-board' },
      boardLine('普通排法', baseline, BASE_COLOR), boardLine('Tripilot', optimized, 'var(--teal)'),
      h('button', { type: 'button', class: 'btn', onclick: run }, '再跑一次')),
    slots.map((slot, i) => [count > 1 && h('h2', {}, `第 ${i + 1} 天`), slot]),
    h('p', { class: 'hint' },
      latest && `红色竖线是最晚到家 ${hhmm(latest)}。`,
      '横线是停留，斜线是赶路；细线步行，粗线公交地铁，虚线是估算用时。线段变红表示超过期限或赶不上下一站。地点按离家直线距离排列，家在最底行。'));

  let width = 0;
  const observer = new ResizeObserver(() => {
    const now = slots[0].clientWidth;
    if (!now || now === width) return;
    const first = !width;
    width = now;
    cancelAnimationFrame(frame);
    charts = slots.map((slot, i) => duelChart(slot, plans, i, `duel${i}`));
    if (first) run();
  });
  if (slots.length) observer.observe(slots[0]);
  signal.addEventListener('abort', () => { observer.disconnect(); cancelAnimationFrame(frame); });
  return el;
}

export async function renderCompare(root, tripId, signal) {
  document.title = '方案对比 · Tripilot';
  root.append(h('p', { class: 'loading' }, '正在用同一批地点计算两种排法'));
  const { baseline, optimized } = await api.compare(tripId);
  if (signal.aborted) return;
  const cols = [
    column('普通排法', baseline, baseline.subtitle),
    column('Tripilot', optimized, '同一候选池，按真实路网时间求解，并逐项核验'),
  ];
  root.replaceChildren(h('main', { class: 'compare' },
    h('header', {}, h('a', { href: `#/trip/${encodeURIComponent(tripId)}` }, '返回工作台'),
      h('h1', {}, '同一批地点，两种排法'), h('p', { class: 'hint' }, optimized.title, ' ', demoBadge(optimized) || '')),
    duel(baseline, optimized, signal),
    deltas(baseline, optimized),
    h('div', { class: 'compare-grid' }, cols.map((c) => c.el))));

  await Promise.all(cols.map(async ({ mapEl, plan, items }) => {
    try {
      const map = await createMap(mapEl);
      if (signal.aborted) { map.destroy(); return; }
      signal.addEventListener('abort', () => map.destroy());
      const { stops, legs } = mapData(plan, items);
      map.render(stops, legs);
    } catch (err) {
      if (!signal.aborted) mapEl.replaceChildren(h('p', { class: 'map-error' }, err.message));
    }
  }));
}
