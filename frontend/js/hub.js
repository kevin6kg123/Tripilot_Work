import {h, toast} from './util.js';
import {api} from './api.js';

const nav = [['','首页'],['templates','模板中心'],['tasks','任务中心'],['tools','MCP 工具']];
const key = 'tripilot.tasks.v2';
const base = 'https://www.geolearn.help/Tripilot/';
const read = () => { try {return JSON.parse(localStorage.getItem(key)) || [];} catch {return [];} };
export function remember(id,title,route='trip',replace=null) {
  if (id.startsWith('demo-')) return;
  const rows = read().filter(r=>r.id!==id && r.id!==replace);
  try {localStorage.setItem(key, JSON.stringify([{id,title,route,time:new Date().toLocaleString('zh-CN')},...rows].slice(0,20)));} catch {}
}
export function head(active='') {
  return h('header',{class:'skyhead'},h('nav',{},
    h('a',{class:'brand',href:'#/'},'Tripilot'),
    ...nav.map(([slug,title])=>h('a',{href:'#/'+slug,'aria-current':slug===active?'page':null},title)),
    h('a',{class:'outside',href:base},'作品主页 ↗')));
}
export function modal(title,...content){
  const dlg=h('dialog',{class:'skyDialog'});
  dlg.append(h('header',{},h('h2',{},title),h('button',{type:'button','aria-label':'关闭', onclick:()=>dlg.close()},'×')),...content);
  document.body.append(dlg);
  dlg.onclose=()=>dlg.remove();
  dlg.onclick=e=>{
    const bounds=dlg.getBoundingClientRect();
    if(e.target===dlg && (e.clientX<bounds.left||e.clientX>bounds.right||e.clientY<bounds.top||e.clientY>bounds.bottom))dlg.close();
  };
  const onRoute=()=>dlg.close();
  window.addEventListener('hashchange',onRoute,{once:true});
  dlg.addEventListener('close',()=>window.removeEventListener('hashchange',onRoute),{once:true});
  dlg.showModal();
  return dlg;
}
export function tour(text){
  const box=h('div',{class:'tour'});
  const dlg=modal('快速上手',box);
  function step(i){
    const [title,line]=[['先说什么时候回家','写下起点、想去的地方和最晚到家时间。已买车票可以在「更多条件」里补充。'],['拖动一次，看看还能玩多久','在工作台拖动蓝线上黄色的停留点，先试算时间，再确认重排。演示行程会自动另存。']][i];
    box.replaceChildren(h('small',{},i+1+' / 2'),h('h3',{},title),h('p',{},line),
    h('button',{class:'btn primary',onclick:()=>{if(!i)step(1);else{dlg.close();location.hash='#/trip/demo-guangzhou-1day'}}},i?'打开广州示例':'下一步'),
    h('button',{class:'btn',onclick:()=>{dlg.close();text.focus()}},'自己填写'));
  }
  step(0);
}
export function cases(){
  return h('div',{class:'caseRow'},[
    ['demo-guangzhou-1day','城市漫游','广州一日游','从琶洲去沙面，晚上九点前到家'],
    ['demo-gz-sz-2day','跨城高铁','广深两天一夜','往返车次、酒店与深圳夜景'],
    ['demo-audit','攻略体检','这份攻略走得通吗？','查看九处路段冲突如何修复']
  ].map(([id,tag,title,sub],i)=>h('a',{class:'skyCase',href:'#/trip/'+id},h('small',{},tag),h('strong',{},title),h('span',{},sub),h('b',{},'↗'))));
}
export async function renderHub(root,active){
  const title=nav.find(([slug])=>slug===active)[1];
  document.title=title+' · Tripilot';
  const body=h('main',{class:'hub'},h('h1',{},title));
  root.append(head(active),body);
  if(active==='templates'){
    body.append(h('p',{},'选择一份历史行程进入工作台。你可以先试算，再决定是否调整。'),h('button',{class:'btn primary replayButton',onclick:async()=>{const {preview}=await import('./preview.js');preview()}},'▶  回放广州规划过程'),cases(),
      h('h2',{},'用自己的条件再排一遍'),
      h('p',{},'模板只填写需求，不自动发送。请先确认日期与出发地点。'),
      ...['明天从琶洲出发去广州老城区，两人预算 600 元，喜欢拍照和粤菜，21:00 前到家。','周六早上从广州去深圳，两天一夜，喜欢看海和夜景，周日 19:00 前回到广州琶洲。','明天上午 9 点从广州琶洲出发，想逛陈家祠，17:30 前必须到广州南站。'].map(t=>
        h('button',{class:'historyItem fillTemplate',onclick:()=>{sessionStorage.setItem('tripilot.prefill',t);location.hash='#/'}},t,h('b',{},'填入需求 →'))));
    return;
  }
  if(active==='tasks'){
    const rows=read();
    body.append(h('p',{},'最近 20 个任务的入口只保存在此浏览器。清空列表不会删除服务器中的行程。'),
    ...rows.map(r=>h('a',{class:'historyItem',href:'#/'+r.route+'/'+encodeURIComponent(r.id)},h('strong',{},r.title),h('span',{},r.time+'　→'))),
    rows.length?h('button',{class:'btn',onclick:()=>{localStorage.removeItem(key);root.replaceChildren();renderHub(root,active)}},'清空本机列表'):h('h2',{},'还没有旅行任务'),
    h('a',{class:'btn primary',href:'#/'},'新建行程'));
    return;
  }
  const url=base+'mcp';
  const config=JSON.stringify({mcpServers:{tripilot:{type:'http',url}}},null,2);
  body.append(h('p',{},'将下面的 Streamable HTTP 地址添加到支持 MCP 的客户端。独立开发，尚未在千舆上架。'),
    h('section',{},h('strong',{},url),h('pre',{},config),
    h('button',{class:'btn primary',onclick:async()=>{try{await navigator.clipboard.writeText(config);toast('已复制配置')}catch{toast('请直接选中配置复制')}}},'复制配置')),
    h('a',{class:'btn',href:'https://github.com/kevin6kg123/Tripilot_Work/tree/main/skills/tripilot',target:'_blank',rel:'noopener'},'查看旅行 Skill ↗'),
    h('h2',{},'工具清单'),h('p',{},'trip_examples　列出历史案例与交互入口'),
    h('p',{},'trip_itinerary　读取逐站时间表和核验指标'),
    h('p',{},'check_return　试算多停留一会儿是否影响到家时间'),
    h('a',{class:'btn',href:'#/trip/demo-guangzhou-1day'},'打开交互结果 →'));
}
export function showWeather(city){
  const box=h('div',{},'正在查询高德天气…');
  modal(city+' · 近期天气',box,h('small',{},'来源：高德 MCP · maps_weather。历史案例日期可能与预报不同。'));
  api.weather(city).then(data=>{
    box.replaceChildren(...data.forecasts.map(f=>h('p',{class:'forecast'}, h('b',{},f.date.slice(5)),h('span',{},f.dayweather===f.nightweather?f.dayweather:f.dayweather+'转'+f.nightweather),h('span',{},f.nighttemp+' – '+f.daytemp+' °C'))));
  }).catch(e=>box.textContent=e.message);
}
