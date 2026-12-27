// DOM 与格式化工具。所有外部文本都以文本节点写入，不拼 HTML。
export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props ?? {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === 'class') el.className = v;
    else if (k === 'value') el.value = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...children.flat(Infinity).filter((c) => c != null && c !== false));
  return el;
}

// 兼容 YYYY-MM-DDTHH:MM 与 HH:MM 两种写法
export const hhmm = (v) => String(v ?? '').match(/(?:^|T| )(\d{2}:\d{2})/)?.[1] ?? '--:--';

export const minutesBetween = (a, b) => Math.round((new Date(b) - new Date(a)) / 60000);

export function duration(min) {
  if (!Number.isFinite(min)) return '未知';
  const sign = min < 0 ? '-' : '';
  const m = Math.abs(Math.round(min));
  if (m < 60) return `${sign}${m} 分钟`;
  return `${sign}${Math.floor(m / 60)} 小时${m % 60 ? ` ${m % 60} 分` : ''}`;
}

export function elapsed(ms) {
  if (!Number.isFinite(ms) || ms < 0) return '';
  if (ms < 1000) return `${Math.round(ms)} 毫秒`;
  return ms < 60000 ? `${(ms / 1000).toFixed(1)} 秒` : duration(ms / 60000);
}

export function distance(m) {
  if (!Number.isFinite(m)) return '未知';
  return m < 1000 ? `${Math.round(m)} 米` : `${(m / 1000).toFixed(1)} 公里`;
}

export const money = (v) => (Number.isFinite(v) ? `¥${Math.round(v)}` : '未知');

export function localNow(d = new Date()) {
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

export const navUrl = (p) =>
  `https://uri.amap.com/navigation?to=${p.lng},${p.lat},${encodeURIComponent(p.name)}&mode=walk&callnative=1`;

// replan_log 的条目格式未在协议中固定，兼容字符串与对象。
export const logText = (e) =>
  (typeof e === 'string' ? e : e?.message ?? e?.text ?? e?.summary ?? JSON.stringify(e));

export const store = {
  get(key, fallback) {
    try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* 隐私模式或空间不足 */ }
  },
};

// 弹窗挂在 body 上，页面重绘时不会被清掉；离开页面自动关闭。
export function openDialog(dialog, signal) {
  const close = () => dialog.close();
  dialog.addEventListener('click', (e) => { if (e.target === dialog) dialog.close(); });
  dialog.addEventListener('close', () => {
    const tip = dialog.querySelector('#toast');
    if (tip) document.body.append(tip);
    signal?.removeEventListener('abort', close);
    dialog.remove();
  });
  signal?.addEventListener('abort', close);
  document.body.append(dialog);
  dialog.showModal();
}

let toastTimer;
export function toast(message) {
  const el = document.getElementById('toast');
  // 弹窗在顶层，提示要放进最上面的弹窗才看得见
  ([...document.querySelectorAll('body > dialog[open]')].at(-1) ?? document.body).append(el);
  el.textContent = message;
  el.classList.add('is-on');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('is-on'), 3200);
}
