// 打卡：时间和文字存 localStorage，照片存 IndexedDB，都不上传。
import { api } from './api.js';
import { h, hhmm, toast, store, localNow, minutesBetween, duration, openDialog } from './util.js';
import { allItems, itemKey, itemName, demoBadge } from './plan.js';
import { dayTrack, minuteOf, clock } from './playback.js';

const recordsKey = (tripId) => `tripilot.checkins.${tripId}`;
export function records(tripId) {
  const saved = store.get(recordsKey(tripId), {});
  return saved && typeof saved === 'object' && !Array.isArray(saved) ? saved : {};
}

function photoStore(mode, run) {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open('tripilot', 1);
    open.onupgradeneeded = () => open.result.createObjectStore('photos');
    open.onerror = () => reject(open.error);
    open.onblocked = () => reject(new Error('blocked'));
    open.onsuccess = () => {
      const db = open.result;
      try {
        const tx = db.transaction('photos', mode);
        const req = run(tx.objectStore('photos'));
        tx.oncomplete = () => { db.close(); resolve(req.result); };
        tx.onabort = tx.onerror = () => { db.close(); reject(tx.error); };
      } catch (e) { db.close(); reject(e); }
    };
  });
}

async function savePhoto(key, blob) {
  try { await photoStore('readwrite', (s) => s.put(blob, key)); return true; } catch { return false; }
}
async function readPhoto(key) {
  try { return (await photoStore('readonly', (s) => s.get(key))) ?? null; } catch { return null; }
}

// 原图常有十几 MB，缩到长边 1600 再存
async function shrink(file) {
  const bitmap = await createImageBitmap(file);
  const k = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
  const canvas = h('canvas', { width: Math.round(bitmap.width * k), height: Math.round(bitmap.height * k) });
  canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  const blob = await new Promise((r) => canvas.toBlob(r, 'image/jpeg', 0.86));
  if (!blob) throw new Error('encode');
  return blob;
}

export async function copyCheckins(from,to){
  const original=records(from);
  for(const [key,row] of Object.entries(original)){
    if(row.photo){
      const photo=await readPhoto(from+'|'+key);
      row.photo=!!photo && await savePhoto(to+'|'+key,photo);
    }
  }
  store.set(recordsKey(to),original);
}

export function offsetText(doneAt, planned) {
  if (doneAt.slice(0,10)!==planned.slice(0,10)) return '非行程当天打卡，不比较时差';
  const diff = minutesBetween(planned, doneAt);
  if (!Number.isFinite(diff)) return '';
  const text = diff === 0 ? '和计划时间一致' : `比计划${diff < 0 ? '早' : '晚'} ${duration(Math.abs(diff))}`;
  return doneAt.slice(0, 10) === planned.slice(0, 10) ? text : `${text}（不在行程当天）`;
}

// 返回是否连同照片一起存好
export async function saveCheckin(trip, item, { note = '', photo = null, doneAt = localNow() } = {}) {
  const key = itemKey(item);
  const ok = photo ? await savePhoto(`${trip.trip_id}|${key}`, photo) : true;
  store.set(recordsKey(trip.trip_id), {
    ...records(trip.trip_id),
    [key]: { done_at: doneAt, planned: item.end, name: itemName(trip, item), note, photo: !!photo && ok },
  });
  return ok;
}

export function openCheckin(trip, item, signal, onDone) {
  const doneAt = localNow();
  let photo = null;
  let preview = null;
  const shown = h('div', { class: 'ci-photo' }, h('span', {}, '可以不放照片'));
  const note = h('textarea', { id: 'ci-note', rows: 2, maxlength: 140, placeholder: '写一句话（可选）' });
  const submit = h('button', { type: 'submit', class: 'btn primary large' }, '确认打卡');
  const clear = () => { if (preview) URL.revokeObjectURL(preview); preview = null; };

  async function pick(e) {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    submit.disabled = true;
    try {
      photo = await shrink(file);
      clear();
      preview = URL.createObjectURL(photo);
      shown.replaceChildren(h('img', { src: preview, alt: '打卡照片预览' }));
    } catch {
      toast('这张照片浏览器读不了，请换一张');
    } finally {
      submit.disabled = false;
    }
  }
  // 带 capture 的输入框在手机上只开相机，所以相册单独一个
  const picker = (label, capture) => h('label', { class: 'btn' }, label,
    h('input', { type: 'file', accept: 'image/*', capture, class: 'sr-only', onchange: pick }));

  const dialog = h('dialog', { class: 'sheet', 'aria-label': `在 ${itemName(trip, item)} 打卡` },
    h('form', {
      onsubmit: async (e) => {
        e.preventDefault();
        submit.disabled = true;
        const ok = await saveCheckin(trip, item, { note: note.value.trim(), photo, doneAt });
        if (!ok) toast('照片没能存下来，已记录打卡时间和文字');
        dialog.close();
        if (!signal.aborted) onDone();
      },
    },
    h('header', {}, h('h2', {}, itemName(trip, item)),
      h('button', { type: 'button', class: 'btn', onclick: () => dialog.close() }, '取消')),
    h('p', {}, h('strong', {}, hhmm(doneAt)), ` 打卡，${offsetText(doneAt, item.end)}`),
    h('p', { class: 'hint' }, `计划 ${hhmm(item.end)} 完成这一站`),
    shown,
    h('div', { class: 'ci-pick' }, picker('拍照', 'environment'), picker('从相册选', null)),
    h('label', { for: 'ci-note', class: 'hint' }, '留句话'), note,
    h('p', { class: 'hint' }, '照片和文字只存在这台设备的浏览器里，不会上传。'),
    submit));
  dialog.addEventListener('close', clear);
  openDialog(dialog, signal);
}

