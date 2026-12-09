import {monthEnd,monthOf} from '../lib/dates';
import {esc} from '../lib/dom';
import {curInfo,fromUnits,plain,short,toUnits} from '../lib/money';
import type {PortalReport} from './portal-pages';

export function trendPoints(data:PortalReport) {
  let cumulative=0n;
  return data.series.map(point=>{
    const from=point.date.length===7?point.date+'-01':point.date;
    const end=data.granularity==='month'?monthEnd(monthOf(from)):from;
    const start=from<data.from?data.from:from;
    const to=end>data.to?data.to:end;
    cumulative+=toUnits(point.income)-toUnits(point.expense);
    return {...point,from:start,to,label:start===to?start:start+' ～ '+to,cumulative:fromUnits(cumulative)};
  });
}

export function reportTrend(data:PortalReport,show:(value:string)=>string,dimension:string) {
  const points=trendPoints(data);
  const currency=esc(data.currency??'TWD');
  const currencyLabel=currency==='TWD'?'台幣':currency;
  return `<section class="card report-trend" id="report-trend">
    <div class="finance-card-head"><div><h2 class="h2">收支趨勢</h2><p class="mu">${currency} · ${data.granularity==='month'?'每月':'每日'}</p></div>
      ${points.length?`<div class="finance-segments" aria-label="趨勢圖模式"><button type="button" class="btn sm" data-trend-mode="flows" aria-pressed="true">收入／支出</button>
      <button type="button" class="btn sm" data-trend-mode="net" aria-pressed="false">累計結餘</button></div>`:''}</div>
    ${points.length?`<div class="report-trend-readout"><b data-trend-date>${esc(points.at(-1)!.label)}</b><div data-trend-values></div></div>
    <canvas class="report-trend-canvas" aria-hidden="true"></canvas>
    <div class="report-trend-controls"><label>選擇日期<input type="range" class="report-trend-range" min="0" max="${points.length-1}" value="${points.length-1}" ${points.length===1?'disabled':''}></label>
      <button type="button" class="btn sm" data-a="report-drilldown" ${dimension} data-trend-detail>查該期明細</button></div>
    <details><summary>查看趨勢數字</summary><div class="portal-table-wrap"><table class="portal-table"><thead><tr><th>日期</th><th>收入</th><th>支出</th><th>累計結餘</th></tr></thead>
      <tbody>${points.map(point=>`<tr><td>${esc(point.label)}</td><td>${show(point.income)}</td><td>${show(point.expense)}</td><td>${show(point.cumulative)}</td></tr>`).join('')}</tbody></table></div></details>`:'<p class="mu">此期間沒有趨勢資料。</p>'}
    <div class="finance-controls report-full-period">
      <button type="button" class="btn sm" data-a="report-drilldown" ${dimension} data-type="income">查${currencyLabel}收入明細</button>
      <button type="button" class="btn sm" data-a="report-drilldown" ${dimension}>查${currencyLabel}收支明細</button></div>
    </section>`;
}

function tickIndexes(count:number,capacity:number) {
  const ticks=Math.min(count,capacity);
  return Array.from({length:ticks},(_,i)=>ticks===1?0:Math.round(i*(count-1)/(ticks-1)));
}

export type TrendSelection={mode:'flows'|'net';index:number|null};

