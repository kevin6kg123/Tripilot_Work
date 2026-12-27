// 后端接口封装。页面只通过这里取数据，不读取任何 mock。
const local = path => new URL(path.slice(1), document.baseURI).href;
async function request(path, options) {
  let res;
  try {
    res = await fetch(local(path), options);
  } catch {
    throw new Error('连接不上服务，请确认后端已启动');
  }
  if (res.status === 429) throw new Error('请求较多，请稍后再试。你也可以先打开历史案例。');
  if (!res.ok) {
    let detail = '';
    try {
      const body = await res.json();
      // 后端的英文调试信息不直接给用户看
      if (typeof body.detail === 'string' && /[一-龥]/.test(body.detail)) detail = body.detail;
    } catch { /* 响应不是 JSON */ }
    const err = new Error(detail || (res.status === 404 ? '没有找到这条记录，可能已被清除' : `请求失败（${res.status}）`));
    err.status = res.status;
    throw err;
  }
  return res.json();
}

const post = (path, body) => request(path, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body ?? {}),
});

const enc = encodeURIComponent;
let configPromise;

export const api = {
  config() {
    configPromise ??= request('/api/config').catch((e) => { configPromise = undefined; throw e; });
    return configPromise;
  },
  weather: city => request(`/api/weather?city=${enc(city)}`),
  examples: () => request('/api/examples'),
  plan: (text, overrides) => post('/api/plan', { text, overrides }),
  job: (id) => request(`/api/jobs/${enc(id)}`),
  trip: (id) => request(`/api/trips/${enc(id)}`),
  replan: (tripId, now, event) => post('/api/replan', { trip_id: tripId, now, event }),
  ticket: (id, body) => post(`/api/trips/${enc(id)}/ticket`, body),
  compare: (id) => post(`/api/compare/${enc(id)}`),
  photos: (id, placeId) => request(`/api/trips/${enc(id)}/photos/${enc(placeId)}`),
  img: (url) => local(`/api/img?url=${enc(url)}`),
  audit: (text) => post('/api/audit', { text }),
  // 查接口清单而不是试探调用，未上线时控制台不会留下报错
  hasAudit: () => request('/openapi.json').then((d) => !!d.paths?.['/api/audit']?.post, () => false),
  exportUrl: (id, ext) => local(`/api/export/${enc(id)}.${ext}`),
};
