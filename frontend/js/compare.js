// 对比页：数字全部来自 /api/compare。
import { api } from './api.js';
import { h, hhmm, duration } from './util.js';
import { createMap } from './map.js';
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
