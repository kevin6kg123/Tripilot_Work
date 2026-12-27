// 首页与生成过程页。
import { api } from './api.js';
import { h, hhmm, toast, elapsed } from './util.js';
import { itemName } from './plan.js';
import { renderDiagram } from './diagram.js';

const SAMPLES = [
  ['广州一日 · 摄影美食', '明天两个人从琶洲出发，在广州玩一天。喜欢摄影和美食，想慢慢逛，一定要去沙面，不去广州塔。预算 600 元，晚上 9 点前回到琶洲。'],
  ['广州→香港 · 两天一夜', '这周日从广州琶洲出发去香港，情侣两个人玩两天一夜，喜欢摄影和夜景，周一 19:00 前回到琶洲。'],
  ['严格返程 · 17:30 到广州南', '明天早上 9 点一个人从琶洲出发，在广州玩，喜欢历史和美食，想去陈家祠。行程终点是广州南站，17:30 前必须到。'],
];

// 能力说明
const ABILITIES = [
  ['路线时间', '来自高德路线规划，取不到时明确标注估算'],
  ['行程求解', '小规模精确求解，大规模启发式搜索'],
  ['自动核验', '9 项检查，能修的自动修，其余如实标出'],
  ['照着玩', '逐站打卡，晚了或想多玩都能重排'],
];

// 静态样例：时刻与数字取自一次真实生成的广州一日行程（2026-12-28），路线图形是抽象示意。
const PREFS = [
  ['photography', '摄影'], ['food', '美食'], ['citywalk', '城市漫步'], ['history', '历史'], ['museum', '博物馆'],
  ['nature', '自然'], ['nightview', '夜景'], ['shopping', '购物'], ['couple', '情侣'], ['family', '亲子'], ['christmas', '圣诞'],
];
const PACES = [['relaxed', '休闲'], ['normal', '适中'], ['intense', '特种兵']];