// 行程里的站点加上重排后已不在行程里的旧打卡，避免用户的照片消失
async function collect(trip) {
  const saved = records(trip.trip_id);
  const doneKeys = new Set([].concat(store.get(`tripilot.done.${trip.trip_id}`, []) ?? []));
  const seen = new Set();
  const stops = allItems(trip).filter((it) => it.kind !== 'buffer').map((it) => {
    const key = itemKey(it);
    seen.add(key);
    const rec = saved[key] ?? (it.checkin?.done_at ? it.checkin : null);
    const done = !!rec || it.status === 'done' || doneKeys.has(key);
    return { key, rec, done, skipped: !done && it.status === 'skipped', name: itemName(trip, it), start: it.start, planned: rec?.planned ?? it.end };
  });
  for (const [key, rec] of Object.entries(saved)) {
    if (!seen.has(key) && !key.split('|')[0].startsWith('replan_')) {
      stops.push({ key, rec, done: true, extra: true, name: rec.name, start: rec.planned, planned: rec.planned });
    }
  }
  stops.sort((a, b) => String(a.start).localeCompare(String(b.start)));
  await Promise.all(stops.map(async (s) => { if (s.rec?.photo) s.blob = await readPhoto(`${trip.trip_id}|${s.key}`); }));
  return stops;
}

function stateText(s) {
  if (s.rec) return `${s.rec.done_at.slice(5, 10).replace('-', '/')} ${hhmm(s.rec.done_at)} 打卡，${offsetText(s.rec.done_at, s.planned)}`;
  if (s.done) return '已完成，这台设备上没有打卡记录';
  return s.skipped ? '已跳过' : `还没打卡，计划 ${hhmm(s.start)}`;
}

function summary(stops) {
  const counted = stops.filter((s) => !s.skipped);
  const times = stops.filter((s) => s.rec).map((s) => s.rec.done_at).sort();
  return {
    done: counted.filter((s) => s.done).length, total: counted.length,
    spent: times.length > 1 ? duration(minutesBetween(times[0], times.at(-1))) : '打卡两站后显示',
  };
}

function wrap(ctx, text, width) {
  const lines = [];
  for (const para of String(text).split('\n')) {
    let line = '';
    for (const ch of para) {
      if (line && ctx.measureText(line + ch).width > width) { lines.push(line); line = ''; }
      line += ch;
    }
    lines.push(line);
  }
  return lines;
}

// 长图里的运行图：细线是计划，粗线按当天的打卡时刻连接。没有当天打卡的日子不画。
function dayCharts(trip) {
  const saved = records(trip.trip_id);
  const home = trip.request?.home ?? trip.places?.p_home;
  const far = (id) => {
    const p = trip.places?.[id];
    return p && home ? Math.hypot((p.lng - home.lng) * Math.cos((home.lat * Math.PI) / 180), p.lat - home.lat) : 0;
  };
  return (trip.days ?? []).map((day) => {
    const plan = dayTrack(trip, day);
    const actual = (day.items ?? [])
      .map((it) => ({ place: it.to_place_id ?? it.ticket?.to_place_id ?? it.place_id, at: saved[itemKey(it)]?.done_at }))
      .filter((p) => p.place && p.at?.startsWith(day.date))
      .map((p) => ({ place: p.place, t: minuteOf(day.date, p.at) }))
      .sort((a, b) => a.t - b.t);
    if (!plan.length || !actual.length) return null;
    const rows = [...new Set([...plan.flatMap((x) => [x.from, x.to]), ...actual.map((p) => p.place)])].sort((a, b) => far(b) - far(a));
    const latest = trip.request?.latest_home;
    const deadline = latest?.startsWith(day.date) ? minuteOf(day.date, latest) : null;
    const ends = plan.map((x) => (x.item.kind === 'hotel' && x.type === 'stay' ? x.t0 + 30 : x.t1));
    const t0 = Math.floor(Math.min(plan[0].t0, actual[0].t) / 60) * 60;
    const t1 = Math.ceil((Math.max(...ends, actual.at(-1).t, deadline ?? 0) + 10) / 60) * 60;
    return { date: day.date, plan, actual, rows, deadline, t0, t1, height: 34 + rows.length * 26 + 44 };
  }).filter(Boolean);
}

