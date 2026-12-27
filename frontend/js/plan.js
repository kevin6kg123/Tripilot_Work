// TripPlan 的读取与展示辅助，多个页面共用。
import { api } from './api.js';
import { h, hhmm, duration, distance, money, localNow } from './util.js';

export const MODE_LABEL = { walking: '步行', transit: '公共交通', driving: '驾车', railway: '铁路', ferry: '轮渡' };
export const KIND_LABEL = {
  visit: '游览', meal: '用餐', hotel: '住宿', transit: '交通', ticket: '车票', buffer: '机动', home: '起终点',
};
export const STATUS_LABEL = { PASS: '通过', FAIL: '不通过', WARNING: '需留意', UNKNOWN: '无法核验' };

export const CHECKER_LABEL = {
  poi: '地点真实性', timeline: '时间衔接', route: '路线', transfer: '换乘缓冲', return: '按时返程',
  must: '必去点', budget: '预算', hours: '营业时间', data: '信息来源',
};

// 同一检查项常对多个站点各报一条，合并后再显示。
export function groupChecks(checks) {
  const groups = new Map();
  for (const c of checks ?? []) {
    const key = `${c.checker}|${c.status}|${c.issue ?? ''}`;
    const g = groups.get(key) ?? { ...c, affected: [], count: 0 };
    g.count += 1;
    g.affected = [...new Set([...g.affected, ...(c.affected ?? [])])];
    groups.set(key, g);
  }
  return [...groups.values()];
}

const PATHS = {
  walking: 'M13 4a1.5 1.5 0 1 0 0-.01M12 8l-3 4 3 3-1 6M12 8l3 3 3 1M9 12l-2 1M12 15l3 6',
  transit: 'M6 4h12v13H6zM6 11h12M8 17v3M16 17v3M9 14h.01M15 14h.01',
  driving: 'M4 16v-4l2-5h12l2 5v4zM4 12h16M7 16v2M17 16v2',
  railway: 'M7 3h10v13H7zM7 10h10M9 16l-3 5M15 16l3 5M8 19h8',
  ferry: 'M4 14h16l-3 5H7zM7 14V9h10v5M12 9V5',
  lock: 'M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 0 1 7 0v3',
};

export function icon(name, label) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', 'icon');
  if (label) { svg.setAttribute('role', 'img'); svg.setAttribute('aria-label', label); }
  else svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', PATHS[name] ?? PATHS.transit);
  svg.append(path);
  return svg;
}

export const allItems = (plan) => (plan.days ?? []).flatMap((d) => d.items ?? []);

export function returnTicket(plan, delta = 0) {
  const arrival = allItems(plan).filter(it => it.kind === 'home').at(-1);
  const time = arrival?.start ?? arrival?.end;
  const latest = plan.request?.latest_home;
  const margin = plan.metrics?.return_slack_min;
  if (!latest || !time || !Number.isFinite(margin)) return null;
  const slack = Math.round(margin - delta);
  const expected = delta
    ? new Date(Date.parse(time.slice(0, 16) + 'Z') + delta * 60000).toISOString().slice(11, 16)
    : hhmm(time);
  return h('aside', { class: `return-ticket${slack < 20 ? ' is-tight' : ''}`, 'aria-label': '回家余量' },
    h('strong', {}, `最晚到家 ${hhmm(latest)}`), h('span', {}, `预计 ${expected} · 余 ${slack} 分`),
    h('div', { class: 'slack-scale', role: 'img', 'aria-label': `返程余量 ${slack} 分钟` },
      h('i', { style: `--slack:${Math.max(0, Math.min(100, slack / 60 * 100))}%` })));
}
export const placeOf = (plan, item) => plan.places?.[item?.place_id] ?? null;
export const itemKey = (item) => `${item.id}|${item.place_id ?? ''}`;
export const isEditable = (item) => !!item && !item.locked && item.status === 'planned'
  && ['visit', 'meal'].includes(item.kind);

export function itemName(plan, item) {
  if (item.kind === 'buffer') return item.note || '机动时间';
  return placeOf(plan, item)?.name || item.note || KIND_LABEL[item.kind] || '未命名';
}

export function ticketOf(plan, item) {
  if (item.kind !== 'ticket') return null;
  if (item.ticket?.code) return item.ticket;
  const tickets = plan.request?.tickets ?? [];
  return tickets.find((t) => t.id === item.ticket_id) ?? tickets.find((t) => t.depart === item.start) ?? null;
}

// 行程当天用真实时间；其他日期（提前规划、历史案例）用行程内的时间推算。
export function tripNow(plan, fallback) {
  const items = allItems(plan);
  const now = localNow();
  const live = items.length > 0 && now >= items[0].start && now <= items.at(-1).end;
  return { now: live ? now : fallback, live };
}

export function mapData(plan, items) {
  const stops = [];
  const legs = [];
  items.forEach((it, i) => {
    if (it.status === 'skipped') return;
    if (it.leg) legs.push(it.leg);
    if (it.kind === 'buffer') return;
    const at = (id) => plan.places?.[id];
    const from = at(it.from_place_id ?? it.ticket?.from_place_id);
    const to = at(it.to_place_id ?? it.ticket?.to_place_id);
    const ride = it.kind === 'ticket' && from && to;
    for (const p of ride ? [from, to] : [placeOf(plan, it)]) {
      if (p) stops.push({ id: it.id, no: i + 1, name: p.name, lng: p.lng, lat: p.lat });
    }
    // 列车没有真实轨迹数据，用虚线连接两站示意
    if (ride) legs.push({ mode: 'railway', schematic: true, polyline: [[from.lng, from.lat], [to.lng, to.lat]] });
  });
  return { stops, legs };
}

export const METRICS = [
  ['total_travel_min', '总交通时间', duration],
  ['walk_m', '步行距离', distance],
  ['cost_cny', '预计费用', money],
  ['return_slack_min', '返程余量', duration],
];

export function photoBlock(place, className = 'photo') {
  const blank = (text) => h('div', { class: `${className} is-blank` }, text);
  if (!place?.image?.url) return blank('暂无授权图片');
  const fig = h('figure', { class: className });
  fig.append(
    h('img', {
      src: api.img(place.image.url), alt: place.name,
      onerror: () => fig.replaceWith(blank('图片加载失败')),
    }),
    h('figcaption', {}, `来源：${place.image.source || '未注明'}`));
  return fig;
}

export function photoTips(photo) {
  if (!photo) return null;
  const rows = [['焦段', photo.focal], ['最佳时间', photo.best_time], ['构图', photo.tips]].filter(([, v]) => v);
  if (!rows.length) return null;
  return h('section', { class: 'block' },
    h('h3', {}, '摄影建议'),
    h('dl', { class: 'facts' }, rows.map(([k, v]) => [h('dt', {}, k), h('dd', {}, v)])),
    photo.evidence !== 'sourced' && h('p', { class: 'caveat' }, 'AI 推测，未经实地核验'));
}

const legLabel = (leg) => (leg.mode === 'transit' && leg.summary
  ? (/地铁/.test(leg.summary) ? '地铁' : '公交') : MODE_LABEL[leg.mode] ?? '交通');

export function legLine(leg) {
  return h('span', { class: `leg mode-${leg.mode}` },
    icon(leg.mode),
    h('span', {}, `${legLabel(leg)} ${duration(leg.minutes)}`),
    leg.source === 'estimate' && h('span', { class: 'tag warn' }, '估算'));
}

export const demoBadge = (plan) => plan.mode === 'demo' && h('span', { class: 'tag demo' }, '历史演示案例');
