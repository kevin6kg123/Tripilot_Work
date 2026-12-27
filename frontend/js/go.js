import { remember } from './hub.js';
// 出行模式：手机优先，一次只看当前一站。
import { api } from './api.js';
import { h, hhmm, toast, navUrl, logText, minutesBetween, duration, store } from './util.js';
import { guideButton } from './guide.js';
import { copyCheckins, openCheckin, saveCheckin } from './checkin.js';
import {
  KIND_LABEL, allItems, placeOf, itemKey, isEditable, itemName, ticketOf, tripNow, photoBlock, photoTips, legLine, demoBadge, returnTicket,
} from './plan.js';

export async function renderGo(root, tripId, signal) {
  root.append(h('p', { class: 'loading' }, '正在打开行程'));
  let trip = await api.trip(tripId);
  if (signal.aborted) return;
  document.title = `出行中 · ${trip.title}`;

  let key = `tripilot.done.${tripId}`;
  const saved = store.get(key, []);
  const done = new Set(Array.isArray(saved) ? saved : []);
  let busy = false;
  let message = '';

  const isDone = (it) => it.status === 'done' || done.has(itemKey(it));
  const route = () => allItems(trip).filter((it) => it.status !== 'skipped');

  async function send(event, fallback) {
    busy = true;
    draw();
    try {
      const logged = trip.replan_log?.length ?? 0;
      const next = await api.replan(trip.trip_id, tripNow(trip, fallback).now, event);
      if (signal.aborted) return;
      if (trip.trip_id !== next.trip_id) {
        remember(next.trip_id,next.title);
        await copyCheckins(trip.trip_id,next.trip_id);
        key = `tripilot.done.${next.trip_id}`;
        store.set(key,[...done]);
        history.replaceState(null,'','#/go/'+encodeURIComponent(next.trip_id));
      }
      trip = next;
      const log = trip.replan_log ?? [];
      message = log.length > logged ? logText(log.at(-1)) : '';
    } catch (err) {
      if (!signal.aborted) toast(err.message);
    } finally {
      busy = false;
      if (!signal.aborted) draw();
    }
  }

  function checkIn(it) {
    // 出发和机动时间没什么可拍的，只记时间
    if (it === route()[0] || it.kind === 'buffer') saveCheckin(trip, it).then(() => { if (!signal.aborted) finish(it); });
    else openCheckin(trip, it, signal, () => finish(it));
  }

  function finish(it) {
    done.add(itemKey(it));
    store.set(key, [...done]);
    message = '';
    window.scrollTo(0, 0);
    // 同步给后端，之后的重规划才不会移动已完成的站点
    send({ type: 'done', item_id: it.id }, it.end);
  }

  function header(it) {
    const list = route();
    const latest = trip.request?.latest_home ?? list.at(-1)?.end;
    const { now, live } = tripNow(trip, it?.start ?? list.at(-1)?.end);
    const left = latest && now ? minutesBetween(now, latest) : NaN;
    return h('header', { class: 'go-head' },
      h('div', { class: 'go-bar' }, h('a', { href: `#/trip/${encodeURIComponent(trip.trip_id)}` }, '返回工作台'),
        h('span', {}, demoBadge(trip) || '', ' ', h('a', { href: `#/checkins/${encodeURIComponent(trip.trip_id)}` }, '我的打卡'))),
      h('p', { class: 'countdown' }, h('span', {}, `距最晚到家 ${hhmm(latest)} 还有`), h('strong', {}, duration(left))),
      busy ? h('p', { class: 'hint', role: 'status' }, '正在更新后面的行程')
        : Number.isFinite(trip.metrics?.return_slack_min) && h('p', { class: 'hint' },
          trip.metrics.return_slack_min >= 0
            ? `按现在的安排，到家时还余 ${duration(trip.metrics.return_slack_min)}`
            : `按现在的安排，会晚到 ${duration(-trip.metrics.return_slack_min)}`),
      !live && h('p', { class: 'hint' }, '现在不在行程时间内，按计划时间显示'),
      h('ol', { class: 'dots', 'aria-label': `已完成 ${list.filter(isDone).length} / ${list.length} 站` },
        list.map((s) => h('li', { class: s === it ? 'is-now' : isDone(s) ? 'is-done' : null }))));
  }

  function draw() {
    const list = route();
    const it = list.find((s) => !isDone(s));
    if (!it) {
      root.replaceChildren(h('main', { class: 'go' }, header(null),
        h('section', { class: 'go-card' }, h('h1', {}, '行程走完了'), h('p', {}, '所有站点都已打卡。'),
          h('a', { class: 'btn primary', href: `#/checkins/${encodeURIComponent(trip.trip_id)}` }, '看我的打卡'),
          h('button', {
            class: 'btn', type: 'button', onclick: () => location.assign(`#/trip/${encodeURIComponent(trip.trip_id)}`),
          }, '查看整个行程'))));
      return;
    }
    const p = placeOf(trip, it);
    const next = list[list.indexOf(it) + 1];
    const ticket = ticketOf(trip, it);
    const stay = minutesBetween(it.start, it.end);
    const leaving = it.kind==='home' && list[0]===it && next;
    const destination = leaving ? placeOf(trip,next) : p;
    const link = destination && navUrl(destination).replace('mode=walk',next?.leg?.mode==='transit' && leaving?'mode=bus':'mode=walk');
    const editable = isEditable(it) && !busy;
    root.replaceChildren(h('main', { class: 'go' }, header(it),
      message && h('p', { class: 'log', role: 'status' }, message),
      h('article', { class: 'go-card' },
        leaving ? h('section',{class:'departure'},
          h('small',{},'出发前 · 第一段路程'),
          h('div',{class:'endpoints'}, ...[it,next].map(stop=>h('div',{},h('time',{},hhmm(stop.start)),h('strong',{},itemName(trip,stop))))),
          next.leg && legLine(next.leg)) : p && photoBlock(p, 'photo hero'),
        !leaving && h('p', { class: 'eyebrow' }, `${KIND_LABEL[it.kind] ?? ''} · ${hhmm(it.start)}–${hhmm(it.end)}`),
        leaving ? h('h1',{},'出发前检查') : h('h1', {}, itemName(trip, it)),
        leaving && h('p',{},'确认地点和出发时间后，点击「出发」记录进度。导航将带你去第一站。'),
        guideButton(trip.trip_id, it, p, signal),
        ticket && h('p', {}, `${ticket.code} ${ticket.from}→${ticket.to} `, !ticket.verified && h('span', { class: 'tag warn' }, '待核实')),
        stay > 0 && h('p', {}, `建议停留 ${duration(stay)}`),
        photoTips(p?.photo),
        next && !leaving && h('section', { class: 'block' }, h('h3', {}, '下一站'),
          h('p', {}, `${hhmm(next.start)} ${itemName(trip, next)}`), next.leg && legLine(next.leg))),
      h('div', { class: 'go-actions' },
        link && h('a', { class: 'btn', href: link, target: '_blank', rel: 'noopener' }, leaving?'导航去第一站':'高德导航'),
        h('button', { type: 'button', class: 'btn primary', disabled: busy, onclick: () => checkIn(it) }, it.kind === 'home' && list[0] === it ? '出发' : '完成打卡'),
        h('button', {
          type: 'button', class: 'btn', disabled: !editable, onclick: () => send({ type: 'skip', item_id: it.id }, it.start),
        }, '跳过'),
        h('button', {
          type: 'button', class: 'btn', disabled: !editable,
          onclick: () => send({ type: 'extend', item_id: it.id, minutes: 15 }, it.start),
        }, '多玩 15 分钟'),
        returnTicket(trip))));
  }

  draw();
  const timer = setInterval(() => { if (!busy) root.querySelector('.go-head')?.replaceWith(header(route().find((s) => !isDone(s)))); }, 60000);
  signal.addEventListener('abort', () => clearInterval(timer));
}
