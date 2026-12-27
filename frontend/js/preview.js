import {h,hhmm} from './util.js';
import {api} from './api.js';
import {createMap} from './map.js';
import {mapData,itemName,placeOf} from './plan.js';
import {modal} from './hub.js';

// Replay saved evidence, without launching another planning job.
export async function preview(){
  const body=h('div',{class:'demoFlow'},'正在打开广州案例…');
  const dialog=modal('广州一日游 · 模板预览',body);
  dialog.classList.add('demoDialog');
  let plan;
  try {plan=await api.trip('demo-guangzhou-1day');}
  catch(e){body.textContent=e.message;return;}
  if(!dialog.open)return;
  const steps=plan.steps||[];
  const items=plan.days[0].items;
  const request=plan.request.raw_text;
  let index=0,timer,map,active=0;
  const details=h('p',{class:'stepNote','aria-live':'polite'});
  const status=h('small');
  const progress=h('progress',{max:steps.length,value:1});
  const controls=h('button',{class:'btn',onclick:()=>timer?pause():play()});
  const list=h('div',{class:'eventList'},steps.map((s,i)=>h('button',{onclick:()=>{pause();jump(i)}},String(i+1).padStart(2,'0')+'　'+s.name)));
  const left=h('section',{class:'conversation'},h('strong',{},'示例会话'),h('p',{class:'question'},request),
    h('div',{class:'modeRow'},h('b',{},'执行过程'),status),progress,list,details,
    h('div',{class:'demoButtons'},controls,h('button',{class:'btn',onclick:()=>{pause();jump(steps.length-1)}},'看结果')));
  const mapBox=h('div',{class:'demoMap'});
  const label=h('div',{class:'mapLabel'},'在地图上点选站点，查看到达时间');
  const stops=h('div',{class:'demoStops'},items.map(it=>h('button',{onclick:()=>{pause();tab(0);select(it.id,true)}},
    h('time',{},hhmm(it.start)),itemName(plan,it))));
  const range=h('input',{type:'range',min:0,max:150,step:15,value:0,'aria-label':'额外停留分钟数'});
  const outcome=h('strong');
  function calculate(){
    const slack=plan.metrics.return_slack_min-Number(range.value);
    outcome.textContent='多停留 '+range.value+' 分钟，'+(slack<0?'预计超时 ':'返程还剩 ')+Math.abs(slack)+' 分钟';
    outcome.style.color=slack<0?'var(--fail)':'var(--teal)';
  }
  range.oninput=calculate;calculate();
  const trial=h('div',{class:'demoTrial'},h('h3',{},'几点必须回到琶洲？'),
    h('p',{},'预计 '+hhmm(items.at(-1).end)+' 抵达，最晚 '+hhmm(plan.request.latest_home)+' 到家。'),
    outcome,range,h('small',{},'保持原有交通耗时试算。打开工作台可调整具体站点并核验。'));
  const panels=[h('div',{class:'demoMapPane'},label,mapBox),stops,trial];
  const tabs=h('div',{class:'segmented'},['路线地图','逐站清单','返程试算'].map((s,i)=>h('button',{onclick:()=>{pause();tab(i)}},s)));
  const right=h('section',{class:'sandbox'},tabs,panels,h('div',{class:'demoButtons'},
    h('button',{class:'btn',onclick:()=>{
      try{sessionStorage.setItem('tripilot.prefill',request);}catch{}
      dialog.close();location.hash='#/';
    }},'用这个模板'),h('a',{class:'btn primary',href:'#/trip/'+plan.trip_id},'打开工作台 →')));
  body.replaceChildren(left,right);
  function select(id,fly=false){
    const it=items.find(v=>v.id===id);if(!it)return;
    label.textContent=hhmm(it.start)+'　'+itemName(plan,it)+'　'+(placeOf(plan,it)?.district||'');
    map?.select(id,fly);
  }
  function tab(i){
    active=i;
    panels.forEach((v,k)=>v.hidden=i!==k);
    Array.from(tabs.children).forEach((v,k)=>v.setAttribute('aria-pressed',String(i===k)));
    if(i===0)requestAnimationFrame(()=>window.dispatchEvent(new Event('resize')));
  }
  function jump(i){
    index=i;
    const step=steps[i];
    status.textContent='历史回放　'+(i+1)+' / '+steps.length;
    details.textContent=step.detail.replace(/trip-[a-f0-9]+/g,'');
    progress.value=i+1;
    Array.from(list.children).forEach((v,k)=>v.setAttribute('aria-pressed',String(i===k)));
    if(i===steps.length-1)pause();
  }
  function pause(){clearInterval(timer);timer=null;controls.textContent=index===steps.length-1?'重新回放':'继续回放';}
  function play(){
    if(index===steps.length-1)jump(0);
    controls.textContent='暂停';
    timer=setInterval(()=>jump(index+1),2400);
  }
  dialog.addEventListener('close',()=>{pause();map?.destroy()},{once:true});
  tab(0);jump(0);
  if(matchMedia('(prefers-reduced-motion:reduce)').matches)pause();else play();
  try{
    const created=await createMap(mapBox,{onSelect:id=>select(id)});
    if(!dialog.open){created.destroy();return;}
    map=created;
    const data=mapData(plan,items);
    map.render(data.stops,data.legs);
    if(active===0)select(items[1].id);
  }catch(e){mapBox.replaceChildren(h('p',{},e.message+'，仍可查看逐站清单。'));}
}