function drawChart(ctx, trip, c, top, W, { color, sans }) {
  const left = 190;
  const right = W - 40;
  const y0 = top + 34;
  const y1 = y0 + c.rows.length * 26;
  const X = (t) => left + ((Math.min(t, c.t1) - c.t0) / (c.t1 - c.t0)) * (right - left);
  const Y = (id) => y0 + (c.rows.indexOf(id) + 0.5) * 26;
  const line = (pts, stroke, width) => {
    ctx.beginPath();
    pts.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
    ctx.strokeStyle = stroke;
    ctx.lineWidth = width;
    ctx.stroke();
  };
  ctx.save();
  ctx.lineJoin = 'round';
  ctx.font = sans(16);
  ctx.textAlign = 'center';
  for (let t = c.t0; t <= c.t1; t += 60) {
    line([[X(t), y0], [X(t), y1]], color('line'), 1);
    ctx.fillStyle = color('muted');
    if ((t / 60) % 3 === 0 && t < c.t1) ctx.fillText(clock(t), X(t), top + 8);
  }
  ctx.textAlign = 'left';
  for (const id of c.rows) {
    line([[left, Y(id)], [right, Y(id)]], color('line'), 1);
    const name = trip.places?.[id]?.name ?? '未命名';
    ctx.fillStyle = color('ink');
    ctx.fillText(name.length > 8 ? `${name.slice(0, 7)}…` : name, 40, Y(id) - 9);
  }
  if (c.deadline != null) line([[X(c.deadline), y0 - 4], [X(c.deadline), y1]], color('fail'), 3);
  line(c.plan.flatMap((x) => [[X(x.t0), Y(x.from)], [X(x.t1), Y(x.to)]]), color('muted'), 2);
  const dots = c.actual.map((p) => [X(p.t), Y(p.place)]);
  line(dots, color('teal'), 5);
  ctx.fillStyle = color('teal');
  for (const [x, y] of dots) { ctx.beginPath(); ctx.arc(x, y, 7, 0, Math.PI * 2); ctx.fill(); }
  ctx.fillStyle = color('muted');
  ctx.fillText(`${c.date.slice(5).replace('-', '/')}　细线是计划，粗线按打卡时刻连接，站间走法没有记录`, 40, y1 + 12);
  ctx.restore();
}

