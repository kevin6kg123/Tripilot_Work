// 拍照指南面板：实景图廊、机位、姿势示意、外部搜索。
import { api } from './api.js';
import { h, openDialog } from './util.js';
import { createSpotMap } from './map.js';

const loaded = new Map(); // 关掉面板再打开时，接着用同一次请求

function load(tripId, placeId) {
  const key = `${tripId}|${placeId}`;
  if (!loaded.has(key)) {
    loaded.set(key, api.photos(tripId, placeId).catch((e) => { loaded.delete(key); throw e; }));
  }
  return loaded.get(key);
}

const webUrl = (u) => (/^https?:\/\//i.test(u ?? '') ? u : null);

// 许可里常重复写来源，去掉重复的部分
export function credit(g) {
  const source = g.source || '来源未注明';
  const license = (g.license || '许可未注明').replace(source, '').replace(/^[\s，,·]+/, '');
  return [source, license, g.author].filter(Boolean).join(' · ');
}

function photoImg(g, url, alt) {
  const img = h('img', { src: api.img(url), alt, draggable: 'false' });
  img.addEventListener('error', () => img.replaceWith(h('span', { class: 'img-fail' }, '图片加载失败')));
  return img;
}

function lightbox(gallery, start, name, signal) {
  let at = start;
  const stage = h('div', { class: 'lb-stage' });
  const caption = h('p', { 'aria-live': 'polite' });
  const show = (i) => {
    at = (i + gallery.length) % gallery.length;
    const g = gallery[at];
    stage.replaceChildren(photoImg(g, g.url, `${name}，第 ${at + 1} 张`));
    caption.replaceChildren(...[`${at + 1} / ${gallery.length}　${credit(g)}　`,
      webUrl(g.page_url) && h('a', { href: g.page_url, target: '_blank', rel: 'noopener' }, '原图页面')].filter(Boolean));
  };
  const dialog = h('dialog', { class: 'lightbox', 'aria-label': `${name} 大图` },
    h('button', { type: 'button', class: 'btn lb-close', onclick: () => dialog.close() }, '关闭'),
    stage,
    h('footer', {},
      gallery.length > 1 && h('button', { type: 'button', class: 'btn', onclick: () => show(at - 1) }, '上一张'),
      caption,
      gallery.length > 1 && h('button', { type: 'button', class: 'btn', onclick: () => show(at + 1) }, '下一张')));
  dialog.addEventListener('keydown', (e) => {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!step) return;
    e.preventDefault();
    show(at + step);
  });
  stage.addEventListener('click', (e) => { if (e.target === stage) dialog.close(); });
  show(start);
  openDialog(dialog, signal);
}

function galleryView(gallery, name, signal) {
  if (!gallery.length) return h('p', { class: 'guide-empty' }, '暂无可授权展示的图片，可以用下方的外部搜索查看。');
  const slides = gallery.map((g, i) => h('figure', { class: 'slide' },
    h('button', { type: 'button', 'aria-label': `放大第 ${i + 1} 张`, onclick: () => lightbox(gallery, i, name, signal) },
      photoImg(g, g.url, `${name}，第 ${i + 1} 张`)),
    h('figcaption', {}, credit(g))));
  const track = h('div', { class: 'track', tabindex: 0, role: 'group', 'aria-label': '实景图，可左右滑动' }, slides);
  const thumbs = gallery.map((g, i) => h('button', {
    type: 'button', 'aria-label': `第 ${i + 1} 张`, 'aria-current': i === 0 ? 'true' : null,
    onclick: () => track.scrollTo({ left: slides[i].offsetLeft - slides[0].offsetLeft, behavior: 'smooth' }),
  }, photoImg(g, g.thumb || g.url, '')));
  track.addEventListener('scroll', () => {
    const atEnd = track.scrollLeft + track.clientWidth >= track.scrollWidth - 2;
    const offsets = slides.map((s) => Math.abs(s.offsetLeft - slides[0].offsetLeft - track.scrollLeft));
    const now = atEnd ? slides.length - 1 : offsets.indexOf(Math.min(...offsets));
    thumbs.forEach((t, i) => (i === now ? t.setAttribute('aria-current', 'true') : t.removeAttribute('aria-current')));
  }, { passive: true });
  return h('div', {}, track, gallery.length > 1 && h('div', { class: 'thumbs' }, thumbs));
}