export async function renderHome(root, _param, signal) {
  document.title = 'Tripilot · 从出门到回家';
  const prefs = new Set();
  let pace = null; // 没动过的选项不提交，由后端按描述识别

  const text = h('textarea', { id: 'need', rows: 4, required: true, value: SAMPLES[0][1] });
  const tickets = h('textarea', { id: 'tickets', rows: 2, placeholder: '每行一张，例如：G1234 08:54 广州南→深圳北 09:30' });
  const travelers = h('input', { id: 'travelers', type: 'number', min: 1, max: 20, placeholder: '按描述' });
  const budget = h('input', { id: 'budget', type: 'number', min: 0, step: 50, placeholder: '按描述' });
  const paceOut = h('output', { for: 'pace' }, '按描述判断');
  const slider = h('input', {
    id: 'pace', type: 'range', min: 0, max: 2, step: 1, value: 1,
    oninput: () => { [pace, paceOut.textContent] = PACES[slider.value]; },
  });
  const submit = h('button', { class: 'btn primary large', type: 'submit' }, '生成我的完整旅行');

  async function onSubmit(e) {
    e.preventDefault();
    const need = text.value.trim();
    if (!need) { text.focus(); return; }
    const overrides = {};
    if (prefs.size) overrides.preferences = [...prefs];
    if (pace) overrides.pace = pace;
    if (travelers.value) overrides.travelers = Number(travelers.value);
    if (budget.value) overrides.budget_cny = Number(budget.value);
    if (tickets.value.trim()) overrides.tickets_text = tickets.value.trim();
    submit.disabled = true;
    try {
      const { job_id: job } = await api.plan(need, overrides);
      if (!signal.aborted) location.hash = `#/plan/${encodeURIComponent(job)}`;
    } catch (err) {
      toast(err.message);
      submit.disabled = false;
    }
  }

  const guideText = h('textarea', {
    id: 'guide-text', rows: 9, required: true, placeholder: '把攻略原文贴进来，例如：上午 9 点到陈家祠，逛一小时，然后去沙面……',
  });
  const auditSubmit = h('button', { class: 'btn primary large', type: 'submit' }, '体检并修复');
  const auditForm = h('form', {
    class: 'brief', hidden: true,
    onsubmit: async (e) => {
      e.preventDefault();
      const value = guideText.value.trim();
      if (!value) { guideText.focus(); return; }
      auditSubmit.disabled = true;
      try {
        const res = await api.audit(value);
        if (signal.aborted) return;
        if (res.job_id) location.hash = `#/plan/${encodeURIComponent(res.job_id)}`;
        else if (res.trip_id) location.hash = `#/trip/${encodeURIComponent(res.trip_id)}`;
        else throw new Error('体检没有返回结果，请稍后再试');
      } catch (err) {
        toast(err.message);
        auditSubmit.disabled = false;
      }
    },
  }, h('label', { for: 'guide-text' }, '攻略原文'), guideText,
  h('p', { class: 'hint' }, '会检查时间衔接、路线、营业时间和返程，发现问题后尝试修复，并列出改了什么。'), auditSubmit);
  const modes = h('div', { class: 'segmented modes', role: 'group', 'aria-label': '开始方式', hidden: true });
  const setMode = (audit) => {
    planForm.hidden = audit;
    auditForm.hidden = !audit;
    [...modes.children].forEach((b, i) => b.setAttribute('aria-pressed', String(audit === (i === 1))));
  };
  modes.append(h('button', { type: 'button', 'aria-pressed': 'true', onclick: () => setMode(false) }, '帮我从头排'),
    h('button', { type: 'button', 'aria-pressed': 'false', onclick: () => setMode(true) }, '我已经有攻略'));
  api.hasAudit().then((ok) => { if (!signal.aborted) modes.hidden = !ok; });

  const examples = h('section', { class: 'examples', hidden: true });
  const showcase = h('figure', { class: 'showcase' });
  const sampleDiagram = h('div', { class: 'diagram home-diagram' });
  showcase.append(h('figcaption', {}, h('span', { class: 'tag demo' }, '样例行程'), h('strong', {}, '广州 · 一日游')), sampleDiagram);
  api.trip('demo-guangzhou-1day').then((plan) => {
    if (signal.aborted) return;
    const items = plan.days[0].items;
    const list = h('ol');
    items.forEach((it, i) => {
      const stay = Math.round((Date.parse(it.end) - Date.parse(it.start)) / 60000);
      list.append(h('li', {}, h('time', {}, hhmm(it.start)), h('strong', {}, itemName(plan, it)),
        h('span', {}, it.kind === 'home' ? (i ? '到家' : '出发') : `停留 ${stay} 分钟`)));
    });
    showcase.append(list, h('p', {}, `最晚 ${hhmm(plan.request.latest_home)} 到家 · 返程余量 ${plan.metrics.return_slack_min} 分钟`));
    const resize = new ResizeObserver(() => renderDiagram(sampleDiagram, plan));
    resize.observe(sampleDiagram);
    signal.addEventListener('abort', () => resize.disconnect(), { once: true });
  }).catch(() => { sampleDiagram.textContent = '样例行程暂时无法加载'; });
  const samples = h('div', { class: 'samples', role: 'group', 'aria-label': '示例需求' }, h('span', {}, '试试'),
    SAMPLES.map(([label, need]) => h('button', {
      type: 'button', class: 'link', onclick: () => { text.value = need; text.focus(); },
    }, label)));
  const planForm = h('form', { class: 'brief', onsubmit: onSubmit },
    h('label', { for: 'need' }, '旅行需求'), text, samples,
    h('fieldset', { class: 'chips' }, h('legend', {}, '偏好'),
      PREFS.map(([key, label]) => h('button', {
        type: 'button', class: 'chip', 'aria-pressed': 'false',
        onclick: (e) => {
          const on = !prefs.has(key);
          prefs[on ? 'add' : 'delete'](key);
          e.currentTarget.setAttribute('aria-pressed', String(on));
        },
      }, label))),
    h('div', { class: 'options' },
      h('div', { class: 'field pace' },
        h('label', { for: 'pace' }, '节奏 ', paceOut), slider,
        h('div', { class: 'ends' }, h('span', {}, '休闲'), h('span', {}, '特种兵'))),
      h('div', { class: 'field' }, h('label', { for: 'travelers' }, '人数'), travelers),
      h('div', { class: 'field' }, h('label', { for: 'budget' }, '预算（元）'), budget)),
    h('details', {}, h('summary', {}, '导入车票（可选）'),
      h('label', { for: 'tickets', class: 'hint' }, '车票时间会锁定在行程里，车次仍需你在 12306 核实'), tickets),
    submit);
  root.append(h('main', { class: 'home' },
    h('header', { class: 'masthead' }, h('span', { class: 'brand' }, 'Tripilot')),
    h('div', { class: 'hero-grid' }, h('div', { class: 'hero-main' },
    h('h1', {}, '说说你想怎么玩，', h('br'), '从出门到回家一起排好'),
    modes, planForm, auditForm), showcase),
    h('ul', { class: 'abilities' }, ABILITIES.map(([name, line]) => h('li', {}, h('strong', {}, name), h('span', {}, line)))),
    examples));

  try {
    const list = await api.examples();
    if (signal.aborted || !list.length) return;
    examples.hidden = false;
    examples.append(h('h2', {}, '历史演示案例'),
      h('div', { class: 'cards' }, list.map((ex) =>
        h('a', { class: 'card', href: `#/trip/${encodeURIComponent(ex.trip_id)}` },
          h('span', { class: 'tag demo' }, '历史演示'),
          h('strong', {}, ex.title), h('span', {}, ex.subtitle)))));
  } catch (err) {
    if (!signal.aborted) toast(err.message);
  }
}

