// 工作台：时间轴、地图、详情三栏，加体检抽屉与重规划。
import { downloads, monitor } from './delivery.js';
import { remember, showWeather } from './hub.js';
import { api } from './api.js';
import { h, hhmm, toast, navUrl, logText, elapsed } from './util.js';
import { railOf, railCard } from './rail.js';
import { guideButton } from './guide.js';
import { createMap, MODE_COLORS } from './map.js';
import { renderDiagram, diagramPreview } from './diagram.js';
import { startPlayback } from './playback.js';
import {
  MODE_LABEL, KIND_LABEL, STATUS_LABEL, CHECKER_LABEL, METRICS, groupChecks, icon, allItems, placeOf, itemKey, isEditable, itemName,
  ticketOf, tripNow, mapData, photoBlock, photoTips, legLine, demoBadge, returnTicket,
} from './plan.js';

const VARIANT_LABEL = { balanced: '综合', photo: '摄影', relaxed: '轻松', max_coverage: '高效' };
const SOLVER_LABEL = {
  exact_dp: '标号动态规划，精确求解', beam_2opt_oropt: '束搜索 + 局部优化，近似求解', greedy_fallback: '贪心兜底，近似求解',
};

// alternatives 不在冻结协议里：兼容数组与 {key: plan} 两种写法。
function variantsOf(trip) {
  const raw = trip.alternatives;
  // 重规划后，其余方案不再对应当前行程
  if (!raw || trip.replan_log?.length) return [];
  const list = Array.isArray(raw) ? raw : Object.entries(raw).map(([key, v]) => ({ key, ...v }));
  return list.filter((v) => v?.days?.length).map((v, i) => {
    const key = v.key ?? v.variant ?? v.id ?? v.name ?? `alt${i}`;
    return { key, label: VARIANT_LABEL[key] ?? v.label ?? v.name ?? key, plan: v };
  }).filter((v) => v.key !== trip.variant);
}