const metersApart = (a, b) => Math.hypot(
  (a[0] - b[0]) * 111320 * Math.cos((a[1] * Math.PI) / 180), (a[1] - b[1]) * 110540);

function spotsView(spots, place, dialog) {
  if (!spots.length) return null;
  const origin = [place.lng, place.lat];
  const letter = (i) => String.fromCharCode(65 + i);
  // 后端没有实测坐标时会填地点本身的坐标，这种不能当成机位点画出来
  const located = spots.map((s, i) => ({ ...s, no: letter(i) }))
    .filter((s) => Array.isArray(s.lnglat) && s.lnglat.every(Number.isFinite) && metersApart(s.lnglat, origin) > 5);
  const mapEl = h('div', { class: 'spot-map' });
  const note = h('p', { class: 'hint' }, located.length
    ? '虚线连接机位和地点，位置供参考。'
    : '这些机位没有单独的坐标，地图只标出地点位置，到现场请按描述找。');
  createSpotMap(mapEl, place, located).then((map) => {
    if (dialog.isConnected) dialog.addEventListener('close', () => map.destroy(), { once: true });
    else map.destroy();
  }).catch((err) => mapEl.replaceChildren(h('p', { class: 'map-error' }, err.message)));
  return h('section', { class: 'guide-block' }, h('h3', {}, '机位'),
    h('div', { class: 'spots' },
      h('ol', {}, spots.map((s, i) => h('li', {}, h('span', { class: 'dot' }, letter(i)),
        h('div', {}, h('strong', {}, s.name), h('p', {}, s.desc),
          s.evidence !== 'sourced' && h('small', { class: 'caveat' }, 'AI 推测，未经实地核验'))))),
      h('div', {}, mapEl, note)));
}

// 从描述里读出姿势、朝向、距离和焦段，只用来选示意图模板。
export function readPose({ title = '', how = '' }) {
  const cut = how.search(/摄影师|拍摄者|摄影者|相机/);
  const body = title + (cut > 0 ? how.slice(0, cut) : how);
  const shooter = cut >= 0 ? how.slice(cut) : how;
  const away = /背对镜头|背向镜头|背影/.test(body);
  const back = /回头|回眸|回望/.test(body);
  const elsewhere = /(看|望|目光|目视|面朝|面向|朝向)(?!镜头|向镜头)[^，。]{0,8}(海|窗|远|花|佛|水|湖|厨|日|景|前方|动作|手)|低头|侧影|侧脸/.test(body);
  const toCamera = /(看向|看着|正对|面向|直视|望向)镜头/.test(body);
  let gaze = 'camera';
  if (away && !back) gaze = 'away';
  else if (!toCamera && elsewhere) gaze = 'side';
  let figure = 'stand';
  if (/坐|桌前|筷/.test(body)) figure = 'sit';
  else if (/走|漫步|散步|拾级/.test(body)) figure = 'walk';
  else if (/倚|靠|扶/.test(body)) figure = 'lean';
  else if (/举|抬|张开|比耶|遮/.test(body)) figure = 'raise';
  const range = '(\\d+(?:\\.\\d+)?(?:\\s*[-~～–至到]\\s*\\d+(?:\\.\\d+)?)?)';
  return {
    figure, gaze, turned: away,
    pair: /情侣|两人|二人|同伴|牵手|对坐/.test(body),
    height: /俯拍|高机位|上方/.test(shooter) ? '高机位' : /蹲|低机位|低角度|仰拍|下方/.test(shooter) ? '低机位' : '',
    distance: (shooter.match(new RegExp(`${range}\\s*米`)) ?? how.match(new RegExp(`${range}\\s*米`)))?.[1] ?? '',
    focal: how.match(new RegExp(`${range}\\s*mm`, 'i'))?.[1] ?? '',
  };
}