export function mountReportTrend(host:HTMLElement,data:PortalReport,selection:TrendSelection) {
  const canvas=host.querySelector('canvas');
  if(!canvas)return;
  const ctx=canvas.getContext('2d');
  const range=host.querySelector<HTMLInputElement>('input[type=range]')!;
  const date=host.querySelector<HTMLElement>('[data-trend-date]')!;
  const values=host.querySelector<HTMLElement>('[data-trend-values]')!;
  const detail=host.querySelector<HTMLButtonElement>('[data-trend-detail]')!;
  const buttons=[...host.querySelectorAll<HTMLButtonElement>('[data-trend-mode]')];
  const points=trendPoints(data);
  const currency=data.currency??'TWD';
  const info=curInfo(currency);
  const money=(v:string)=>(v.startsWith('-')?'−':'')+info.symbol+' '+plain(v,currency,data.currency_decimals?.[currency]);
  let selected=Math.min(selection.index??points.length-1,points.length-1);
  const left=54, right=14, top=17, bottom=34;

  function draw() {
    if(!ctx||!canvas)return;
    const width=canvas.clientWidth, height=canvas.clientHeight;
    if(width<=left+right||height<=top+bottom)return;
    const scale=window.devicePixelRatio||1;
    canvas.width=Math.round(width*scale);
    canvas.height=Math.round(height*scale);
    ctx.setTransform(scale,0,0,scale,0,0);
    const colors=getComputedStyle(canvas);
    const muted=colors.getPropertyValue('--mu');
    const grid=colors.getPropertyValue('--ln2');
    const positive=colors.getPropertyValue('--finance-positive');
    const negative=colors.getPropertyValue('--finance-negative');
    const accent=colors.getPropertyValue('--ac');
    const series=selection.mode==='net'?['cumulative'] as const:['income','expense'] as const;
    const max=Math.max(0,...points.flatMap(p=>series.map(key=>Number(p[key]))));
    const min=Math.min(0,...points.flatMap(p=>series.map(key=>Number(p[key]))));
    const peak=max===min?max+1:max;
    const plotWidth=width-left-right, usable=height-top-bottom;
    const x=(i:number)=>left+plotWidth*(i+.5)/points.length;
    const y=(v:number)=>top+(peak-v)*usable/(peak-min);
    const horizontal=(pixel:number,color:string)=>{
      ctx.strokeStyle=color;ctx.beginPath();ctx.moveTo(left,pixel);ctx.lineTo(width-right,pixel);ctx.stroke();
    };
    ctx.font='11px system-ui';ctx.fillStyle=muted;ctx.textAlign='right';ctx.textBaseline='middle';
    for(let i=0;i<5;i++){
      const v=peak-(peak-min)*i/4;
      horizontal(y(v),grid);
      const tick=Math.abs(v)<10?Number(v.toFixed(data.currency_decimals?.[currency]===0||peak-min>=4?0:2)).toString():short(v);
      ctx.fillText(tick,left-8,y(v));
    }
    if(min<0&&max>0)horizontal(y(0),muted);
    ctx.strokeStyle=muted;ctx.setLineDash([4,4]);ctx.beginPath();ctx.moveTo(x(selected),top);ctx.lineTo(x(selected),height-bottom);ctx.stroke();ctx.setLineDash([]);
    if(selection.mode==='net'){
      ctx.strokeStyle=accent;ctx.lineWidth=2.5;ctx.beginPath();
      points.forEach((point,i)=>{const target=y(Number(point.cumulative));if(i===0)ctx.moveTo(x(i),target);else ctx.lineTo(x(i),target);});
      ctx.stroke();ctx.fillStyle=accent;ctx.beginPath();ctx.arc(x(selected),y(Number(points[selected].cumulative)),4,0,Math.PI*2);ctx.fill();
    }else{
      const barWidth=Math.min(24,Math.max(1,plotWidth/points.length*.31));
      points.forEach((point,i)=>{
        for(const [key,color,offset] of [['income',positive,-barWidth-1],['expense',negative,1]] as const){
          const value=Number(point[key]);
          if(value===0)continue;
          ctx.fillStyle=color;ctx.globalAlpha=i===selected?1:.72;
          ctx.fillRect(x(i)+offset,Math.min(y(0),y(value)),barWidth,Math.abs(y(value)-y(0)));
        }
      });
      ctx.globalAlpha=1;
    }
    ctx.fillStyle=muted;ctx.textAlign='center';
    const capacity=Math.max(2,Math.floor(plotWidth/(data.granularity==='month'?73:60)));
    for(const i of tickIndexes(points.length,capacity)){
      const stamp=points[i].from;
      const label=data.granularity==='month'?stamp.slice(0,7):stamp.slice(5).replace('-','/');
      const w=ctx.measureText(label).width;
      ctx.fillText(label,Math.max(left+w/2,Math.min(width-right-w/2,x(i))),height-bottom+19);
    }
  }

  function update(index:number) {
    selected=index;
    const point=points[index];
    date.textContent=point.label;
    range.value=String(index);
    range.setAttribute('aria-valuetext',point.label);
    detail.dataset.from=point.from;
    detail.dataset.to=point.to;
    const items=selection.mode==='net'?[['累計結餘',point.cumulative,'']]:[
      ['收入',point.income,'money-positive'],['支出',point.expense,'money-negative'],
    ];
    values.innerHTML=items.map(([label,value,cls])=>`<span class="${cls}">${label} <strong class="num">${esc(money(value))}</strong></span>`).join('');
    for(const option of buttons)option.setAttribute('aria-pressed',String(option.dataset.trendMode===selection.mode));
    draw();
  }

  for(const button of buttons)button.addEventListener('click',()=>{
    selection.mode=button.dataset.trendMode==='net'?'net':'flows';
    update(selected);
  });
  const choose=(index:number)=>{selection.index=index;update(index);};
  range.addEventListener('input',()=>choose(Number(range.value)));
  canvas.addEventListener('click',event=>{
    const plotWidth=canvas.clientWidth-left-right;
    if(plotWidth<=0)return;
    const index=Math.floor((event.clientX-canvas.getBoundingClientRect().left-left)/plotWidth*points.length);
    choose(Math.max(0,Math.min(points.length-1,index)));
  });
  update(selected);
  const observer=new ResizeObserver(draw);
  observer.observe(canvas);
  return ()=>observer.disconnect();
}