export async function renderTrip(root, tripId, signal) {
  root.append(h('p', { class: 'loading' }, '正在打开行程'));
  let trip = await api.trip(tripId);
  if (signal.aborted) return;

  remember(trip.trip_id,trip.title);
  let view = trip;       // 当前显示的方案；备选方案只读
  let variant = null;
  let day = 0;
  let selected = null;
  let changed = new Set();
  let busy = false;
  let railOpen = null;   // 正在展开候选车次的节点
  let map = null;
  let pb = null;
  function stopPlayback() {
    pb?.stop();
    pb = null;
  }
  signal.addEventListener('abort', stopPlayback, { once: true });

  const header = h('header', { class: 'topbar' });
  const timeline = h('section', { class: 'timeline', 'aria-label': '时间轴' });
  const diagram = h('section', { class: 'diagram work-diagram', 'aria-label': '列车运行图' });
  const compactViewport=matchMedia('(max-width: 750px), (max-height: 800px)');
  const small=compactViewport.matches;
  diagram.classList.toggle('compact',small);
  const play = h('button', { type: 'button', class: 'btn primary', onclick: () => {
    stopPlayback();
    if(diagram.classList.contains('compact')) toolbar.querySelector('.foldToggle').click();
    pb = startPlayback(map, diagram, { ...view, days: [view.days[day]] });
  } }, '▶ 一日走车');
  const toolbar = h('div', { class: 'diagram-toolbar' }, h('div',{class:'skyControls'},
    h('button',{class:'btn',onclick:()=>showWeather(view.city||trip.city)},'近期天气'),
    h('button',{class:'btn foldToggle',onclick:(e)=>{stopPlayback();const off=diagram.classList.toggle('compact'); e.target.textContent=off?'展开运行图':'收起运行图'; window.dispatchEvent(new Event('resize'));}},small?'展开运行图':'收起运行图'),play));
  compactViewport.addEventListener('change', e=>{
    if(e.matches!==diagram.classList.contains('compact') && !previewDelta)toolbar.querySelector('.foldToggle').click();
  },{signal});
  const mapEl = h('div', { class: 'map' });
  const legend = h('div', { class: 'legend' });
  const detail = h('aside', { class: 'detail', 'aria-label': '地点详情' });
  const replanBar = h('section', { class: 'replan', 'aria-label': '调整行程' });
  const metricBar = h('footer', { class: 'metrics' });
  const drawer = h('dialog', { class: 'drawer', 'aria-label': '行程体检' });
  drawer.addEventListener('click', (e) => { if (e.target === drawer) drawer.close(); });
  root.replaceChildren(h('div', { class: 'workbench' },
    header, diagram, timeline, h('section', { class: 'map-wrap', 'aria-label': '地图' }, mapEl, legend), detail, replanBar, metricBar), drawer);

  const items = () => view.days?.[day]?.items ?? [];
  const current = () => items().find((it) => it.id === selected);

  function drawHeader() {
    document.title = `${trip.title} · Tripilot`;
    const id = encodeURIComponent(trip.trip_id);
    const variants = variantsOf(trip);
    const pick = (key, plan) => h('button', {
      type: 'button', 'aria-pressed': String(variant === key),
      onclick: () => {
        variant = key;
        view = plan ? { ...trip, ...plan, places: { ...trip.places, ...plan.places }, harness: plan.harness } : trip;
        changed = new Set();
        day = 0;
        selected = null;
        drawAll();
      },
    }, plan ? variants.find((v) => v.key === key).label : VARIANT_LABEL[trip.variant] ?? '当前方案');
    header.replaceChildren(...[
      h('a', { class: 'brand', href: '#/' }, 'Tripilot'),
      h('div', { class: 'trip-title' }, h('h1', {}, trip.title), h('p', {}, trip.subtitle, ' ', demoBadge(trip) || '')),
      variants.length > 0 && h('div', { class: 'segmented', role: 'group', 'aria-label': '方案' },
        pick(null, null), variants.map((v) => pick(v.key, v.plan))),
      h('nav', { class: 'actions' },
        h('button', { class: 'btn', onclick:()=>monitor(trip) }, '任务监控'),
        h('button', { class: 'btn', onclick:()=>downloads(trip) }, '行程文件'),
        h('a', { class: 'btn', href: `#/compare/${id}` }, '对比'),
        h('a', { class: 'btn', href: `#/checkins/${id}` }, '我的打卡'),
        h('a', { class: 'btn primary', href: `#/go/${id}` }, '进入出行模式')),
    ].filter(Boolean));
  }

  function drawTimeline() {
    const tabs = h('div', { class: 'tabs', role: 'group', 'aria-label': '日期' }, (view.days ?? []).map((d, i) =>
      h('button', {
        type: 'button', 'aria-pressed': String(i === day),
        onclick: () => { stopPlayback(); day = i; selected = null; drawDay(); },
      }, `第 ${i + 1} 天`, h('small', {}, d.date.slice(5).replace('-', '/')))));
    const list = h('ol', {}, items().map((it, i) => {
      const ticket = ticketOf(view, it);
      const rail = railOf(view, it);
      const cls = ['node', it.id === selected && 'is-active', changed.has(itemKey(it)) && 'is-changed', `is-${it.status}`];
      return h('li', {},
        it.leg && h('div', { class: 'leg-row' }, legLine(it.leg)),
        h('button', {
          type: 'button', class: cls.filter(Boolean).join(' '), 'data-id': it.id,
          'aria-current': it.id === selected ? 'true' : null, onclick: () => select(it.id, true),
        },
        h('time', {}, hhmm(it.start)), h('span', { class: 'dot' }, i + 1),
        h('span', { class: 'node-body' },
          h('strong', {}, itemName(view, it), it.locked && icon('lock', '时间已锁定')),
          h('small', {}, `${KIND_LABEL[it.kind] ?? ''} · 至 ${hhmm(it.end)}`,
            it.status === 'done' && ' · 已完成', it.status === 'skipped' && ' · 已跳过',
            changed.has(itemKey(it)) && h('b', {}, ' · 有调整')),
          it.kind === 'ticket' && !rail && h('small', {}, ticket ? `${ticket.code} ${ticket.from}→${ticket.to} ` : '',
            !ticket?.verified && h('span', { class: 'tag warn' }, '待核实')))),
        rail && railCard(rail, {
          open: railOpen === it.id, busy,
          onToggle: () => { railOpen = railOpen === it.id ? null : it.id; drawTimeline(); },
          onPick: variant === null ? (choice) => update(() => api.ticket(trip.trip_id, choice)) : null,
        }));
    }));
    timeline.replaceChildren(tabs, list);
  }

  function drawDetail() {
    const it = current();
    if (!it) { detail.replaceChildren(h('p', { class: 'hint' }, '选一个站点查看详情')); return; }
    const p = placeOf(view, it);
    const list = items();
    const next = list[list.indexOf(it) + 1];
    detail.replaceChildren(...[
      p && photoBlock(p),
      h('p', { class: 'eyebrow' }, `${KIND_LABEL[it.kind] ?? ''} · ${hhmm(it.start)}–${hhmm(it.end)}`),
      h('h2', {}, itemName(view, it)),
      guideButton(trip.trip_id, it, p, signal),
      p?.address && h('p', { class: 'hint' }, p.address),
      p?.intro && h('p', {}, p.intro),
      it.note && h('p', { class: 'hint' }, it.note),
      p?.why && h('section', { class: 'block' }, h('h3', {}, '为什么去'), h('p', {}, p.why)),
      photoTips(p?.photo),
      p?.open_hours && h('section', { class: 'block' }, h('h3', {}, '营业时间'),
        h('p', {}, p.open_hours.text || '未提供', ' ',
          p.open_hours.status === 'verified'
            ? h('span', { class: 'tag pass' }, '已核验')
            : h('span', { class: 'tag' }, '未核验'))),
      next?.leg && h('section', { class: 'block' }, h('h3', {}, '下一站'),
        h('p', {}, itemName(view, next)), legLine(next.leg), next.leg.summary && h('p', { class: 'hint' }, next.leg.summary)),
      p && h('a', { class: 'btn primary', href: navUrl(p), target: '_blank', rel: 'noopener' }, '高德导航'),
    ].filter(Boolean));
    detail.scrollTop = 0;
  }

  const replan = (event, now) => update(() => api.replan(trip.trip_id, now, event));

  async function update(call) {
    if (busy) return false;
    busy = true;
    drawReplan('正在重新计算');
    if (railOpen) drawTimeline();
    try {
      const before = new Map(allItems(trip).map((it) => [itemKey(it), `${it.start}|${it.end}|${it.status}`]));
      const next = await call();
      if (signal.aborted) return false;
      if (trip.trip_id !== next.trip_id) {
        remember(next.trip_id,next.title);
        history.replaceState(null,'','#/trip/'+encodeURIComponent(next.trip_id));
      }
      trip = next;
      if (next.feasible===false) toast(next.reason||'未找到可行调整，请查看行程体检');
      view = trip;
      variant = null;
      railOpen = null;
      changed = new Set(allItems(trip)
        .filter((it) => before.get(itemKey(it)) !== `${it.start}|${it.end}|${it.status}`).map(itemKey));
      day = Math.min(day, Math.max(0, trip.days.length - 1));
      busy = false;
      drawAll();
      return true;
    } catch (err) {
      busy = false;
      if (!signal.aborted) { toast(err.message); drawReplan(); drawTimeline(); }
      return false;
    }
  }

  function drawReplan(status) {
    if (variant !== null) {
      replanBar.replaceChildren(h('p', { class: 'hint' }, `这是备选方案的预览。调整、导出和出行模式使用的是“${VARIANT_LABEL[trip.variant] ?? '当前方案'}”方案。`));
      return;
    }
    const it = current();
    const editable = isEditable(it);
    const start = trip.request?.earliest_depart ?? allItems(trip)[0]?.start;
    const at = (fallback) => tripNow(trip, fallback).now;
    const button = (label, enabled, run) =>
      h('button', { type: 'button', class: 'btn', disabled: busy || !enabled, onclick: run }, label);
    const query = h('input', { type: 'text', placeholder: '想加的地点', 'aria-label': '想加的地点', disabled: busy, required: true });
    const log = trip.replan_log ?? [];
    replanBar.replaceChildren(...[
      h('div', { class: 'replan-row' },
        button('晚出发 30 分钟', true, () => replan({ type: 'delay', minutes: 30 }, at(start))),
        button('晚出发 60 分钟', true, () => replan({ type: 'delay', minutes: 60 }, at(start))),
        button('跳过选中站点', editable, () => replan({ type: 'skip', item_id: it.id }, at(start))),
        button('选中站点多玩 15 分钟', editable, () => replan({ type: 'extend', item_id: it.id, minutes: 15 }, at(start))),
        h('form', {
          class: 'add', onsubmit: (e) => {
            e.preventDefault();
            const q = query.value.trim();
            if (q) replan({ type: 'add', query: q }, at(start));
          },
        }, query, h('button', { class: 'btn', disabled: busy }, '添加')),
        button('现在回家', !!it, () => replan({ type: 'return_now' }, at(it.end)))),
      status ? h('p', { class: 'log', role: 'status' }, status)
        : log.length > 0 && h('p', { class: 'log', role: 'status' }, logText(log.at(-1))),
    ].filter(Boolean));
  }

  function drawMetrics() {
    const m = view.metrics ?? {};
    const status = view.harness?.final_status;
    metricBar.replaceChildren(
      ...METRICS.map(([key, label, fmt]) => h('div', {}, h('span', {}, label), h('strong', {}, fmt(m[key])))),
      h('div', {}, h('span', {}, '行程体检'), status
        ? h('button', { type: 'button', class: `status ${status}`, onclick: () => { drawDrawer(); drawer.showModal(); } },
          `${STATUS_LABEL[status] ?? status}，查看明细`)
        : h('strong', { class: `status ${view.harness_status ?? 'UNKNOWN'}` }, STATUS_LABEL[view.harness_status] ?? '未体检')));
  }

  // 每轮修复：哪些不通过、做了什么、复检变成什么。复检结果照实显示，不一律写成通过。
  function repairFlow(rounds, names) {
    const rank = ['PASS', 'UNKNOWN', 'WARNING', 'FAIL'];
    const worse = (a, b) => (rank.indexOf(b) > rank.indexOf(a) ? b : a);
    const flows = rounds.map((r, i) => {
      const fails = groupChecks(r.checks).filter((c) => c.status === 'FAIL');
      if (!fails.length || !r.actions?.length) return null;
      const recheck = rounds[i + 1];
      const results = [...new Set(fails.map((c) => c.checker))].map((checker) => {
        const same = groupChecks(recheck?.checks).filter((c) => c.checker === checker)
          .sort((a, b) => rank.indexOf(b.status) - rank.indexOf(a.status));
        return { checker, status: same[0]?.status ?? 'UNKNOWN', issue: same[0]?.issue };
      });
      return h('li', {},
        h('div', { class: 'flow-step FAIL' }, h('h4', {}, '发现问题'), h('ul', {}, fails.map((c) => h('li', {},
          h('span', { class: 'status FAIL' }, 'FAIL'), ` ${CHECKER_LABEL[c.checker] ?? c.checker}：${c.issue}`,
          c.affected?.length > 0 && h('small', {}, c.affected.map((a) => names.get(a) ?? view.places?.[a]?.name ?? a).join('、')))))),
        h('div', { class: 'flow-step' }, h('h4', {}, '修复动作'), h('ul', {}, r.actions.map((a) => h('li', {}, logText(a))))),
        h('div', { class: `flow-step ${results.map((x) => x.status).reduce(worse, 'PASS')}` }, h('h4', {}, '复检结果'),
          recheck
            ? h('ul', {}, results.map((x) => h('li', {}, h('span', { class: `status ${x.status}` }, x.status),
              ` ${CHECKER_LABEL[x.checker] ?? x.checker}${{ PASS: '已通过', FAIL: `仍不通过：${x.issue}` }[x.status] ?? `原问题已消除，仍需留意：${x.issue || '无法核验'}`}`)))
            : h('p', {}, '这轮修复后没有再复检')));
    }).filter(Boolean);
    if (!flows.length) return null;
    const count = (r) => r.checks.filter((c) => c.status === 'FAIL').length;
    return h('section', { class: 'round repair' }, h('h3', {}, '自动修复过程'),
      h('p', { class: 'hint' }, `最初 ${count(rounds[0])} 条不通过，最后一轮检查还有 ${count(rounds.at(-1))} 条。`), h('ol', {}, flows));
  }

  function drawDrawer() {
    const hz = view.harness ?? {};
    const names = new Map(allItems(view).map((it) => [it.id, itemName(view, it)]));
    const before = hz.before_metrics ?? {};
    const after = hz.after_metrics ?? {};
    const rows = METRICS.filter(([key]) => key in before && key in after);
    const repaired = (hz.rounds ?? []).some((r) => r.actions?.length);
    const m = view.metrics ?? {};
    const count = (v) => v.toLocaleString('zh-CN');
    const proof = [
      m.solver && ['求解器', SOLVER_LABEL[m.solver] ?? m.solver],
      Number.isFinite(m.states_expanded) && ['展开状态', `${count(m.states_expanded)} 个`],
      Number.isFinite(m.elapsed_ms) && ['求解耗时', `${m.elapsed_ms < 10 ? m.elapsed_ms.toFixed(1) : Math.round(m.elapsed_ms)} 毫秒`],
    ].filter(Boolean);
    const steps = (trip.steps ?? []).filter((s) => s.detail);
    drawer.replaceChildren(...[
      h('header', {}, h('h2', {}, '行程体检'),
        h('button', { type: 'button', class: 'btn', onclick: () => drawer.close() }, '关闭')),
      !repaired && hz.rounds?.length > 0 && h('p', { class: 'hint' }, '这次没有触发自动修复。'),
      repaired && repairFlow(hz.rounds, names),
      repaired && rows.length > 0 && h('table', {},
        h('thead', {}, h('tr', {}, h('th', {}, '指标'), h('th', {}, '修复前'), h('th', {}, '修复后'))),
        h('tbody', {}, rows.map(([key, label, fmt]) =>
          h('tr', { class: before[key] !== after[key] ? 'is-diff' : null },
            h('td', {}, label), h('td', {}, fmt(before[key])), h('td', {}, fmt(after[key])))))),
      ...(hz.rounds ?? []).map((r, i) => h('section', { class: 'round' },
        h('h3', {}, `第 ${i + 1} 轮检查`),
        h('ul', { class: 'checks' }, groupChecks(r.checks).map((c) => h('li', {},
          h('span', { class: `status ${c.status}` }, STATUS_LABEL[c.status] ?? c.status),
          h('div', {}, h('strong', {}, CHECKER_LABEL[c.checker] ?? c.checker, c.count > 1 && ` × ${c.count}`), c.issue && h('p', {}, c.issue),
            c.affected?.length > 0 && h('small', {}, c.affected.map((a) => names.get(a) ?? view.places?.[a]?.name ?? a).join('、')))))),
        r.actions?.length > 0 && h('div', { class: 'fixes' }, h('h4', {}, '修复动作'),
          h('ul', {}, r.actions.map((a) => h('li', {}, logText(a))))))),
      view.unverified?.length > 0 && h('section', { class: 'round' }, h('h3', {}, '需要你自己确认'),
        h('ul', {}, view.unverified.map((u) => h('li', {}, logText(u))))),
      proof.length > 0 && h('section', { class: 'round proof' }, h('h3', {}, '这套方案是怎么算出来的'),
        h('dl', {}, proof.map(([k, v]) => h('div', {}, h('dt', {}, k), h('dd', {}, v)))),
        steps.length > 0 && h('details', {}, h('summary', {}, '首次生成的运行记录'),
          h('ol', {}, steps.map((s) => h('li', {}, h('strong', {}, s.name),
            Number.isFinite(s.ms) && h('span', {}, elapsed(s.ms)),
            h('p', {}, s.detail)))))),
    ].filter(Boolean));
  }

  function drawMap() {
    const data = mapData(view, items());
    const modes = [...new Set(data.legs.map((l) => l.mode))];
    legend.replaceChildren(...modes.map((m) => {
      const line = h('i');
      line.style.background = MODE_COLORS[m] ?? '#777';
      const schematic = data.legs.some((l) => l.mode === m && l.schematic);
      return h('span', {}, line, `${MODE_LABEL[m] ?? m}${schematic ? '（示意）' : ''}`);
    }));
    map?.render(data.stops, data.legs);
    if (selected) map?.select(selected, false);
  }

  function select(id, fly) {
    selected = id;
    drawTimeline();
    drawDetail();
    drawReplan();
    map?.select(id, fly);
    const node = timeline.querySelector('.node.is-active');
    if (fly) node?.focus({ preventScroll: true });
    else node?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }

  function drawDay() {
    stopPlayback();
    previewDelta = 0;
    if (!current()) selected = (items().find((it) => ['visit', 'meal'].includes(it.kind)) ?? items()[0])?.id ?? null;
    drawTimeline();
    renderDiagram(diagram, view, { day, draggable: variant === null, onPreview: (id, delta) => {
      stopPlayback();
      if (previewDelta === delta && previewItem === id) return;
      previewItem = id;
      previewDelta = delta;
      diagramPreview(diagram, view, { [id]: delta });
      drawTicket(id);
    } });
    diagram.prepend(toolbar);
    drawTicket();
    drawDetail();
    drawReplan();
    drawMap();
  }

  function drawTicket(itemId = null) {
    toolbar.querySelector('.return-ticket')?.remove();
    play.disabled = !!previewDelta;
    const ticket = returnTicket(view, previewDelta) ?? h('aside', { class: 'return-ticket' }, '返程余量待核实');
    if (previewDelta) ticket.append(h('small', {}, '试算，未核验'),
      h('button', { type: 'button', class: 'btn primary', onclick: () => {
        const item = items().find((it) => it.id === itemId);
        if (item && previewDelta) replan({ type: 'extend', item_id: item.id, minutes: previewDelta }, tripNow(trip, item.start).now);
        previewDelta = 0;
      } }, '确认重排'),
      h('button', { type: 'button', class: 'btn', onclick: () => { previewDelta = 0; drawDay(); } }, '撤回'));
    toolbar.prepend(ticket);
  }

  let previewDelta = 0;
  let previewItem = null;

  function drawAll() {
    stopPlayback();
    drawHeader();
    drawMetrics();
    drawDay();
  }

  drawAll();
  const resize = new ResizeObserver(() => {
    const svg = diagram.querySelector('svg');
    if (svg && svg.viewBox.baseVal.width !== diagram.clientWidth) drawDay();
  });
  resize.observe(diagram);
  signal.addEventListener('abort', () => resize.disconnect(), { once: true });
  try {
    const created = await createMap(mapEl, { onSelect: (id) => select(id, false) });
    if (signal.aborted) { created.destroy(); return; }
    map = created;
    signal.addEventListener('abort', () => map.destroy());
    drawMap();
  } catch (err) {
    if (!signal.aborted) mapEl.replaceChildren(h('p', { class: 'map-error' }, err.message));
  }
}