const FIGURES = {
  stand: '<path d="M0 -56V-26M0 -48L-12 -30M0 -48L12 -30M0 -26L-8 0M0 -26L8 0"/>',
  walk: '<path d="M0 -56L2 -28M1 -48L-13 -36M1 -48L14 -34M2 -28L-13 -2M2 -28L10 -14L17 0"/>',
  sit: '<path d="M0 -44V-18M0 -36L14 -24M0 -36L-8 -20M0 -18H18V0M0 -18H14V0"/><path class="prop" d="M-12 -16H8M-10 -16V0M6 -16V0"/>',
  lean: '<path d="M-3 -56L2 -26M-2 -47L16 -38M-2 -47L-12 -30M2 -26L-6 0M2 -26L10 0"/><path class="prop" d="M17 -38V0M17 -38H30M29 -38V0"/>',
  raise: '<path d="M0 -56V-26M0 -48L-13 -66M0 -48L13 -32M0 -26L-8 0M0 -26L8 0"/>',
};
const GAZE_LABEL = { camera: '看镜头', side: '看向别处', away: '背对镜头' };

// 左侧是动作，右侧是俯视站位。插入的只有固定模板和正则取出的数字。
function poseSketch(pose) {
  const p = readPose(pose);
  const top = p.figure === 'sit' ? -52 : -64;
  const one = (x) => `<g transform="translate(${x} 118)"><circle cx="${p.figure === 'walk' ? 0 : p.figure === 'lean' ? -4 : 0}" cy="${top}" r="8"/>${FIGURES[p.figure]}</g>`;
  const person = (y) => {
    const turn = p.turned ? 180 : p.gaze === 'side' ? -50 : 0;
    const look = { camera: 180, side: 130, away: 0 }[p.gaze];
    return `<g transform="translate(286 ${y})"><ellipse rx="6" ry="13" transform="rotate(${turn})"/><circle r="6" class="fill"/>
      <g class="gaze" transform="rotate(${look})"><path d="M10 0H38M31 -5L38 0L31 5"/></g></g>`;
  };
  const el = h('div', { class: 'sketch' });
  el.innerHTML = `<svg viewBox="0 0 340 150" role="img" aria-label="示意图：${GAZE_LABEL[p.gaze]}${p.distance ? `，相距 ${p.distance} 米` : ''}">
    <path class="ground" d="M14 118H112M128 16V134"/>
    ${p.pair ? one(42) + one(84) : one(62)}
    <path class="cone" d="M172 72L286 42V102Z"/>
    <g class="cam"><rect x="148" y="62" width="18" height="20" rx="2"/><path d="M166 67L173 63V81L166 77Z"/></g>
    ${p.pair ? person(56) + person(90) : person(72)}
    <text x="62" y="140">动作</text><text x="157" y="${p.height ? 98 : 0}">${p.height}</text>
    <text x="228" y="124">${p.distance ? `${p.distance} 米` : ''}</text><text x="228" y="140">俯视站位</text>
  </svg>`;
  return { el, facts: [['视线', GAZE_LABEL[p.gaze]], ['距离', p.distance && `${p.distance} 米`], ['焦段', p.focal && `${p.focal}mm`]].filter(([, v]) => v) };
}

function posesView(poses) {
  if (!poses.length) return null;
  return h('section', { class: 'guide-block' }, h('h3', {}, '拍照姿势'),
    h('p', { class: 'hint' }, '示意图按文字描述套用模板，绿色箭头是人物视线，浅色区域是取景范围。'),
    h('ol', { class: 'poses' }, poses.slice(0, 4).map((pose, i) => {
      const { el, facts } = poseSketch(pose);
      return h('li', {}, el, h('h4', {}, `${i + 1}. ${pose.title}`), h('p', {}, pose.how),
        h('dl', {}, facts.map(([k, v]) => h('div', {}, h('dt', {}, k), h('dd', {}, v)))),
        h('small', { class: 'caveat' }, 'AI 推测，未经实地核验'));
    })));
}

