// 车次卡片与“换一班”。数据来自 plan.rail_options，字段不存在时整块不显示。
import { h, hhmm, duration } from './util.js';
import { allItems, ticketOf } from './plan.js';

const LEGS = ['outbound', 'return'];

export function railOf(plan, item) {
  const rail = plan.rail_options;
  if (item.kind !== 'ticket' || !rail) return null;
  const ticket = ticketOf(plan, item);
  const same = (o) => o.code === ticket?.code && hhmm(o.depart) === hhmm(ticket.depart);
  const order = allItems(plan).filter((it) => it.kind === 'ticket').indexOf(item);
  const leg = LEGS.find((k) => rail[k]?.some(same)) ?? LEGS[Math.min(order, 1)];
  const options = rail[leg] ?? [];
  const current = options.find(same) ?? ticket;
  if (!current) return null;
  return { leg, current, others: options.filter((o) => o !== current) };
}

const bookingUrl = (url) => (/^https?:\/\//.test(url ?? '') ? url : 'https://www.12306.cn/');

function trainFacts(o) {
  return [
    h('span', { class: 'train-time' }, h('b', {}, hhmm(o.depart)), h('i', {}, o.code), h('b', {}, hhmm(o.arrive))),
    h('span', { class: 'train-stop' }, h('span', {}, o.from),
      h('span', {}, Number.isFinite(o.duration_min) ? duration(o.duration_min) : ''), h('span', {}, o.to)),
  ];
}

export function railCard({ leg, current, others }, { open, busy, onToggle, onPick }) {
  return h('div', { class: 'train' }, trainFacts(current),
    h('div', { class: 'train-foot' },
      h('span', {}, '12306 公开查询 · ', h('a', { href: bookingUrl(current.booking_url), target: '_blank', rel: 'noopener' }, '购票请前往 12306')),
      onPick && others.length > 0 && h('button', {
        type: 'button', class: 'link', disabled: busy, 'aria-expanded': String(open), onclick: onToggle,
      }, open ? '收起' : '换一班')),
    open && onPick && h('ul', { class: 'train-options', 'aria-label': '可换的车次' }, others.map((o) => h('li', {},
      h('button', {
        type: 'button', disabled: busy || o.bookable === false,
        onclick: () => onPick({ leg, code: o.code, depart: o.depart }),
      }, trainFacts(o), o.bookable === false && h('small', {}, '12306 显示暂不可购'))))));
}