async function exportImage(trip, stops) {
  await document.fonts?.ready;
  const W = 750;
  const X = 84;
  const inner = W - X - 40;
  const canvas = h('canvas');
  const ctx = canvas.getContext('2d');
  const css = getComputedStyle(document.documentElement);
  const color = (name) => css.getPropertyValue(`--${name}`).trim();
  const serif = (size) => `700 ${size}px ${color('serif')}`;
  const sans = (size) => `400 ${size}px ${color('sans')}`;
  const sum = summary(stops);

  const blocks = [];
  let y = 60;
  ctx.font = serif(38);
  const title = wrap(ctx, trip.title, W - 80);
  const titleY = y;
  y += title.length * 50 + 74;
  const charts = dayCharts(trip).map((c) => {
    const at = y;
    y += c.height + 16;
    return { c, at };
  });
  for (const s of stops) {
    const b = { s, y };
    ctx.font = serif(26);
    b.name = wrap(ctx, s.name, inner);
    y += b.name.length * 36;
    ctx.font = sans(20);
    b.state = wrap(ctx, stateText(s), inner);
    y += b.state.length * 30;
    if (s.blob) {
      try {
        b.img = await createImageBitmap(s.blob);
        b.h = Math.min(inner * 1.25, (inner * b.img.height) / b.img.width);
        b.imgY = y + 10;
        y += b.h + 20;
      } catch { /* 读不了的照片跳过，文字照常导出 */ }
    }
    if (s.rec?.note) {
      ctx.font = sans(23);
      b.note = wrap(ctx, s.rec.note, inner);
      b.noteY = y + 6;
      y += b.note.length * 35 + 6;
    }
    y += 34;
    blocks.push(b);
  }
  const H = y + 50;
  // 手机浏览器限制画布的边长和面积
  const scale = Math.min(2, 16000 / H, Math.sqrt(16000000 / (W * H)));
  canvas.width = Math.floor(W * scale);
  canvas.height = Math.floor(H * scale);
  ctx.scale(scale, scale);
  ctx.textBaseline = 'top';
  ctx.fillStyle = color('paper');
  ctx.fillRect(0, 0, W, H);
  const lines = (list, x, top, step) => list.forEach((t, i) => ctx.fillText(t, x, top + i * step));
  ctx.fillStyle = color('ink');
  ctx.font = serif(38);
  lines(title, 40, titleY, 50);
  ctx.fillStyle = color('muted');
  ctx.font = sans(21);
  ctx.fillText(`完成 ${sum.done} / ${sum.total} 站　总耗时：${sum.spent}`, 40, titleY + title.length * 50 + 8);
  for (const { c, at } of charts) drawChart(ctx, trip, c, at, W, { color, sans });
  if (blocks.length) {
    ctx.fillStyle = color('line');
    ctx.fillRect(49, blocks[0].y + 16, 2, blocks.at(-1).y - blocks[0].y);
  }
  for (const b of blocks) {
    ctx.beginPath();
    ctx.arc(50, b.y + 17, 9, 0, Math.PI * 2);
    ctx.fillStyle = color(b.s.done ? 'teal' : 'line');
    ctx.fill();
    ctx.fillStyle = color(b.s.done ? 'ink' : 'muted');
    ctx.font = serif(26);
    lines(b.name, X, b.y, 36);
    ctx.fillStyle = color('muted');
    ctx.font = sans(20);
    lines(b.state, X, b.y + b.name.length * 36 + 2, 30);
    if (b.img) {
      const sh = (b.h * b.img.width) / inner;
      ctx.drawImage(b.img, 0, (b.img.height - sh) / 2, b.img.width, sh, X, b.imgY, inner, b.h);
      b.img.close();
    }
    if (b.note) {
      ctx.fillStyle = color('ink');
      ctx.font = sans(23);
      lines(b.note, X, b.noteY, 35);
    }
  }
  ctx.fillStyle = color('teal');
  ctx.font = serif(20);
  ctx.fillText('Tripilot', 40, H - 46);

  const blob = await new Promise((r) => canvas.toBlob(r, 'image/png'));
  if (!blob) throw new Error('图片太大，浏览器没能导出');
  const url = URL.createObjectURL(blob);
  const link = h('a', { href: url, download: `${trip.title.replace(/[\\/:*?"<>|\s]+/g, '')}-打卡.png` });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

export async function renderCheckins(root, tripId, signal) {
  root.append(h('p', { class: 'loading' }, '正在打开打卡记录'));
  const trip = await api.trip(tripId);
  const stops = await collect(trip);
  if (signal.aborted) return;
  document.title = `我的打卡 · ${trip.title}`;
  const id = encodeURIComponent(trip.trip_id);
  const sum = summary(stops);
  const save = h('button', {
    type: 'button', class: 'btn primary', disabled: !stops.some((s) => s.rec),
    onclick: async () => {
      save.disabled = true;
      try { await exportImage(trip, stops); } catch (err) { toast(err.message || '导出失败'); }
      save.disabled = false;
    },
  }, '导出长图');
  root.replaceChildren(h('main', { class: 'checkins' },
    h('nav', { class: 'go-bar' }, h('a', { href: `#/trip/${id}` }, '返回工作台'), h('a', { href: `#/go/${id}` }, '出行模式')),
    h('header', {}, h('h1', {}, '我的打卡'), h('p', { class: 'hint' }, trip.title, ' ', demoBadge(trip) || '')),
    h('div', { class: 'ci-sum' },
      h('div', {}, h('span', {}, '完成进度'), h('strong', {}, `${sum.done} / ${sum.total} 站`),
        h('progress', { max: Math.max(1, sum.total), value: sum.done, 'aria-label': '完成进度' })),
      h('div', {}, h('span', {}, '总耗时，从首次到最近一次打卡'), h('strong', {}, sum.spent)),
      save),
    h('ol', { class: 'ci-list' }, stops.map((s) => h('li', { class: s.done ? 'is-done' : 'is-todo' },
      h('h2', {}, s.name), h('p', { class: 'hint' }, stateText(s), s.extra && '。这一站已不在当前行程里'),
      s.blob && (() => {
        const url = URL.createObjectURL(s.blob);
        signal.addEventListener('abort', () => URL.revokeObjectURL(url));
        return h('img', { src: url, alt: `${s.name} 的打卡照片` });
      })(),
      s.rec?.photo && !s.blob && h('p', { class: 'hint' }, '照片已被浏览器清除'),
      s.rec?.note && h('p', { class: 'ci-note' }, s.rec.note)))),
    h('p', { class: 'hint' }, '照片和文字只存在这台设备的浏览器里，清除浏览器数据后会消失。')));
}