function refsView(refs, name) {
  const q = (word) => encodeURIComponent(`${name} ${word}`);
  const list = refs.filter((r) => webUrl(r.url));
  const links = list.length ? list : [
    { platform: '小红书', url: `https://www.xiaohongshu.com/search_result?keyword=${q('拍照姿势')}` },
    { platform: '抖音', url: `https://www.douyin.com/search/${q('拍照姿势')}` },
    { platform: '高德', url: `https://uri.amap.com/search?keyword=${encodeURIComponent(name)}` },
  ];
  const topic = (url) => {
    try { return /机位/.test(decodeURIComponent(url)) ? '搜机位' : /姿势/.test(decodeURIComponent(url)) ? '搜姿势' : '搜地点'; } catch { return '搜索'; }
  };
  return h('section', { class: 'guide-block' }, h('h3', {}, '看同款'),
    h('div', { class: 'refs' }, links.map((r) =>
      h('a', { class: 'btn', href: r.url, target: '_blank', rel: 'noopener noreferrer' }, `${r.platform} · ${topic(r.url)}`))),
    h('p', { class: 'hint' }, '跳转到外部平台搜索，结果由对方平台提供。'));
}

export function openGuide(tripId, place, signal) {
  const body = h('div', { class: 'guide-body' });
  const dialog = h('dialog', { class: 'guide', 'aria-label': `${place.name} 拍照指南` },
    h('header', {}, h('div', {}, h('p', { class: 'eyebrow' }, '拍照指南'), h('h2', {}, place.name)),
      h('button', { type: 'button', class: 'btn', onclick: () => dialog.close() }, '关闭')), body);
  let timer;

  async function fill() {
    const began = Date.now();
    const clock = h('span', {}, '');
    body.replaceChildren(h('div', { class: 'guide-loading', role: 'status' }, h('i'),
      h('p', {}, '正在找实景图和拍照建议'), h('p', { class: 'hint' }, '第一次打开要现场整理，可能需要几十秒。', clock)));
    clearInterval(timer);
    timer = setInterval(() => { clock.textContent = `已等 ${Math.round((Date.now() - began) / 1000)} 秒`; }, 1000);
    try {
      const data = await load(tripId, place.id);
      if (!dialog.isConnected) return;
      const photo = data.photo ?? {};
      const light = [['最佳时间', photo.best_time], ['构图', photo.tips]].filter(([, v]) => v);
      body.replaceChildren(...[
        galleryView((data.gallery ?? []).filter((g) => webUrl(g.url)), place.name, signal),
        light.length > 0 && h('dl', { class: 'facts guide-block' }, light.map(([k, v]) => [h('dt', {}, k), h('dd', {}, v)])),
        posesView(photo.poses ?? []),
        spotsView(photo.spots ?? [], place, dialog),
        refsView(photo.refs ?? [], place.name),
      ].filter(Boolean));
    } catch (err) {
      if (!dialog.isConnected) return;
      body.replaceChildren(h('div', { class: 'guide-empty' }, h('p', {}, `拍照指南没有加载出来：${err.message}`),
        h('button', { type: 'button', class: 'btn', onclick: fill }, '重试')), refsView([], place.name));
    } finally {
      clearInterval(timer);
    }
  }

  dialog.addEventListener('close', () => clearInterval(timer));
  openDialog(dialog, signal);
  fill();
}

export const guideButton = (tripId, item, place, signal) => place && ['visit', 'meal'].includes(item.kind)
  && h('button', { type: 'button', class: 'btn guide-entry', onclick: () => openGuide(tripId, place, signal) }, '去看拍照姿势');
