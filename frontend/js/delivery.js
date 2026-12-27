import {h,hhmm,navUrl} from './util.js';
import {itemName,placeOf} from './plan.js';
import {modal} from './hub.js';
import {api} from './api.js';

function stopRow(plan,it) {
  const p=placeOf(plan,it);
  return h('details',{},h('summary',{},h('time',{},hhmm(it.start)+' – '+hhmm(it.end)),itemName(plan,it)),
    p?.address && h('p',{},p.address), p?.intro && h('p',{},p.intro),
    it.note && h('p',{},String(it.note)),
    Number.isFinite(p?.lng) && Number.isFinite(p?.lat) && h('a',{href:navUrl(p),target:'_blank',rel:'noopener noreferrer'},'在高德地图中导航 ↗'));
}

// Build offline content with text nodes. Only the fixed, local script is executable.
export function savePage(plan) {
  const page=document.implementation.createHTMLDocument(plan.title);
  page.documentElement.lang='zh-CN';
  page.head.prepend(h('meta',{charset:'utf-8'}),h('meta',{name:'viewport',content:'width=device-width,initial-scale=1'}));
  page.head.append(h('style',{},`
    body{font:16px/1.75 system-ui,sans-serif;margin:0;background:#f3f7ff;color:#142745}
    main{max-width:720px;margin:auto;padding:26px 16px}h1{font-size:30px;margin-top:6px}
    b,time,a{color:#155de8}details,aside{background:white;border-radius:15px;margin:9px 0;padding:16px}
    summary{cursor:pointer;font-weight:bold}time{display:inline-block;min-width:144px}
    label,output{display:block}output{font-weight:bold}input{width:100%;accent-color:#1767ff}
    p,small{color:#546980}button{background:#1259f9;color:white;border:none;border-radius:12px;font:inherit;padding:8px 16px}
    @media print{button,input{display:none}details{break-inside:avoid}}
  `));
  const slack=plan.metrics?.return_slack_min;
  const main=h('main',{},h('b',{},'TRIPILOT  /  随身行程'),h('h1',{},plan.title),
    h('p',{},(plan.subtitle||'')+' · '+(plan.trip_id.startsWith('demo-')?'历史案例':'行程快照')),
    h('small',{},'展开站点查看地址与导航。时间、营业和票务信息请在出发前确认，导航需要联网。'),
    Number.isFinite(slack)&&h('aside',{},h('label',{},'额外停留时间',h('input',{type:'range',min:0,max:180,step:15,value:'0',id:'extra','data-slack':slack})),
    h('output',{id:'result'}),h('small',{},'仅按原路线试算，未重新查询车次或交通。')),
    plan.days.map((day,i)=>[h('h2',{},'第 '+(i+1)+' 天　'+(day.date||'')),day.items.filter(it=>it.status!=='skipped').map(it=>stopRow(plan,it))]),
    h('button',{id:'print'},'打印行程'),h('p',{},'Tripilot · 行程数据来自高德路线规划与行程求解。AI 生成的介绍仅供参考。'));
  page.body.append(main);
  const code=page.createElement('script');
  code.textContent=`
    const el=document.getElementById('extra');
    if(el){
      el.value=0;
      function update(){
        const minutes=Number(el.dataset.slack)-Number(el.value);
        document.getElementById('result').textContent='多停留 '+el.value+' 分钟，'+(minutes>=0?'返程还剩 ':'预计超时 ')+Math.abs(minutes)+' 分钟';
      }
      el.addEventListener('input',update);update();
    }
    document.getElementById('print').onclick=()=>{document.querySelectorAll('details').forEach(d=>d.open=true);window.print()};
  `;
  page.body.append(code);
  const url=URL.createObjectURL(new Blob(['<!doctype html>',page.documentElement.outerHTML],{type:'text/html;charset=utf-8'}));
  h('a',{download:'Tripilot.html',href:url}).click();
  setTimeout(()=>URL.revokeObjectURL(url),30000);
}

export function downloads(plan) {
  modal('行程文件',h('p',{},'导出当前主方案。试算与备选预览不会写入文件。'),
    h('div',{class:'fileSet'},
    h('button',{class:'btn',onclick:()=>savePage(plan)},'交互行程 · HTML'),
    h('a',{class:'btn',href:api.exportUrl(plan.trip_id,'docx'),download:true},'旅行手册 · Word'),
    h('a',{class:'btn',href:api.exportUrl(plan.trip_id,'ics'),download:true},'导入日历 · ICS')),
    h('small',{},'HTML 可离线打开、展开站点、试算返程和打印。文件中含有行程信息，请谨慎分享。'));
}
export function monitor(plan) {
  const steps=plan.steps||[];
  const tags={parse:'需求解析',candidates:'地点检索',enrich:'地点介绍',matrix:'路网计算',optimize:'时空求解',harness:'行程核验',publish:'文件整理'};
  const body=h('div',{class:'trace'},h('p',{},'首次生成记录 · '+steps.length+' 个子任务'),
    steps.map((s,i)=>h('details',{open:i===0},h('summary',{},h('span',{},tags[s.key]||s.name),
      h('small',{},[s.status==='done'?'完成':s.status==='warning'?'提醒':s.status,Number.isFinite(s.ms)?(s.ms/1000).toFixed(1)+' 秒':''].join('  '))),
      h('p',{},s.detail||'没有更多记录'))),
    !steps.length&&h('p',{},'这份行程未保存逐步记录，可查看行程体检。'),
    h('button',{class:'btn primary',onclick:()=>downloads(plan)},'查看行程文件'));
  modal('任务监控',body).classList.add('monitorPanel');
}