const DONE = new Set(['done', 'ok', 'success']);
const STEP_LABEL = { running: '进行中', error: '失败', warning: '需留意', pending: '等待' };

function stepDuration(step, next) {
  let ms = step.ms;
  const from = step.started_at ?? step.t;
  const to = step.ended_at ?? step.finished_at ?? next?.started_at ?? next?.t;
  if (!Number.isFinite(ms) && from && to) {
    const parse = (v) => (typeof v === 'number' ? v * 1000 : Date.parse(v));
    ms = parse(to) - parse(from);
  }
  if (!Number.isFinite(ms) || ms < 0) return '';
  return elapsed(ms);
}

// 后端的原文逐句分行，带单位的数量加重；不改写内容。
function stepDetail(detail) {
  return h('ul', { class: 'step-detail' }, detail.split('；').filter(Boolean).map((line) =>
    h('li', {}, line.split(/(\d[\d,.]*\s*(?:个|条|次|套|轮|张|天|人|分钟)|\d+\/\d+)/).map((part, i) => (i % 2 ? h('b', {}, part) : part)))));
}

export async function renderPlan(root, jobId, signal) {
  document.title = '正在生成 · Tripilot';
  const title = h('h1', {}, '正在排你的行程');
  const list = h('ol', { class: 'steps' });
  const note = h('p', { class: 'hint', role: 'status' }, '正在读取进度');
  root.append(h('main', { class: 'progress' }, h('a', { class: 'brand', href: '#/' }, 'Tripilot'), title, list, note));

  let failures = 0;
  while (!signal.aborted) {
    let job;
    try {
      job = await api.job(jobId);
      failures = 0;
    } catch (err) {
      if (err.status === 404 || ++failures >= 5) throw err;
      note.textContent = `${err.message}，正在重试`;
    }
    if (signal.aborted) return;
    if (job) {
      const steps = job.steps ?? [];
      list.replaceChildren(...steps.map((s, i) => {
        const state = DONE.has(s.status) ? 'done' : s.status in STEP_LABEL ? s.status : 'pending';
        return h('li', { class: `step ${state}` },
          h('strong', {}, s.name),
          h('span', { class: 'state' }, [STEP_LABEL[state] ?? '完成', !['running', 'pending'].includes(state) && stepDuration(s, steps[i + 1])].filter(Boolean).join(' · ')),
          s.detail && stepDetail(s.detail));
      }));
      if (job.status === 'done' && job.trip_id) {
        location.replace(`#/trip/${encodeURIComponent(job.trip_id)}`);
        return;
      }
      if (job.status === 'error') {
        title.textContent = '这次没有排成';
        note.replaceChildren(job.error || '可以调整需求后再试一次。', ' ', h('a', { href: '#/' }, '返回修改'));
        return;
      }
      note.textContent = '每一步完成后会更新在这里';
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
}
