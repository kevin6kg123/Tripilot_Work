// 路由与页面生命周期。
import { renderHub } from './hub.js';
import { h } from './util.js';
import { renderHome, renderPlan } from './home.js';
import { renderTrip } from './trip.js';
import { renderGo } from './go.js';
import { renderCompare } from './compare.js';
import { renderCheckins } from './checkin.js';

const routes = [
  [/^#\/(templates|tasks|tools)$/, renderHub],
  [/^#?\/?$/, renderHome],
  [/^#\/plan\/([^/]+)$/, renderPlan],
  [/^#\/trip\/([^/]+)$/, renderTrip],
  [/^#\/go\/([^/]+)$/, renderGo],
  [/^#\/compare\/([^/]+)$/, renderCompare],
  [/^#\/checkins\/([^/]+)$/, renderCheckins],
];

const app = document.getElementById('app');
let controller;

async function navigate() {
  controller?.abort();
  controller = new AbortController();
  const { signal } = controller;
  const root = h('div', { class: 'page' });
  app.replaceChildren(root);
  window.scrollTo(0, 0);

  for (const [pattern, render] of routes) {
    const match = location.hash.match(pattern);
    if (!match) continue;
    try {
      await render(root, match[1] && decodeURIComponent(match[1]), signal);
    } catch (e) {
      if (!signal.aborted) root.replaceChildren(errorView(e));
    }
    return;
  }
  root.replaceChildren(errorView(new Error('没有这个页面')));
}

function errorView(e) {
  return h('main', { class: 'message' },
    h('h1', {}, '没能打开这一页'),
    h('p', {}, e.message),
    h('p', {},
      h('button', { class: 'btn', onclick: navigate }, '重试'), ' ',
      h('a', { class: 'btn', href: '#/' }, '回到首页')));
}

window.addEventListener('hashchange', navigate);
navigate();
