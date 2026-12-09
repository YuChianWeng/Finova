import { api } from '../api/ledger';
import { newIdempotencyKey } from '../api/client';
import { today } from '../lib/dates';
import { esc } from '../lib/dom';
import { MINUS, plain } from '../lib/money';
import { PortalCommand } from './portal-command';

type Tab='budget'|'projects'|'goals'|'recurring'|'alerts';
type Status='ok'|'warning'|'over';
export type PlanAction='budget'|'budget-remove'|'project'|'project-budget'|'project-budget-remove'|'goal'|'goal-entry'|'rule'|'rule-confirm'|'rule-skip'|'reminder-settings';
type BudgetLine={
  category:string|null;name:string;base:string;carry:string;limit:string;used:string;remaining:string;
  projected:string|null;status:Status;revision:string;effective_month:string|null;rollover:boolean;
};
export type BudgetData={month:string;currency:string;total_used:string;lines:BudgetLine[]};
type Project={
  id:string;name:string;start:string;end:string;note:string|null;status:string;stored_status:string;
  count_monthly:boolean;revision:string;lines:(BudgetLine&{currency:string})[];spent:Record<string,string>;
  days_left?:number;daily_available?:Record<string,string>;
};
export type ProjectDetail={id:string;days:number;daily:{date:string;amount:Record<string,string>}[];
  categories:Record<string,{category:string|null;name:string;amount:string}[]>};
export type Reminders={settings:{reconcile_days:number;card_days:number};revision:string;rows:{kind:string;name:string;detail:string}[]};
type Goal={
  id:string;name:string;currency:string;target:string;start_amount:string;start:string;deadline:string|null;
  mode:'manual'|'linked_account';account:string|null;status:string;note:string|null;
  current:string|null;remaining:string|null;monthly:string|null;revision:string;
  projected_date?:string|null;behind?:boolean;progress?:{date:string;amount:string}[];
  entries:{date:string;amount:string;note:string|null}[];
};
type Rule={
  id:string;name:string;frequency:string;interval:number;start:string;end:string|null;time:string;active:boolean;
  revision:string;schedule_fixed:boolean;next:string|null;due:boolean;message:string;
  weekday?:number|null;monthday?:number|null;
  template:{type:'income'|'expense';amount:string;currency:string;account_key:string;category_key:string;note:string|null}|null;
  history:{due_date:string;status:string;transaction_id:number|null;active_transaction:number|null}[];
};
export type PlanningData={
  accounts:{id:string;name:string;currency:string;balance:string|null}[];
  categories:{id:string;name:string;kind:'expense'|'income'}[];currencies:{code:string;decimals:number}[];
  projects:Project[];goals:Goal[];rules:Rule[];
};
type Draft={action:PlanAction;revision:string|null;fields:Record<string,string|boolean>;fixed?:boolean};
const statuses={ok:'預算內',warning:'已達 80%',over:'達上限／超支'} satisfies Record<Status,string>;
const tabs={budget:'月度預算',projects:'專案',goals:'存錢目標',recurring:'週期提醒',alerts:'待處理'};
const note=(value:unknown)=>String(value??'').trim()||null;
const money=(amount:string,currency:string,decimals:number)=>esc((amount.startsWith('-')?MINUS:'')+plain(amount,currency,decimals)+' '+currency);
const title:Partial<Record<PlanAction,string>>={budget:'月度預算設定',project:'專案設定','project-budget':'專案預算設定',goal:'存錢目標設定','goal-entry':'手動存入／取出',rule:'週期規則設定','reminder-settings':'提醒設定'};

export class PlanningPanel {
  private task:PortalCommand;
  private data:PlanningData|null=null;
  private budget:BudgetData|null=null;
  private tab:Tab='budget';
  private month=today().slice(0,7);
  private currency='TWD';
  private draft:Draft|null=null;
  private summary:ProjectDetail|null=null;
  private reminders:Reminders|null=null;
  private openItems=new Set<string>();

  constructor(canSend:()=>boolean,paint:()=>void,private refreshLedger:()=>void){
    this.task=new PortalCommand(canSend,paint);
  }

  reset(){
    this.task.reset();this.data=null;this.budget=null;this.draft=null;
    this.summary=null;this.reminders=null;
    this.tab='budget';this.month=today().slice(0,7);this.currency='TWD';this.openItems.clear();
  }
  async load(openAlerts=false){
    if(openAlerts&&!this.task.disabled){this.tab='alerts';this.draft=null;}
    await this.task.read(()=>this.readAll(),data=>this.apply(data));
    if(this.tab==='alerts')await this.readReminders();
  }
  retry(){return this.task.retry();}
  cancel(){if(!this.task.disabled){this.draft=null;this.task.paint();}}
  selectTab(value:string){
    if(this.task.disabled||!Object.hasOwn(tabs,value))return;
    this.tab=value as Tab;this.draft=null;this.task.paint();
    if(this.tab==='alerts')return this.readReminders();
  }
  readReminders(){return this.task.read(api.portalReminders,data=>{this.reminders=data;});}
  projectDetail(id:string){
    this.openItems.add(id);
    return this.task.read(()=>api.portalProjectDetail(id),data=>{this.summary=data;});
  }
  private readAll(){return Promise.all([api.portalPlanning(),api.portalBudget(this.month,this.currency)]);}
  private apply([data,budget]:[PlanningData,BudgetData]){this.data=data;this.budget=budget;}

  input(el:HTMLInputElement|HTMLSelectElement|HTMLTextAreaElement){
    if(el.form?.id==='plan-filter'){
      if(el.name==='month')this.month=el.value;
      if(el.name==='currency')this.currency=el.value;
      return;
    }
    if(el.form?.id!=='plan-editor'||!this.draft||!Object.hasOwn(this.draft.fields,el.name))return;
    this.draft.fields[el.name]=el instanceof HTMLInputElement&&el.type==='checkbox'?el.checked:el.value;
    if(this.draft.action==='rule'&&el.name==='kind'){
      this.draft.fields.category='';
      this.task.paint();
    }
    if(this.draft.action==='rule'&&el.name==='frequency'){
      this.draft.fields.weekday='';this.draft.fields.monthday='';this.task.paint();
    }
    if(this.draft.action==='goal'&&(el.name==='mode'||el.name==='currency')){
      this.draft.fields.account='';
      if(el.name==='mode'&&el.value==='linked_account')this.draft.fields.start_amount='0';
      this.task.paint();
    }
  }

  open(action:PlanAction,id='',category='',currency=''){
    if(this.task.disabled||!this.data||!this.budget)return;
    let next:Draft;
    const project=this.data.projects.find(row=>row.id===id);
    const goal=this.data.goals.find(row=>row.id===id);
    const rule=this.data.rules.find(row=>row.id===id);
    const cat=category||null;
    if(action==='budget'||action==='budget-remove'){
      const selected=this.budget.lines.find(line=>line.category===cat);
      const edit=Boolean(currency);
      next={action,revision:edit?selected?.revision??null:null,
            fixed:edit,fields:{month:this.budget.month,currency:this.budget.currency,category,
                    amount:edit?selected?.base??'':'',rollover:edit&&Boolean(selected?.rollover)}};
    } else if(action==='project'){
      if(id&&!project)return;
      next={action,revision:project?.revision??null,fields:{id,name:project?.name??'',start:project?.start??today(),
        end:project?.end??today(),status:project?.stored_status??'planned',count_monthly:project?.count_monthly??true,note:project?.note??''}};
    } else if(action==='project-budget'||action==='project-budget-remove'){
      if(!project)return;
      this.openItems.add(id);
      const line=project.lines.find(row=>row.category===cat&&row.currency===currency);
      next={action,revision:project.revision,fixed:Boolean(line),fields:{id,currency:currency||'TWD',category,amount:line?.base??''}};
    } else if(action==='goal'){
      if(id&&!goal)return;
      next={action,revision:goal?.revision??null,fields:{id,name:goal?.name??'',currency:goal?.currency??'TWD',target:goal?.target??'',
        start_amount:goal?.start_amount??'0',start:goal?.start??today(),deadline:goal?.deadline??'',mode:goal?.mode??'manual',
        account:goal?.account??'',status:goal?.status??'active',note:goal?.note??''}};
    } else if(action==='goal-entry'){
      if(!goal)return;
      this.openItems.add(id);
      next={action,revision:goal.revision,fields:{id,date:today(),direction:'in',amount:'',note:''}};
    } else if(action==='reminder-settings'){
      if(!this.reminders)return;
      next={action,revision:this.reminders.revision,fields:{reconcile_days:String(this.reminders.settings.reconcile_days),
        card_days:String(this.reminders.settings.card_days)}};
    } else if(action==='rule'){
      if(id&&!rule?.template)return;
      next={action,revision:rule?.revision??null,fixed:rule?.schedule_fixed,fields:{
        id,name:rule?.name??'',kind:rule?.template?.type??'expense',account:rule?.template?.account_key??'',
        category:rule?.template?.category_key??'',amount:rule?.template?.amount??'',frequency:rule?.frequency??'monthly',
        interval:String(rule?.interval??1),start:rule?.start??today(),end:rule?.end??'',time:rule?.time??'08:00',
        weekday:String(rule?.weekday??''),monthday:String(rule?.monthday??''),
        active:rule?.active??true,note:rule?.template?.note??'',
      }};
    } else if(action==='rule-confirm'||action==='rule-skip'){
      if(!rule?.template||!rule.next||!rule.due)return;
      const message=action==='rule-confirm'?
        '確認入帳 '+rule.next+'「'+rule.name+'」 '+rule.template.currency+' '+rule.template.amount+'？':'略過 '+rule.next+'「'+rule.name+'」？';
      if(window.confirm(message))void this.write({action,revision:rule.revision,fields:{id,due:rule.next}});
      return;
    } else return;
    if(action.endsWith('-remove')){
      const warning=action==='budget-remove'?'移除這個月的預算設定？若有更早的設定，將恢復沿用。':'移除此專案預算項目？';
      if(window.confirm(warning))void this.write(next);
      return;
    }
    this.draft=next;this.task.paint();
    document.getElementById('plan-editor')?.scrollIntoView({block:'center'});
  }

  async submit(form:HTMLFormElement){
    if(this.task.disabled)return;
    if(form.id==='plan-filter'){
      const fields=new FormData(form);
      this.month=String(fields.get('month'));this.currency=String(fields.get('currency'));
      this.draft=null;
      await this.task.read(()=>api.portalBudget(this.month,this.currency),value=>{this.budget=value;});
    }else if(form.id==='plan-editor'&&this.draft)await this.write(this.draft);
  }

  private write(draft:Draft){
    const {action,revision,fields}=draft;
    const body:Record<string,unknown>={...fields,idempotency_key:newIdempotencyKey(),expected_revision:revision};
    if('category' in fields)body.category=fields.category||null;
    if('id' in fields)body.id=fields.id||null;
    if('note' in fields)body.note=note(fields.note);
    if(action.endsWith('-remove')){delete body.amount;delete body.rollover;}
    if(action==='reminder-settings'){
      body.reconcile_days=Number(fields.reconcile_days);body.card_days=Number(fields.card_days);
      return this.task.write(async()=>{
        await api.portalPlanningChange(action,body);
        return api.portalReminders();
      },result=>{this.reminders=result;this.draft=null;this.task.status='已儲存提醒設定。';});
    }
    if(action==='goal'){
      body.deadline=fields.deadline||null;body.account=fields.mode==='linked_account'?fields.account||null:null;
    }else if(action==='rule'){
      body.interval=Number(fields.interval);body.end=fields.end||null;
      body.weekday=fields.weekday?Number(fields.weekday):null;
      body.monthday=fields.monthday?Number(fields.monthday):null;
    }else if(action==='goal-entry'){
      delete body.direction;
      body.amount=(fields.direction==='out'?'-':'')+String(fields.amount);
    }
    return this.task.write(async()=>{
      await api.portalPlanningChange(action,body);
      return this.readAll();
    },result=>{
      this.apply(result);this.draft=null;this.task.status='已更新規劃。';
      if(action==='project'||action==='rule-confirm')this.refreshLedger();
    });
  }

  toggle(el:HTMLDetailsElement){
    const id=el.dataset.planItem;
    if(!id||!el.isConnected)return;
    if(el.open)this.openItems.add(id);else this.openItems.delete(id);
  }

  private amount(amount:string|null,currency:string){
    const dec=this.data?.currencies.find(x=>x.code===currency)?.decimals??2;
    return amount===null?'未知':money(amount,currency,dec);
  }
  private button(action:PlanAction,label:string,id='',category='',currency=''){
    return `<button type="button" class="btn sm" data-a="planning-open" data-action="${action}" data-id="${esc(id)}"
      data-category="${esc(category)}" data-currency="${esc(currency)}" ${this.task.disabled?'disabled':''}>${label}</button>`;
  }

  render(online:boolean){
    if(!online)return '<section class="card"><p>連線後可讀取預算、專案、存錢目標及週期提醒。</p></section>';
    const disabled=this.task.disabled?'disabled':'';
    const navigation=`<section class="card"><div class="portal-actions" aria-label="規劃項目">${Object.entries(tabs).map(([key,label])=>
      `<button type="button" class="btn" data-a="planning-tab" data-key="${key}" aria-pressed="${this.tab===key}" ${disabled}>${label}</button>`).join('')}</div>
      <p role="status">${esc(this.task.status)}</p>${this.task.uncertain?
      `<button class="btn" data-a="planning-retry" ${this.task.busy?'disabled':''}>重試原規劃請求</button>`:''}</section>`;
    if(!this.data||!this.budget)return navigation+`<section class="card"><button class="btn" data-a="planning-load" ${disabled}>讀取規劃資料</button></section>`;
    const content=this.tab==='budget'?this.renderBudget(this.budget):this.tab==='projects'?this.renderProjects(this.data.projects):this.tab==='goals'?this.renderGoals(this.data.goals):this.tab==='alerts'?this.renderReminders():this.renderRules(this.data.rules);
    return navigation+(this.draft?this.renderEditor(this.draft,disabled):'')+content;
  }

  private renderReminders(){
    const links:Record<string,string>={reconcile:'reconcile',opening:'settings/accounts/opening',card:'settings/card-statements',category:'transactions',obligation:'settings/receivables',notification:'settings/notification-drafts'};
    const tabs:Record<string,string>={budget:'budget',goal:'goals',recurring:'recurring'};
    const rows=this.reminders?.rows??[];
    const disabled=this.task.disabled?'disabled':'';
    return `<section class="card"><h2 class="h2">待處理提醒</h2>
      <div class="portal-actions"><button class="btn" data-a="planning-reminders" ${disabled}>更新提醒</button>
      ${this.reminders?this.button('reminder-settings','提醒設定'):''}</div>
      ${rows.length?`<ul class="portal-simple-list">${rows.map(row=>`<li><div><b>${esc(row.name)}</b><small>${esc(row.detail)}</small></div>
      ${links[row.kind]?`<a class="btn sm" href="/finance/${links[row.kind]}">查看</a>`:
      tabs[row.kind]?`<button class="btn sm" data-a="planning-tab" data-key="${tabs[row.kind]}">查看</button>`:''}</li>`).join('')}</ul>`:
      this.reminders?'<p>目前沒有待處理提醒。</p>':''}</section>`;
  }

  private renderBudget(b:BudgetData){
    const options=this.data!.currencies.map(c=>`<option value="${esc(c.code)}" ${c.code===this.currency?'selected':''}>${esc(c.code)}</option>`).join('');
    return `<section class="card"><h2 class="h2">月度預算</h2>
      <form id="plan-filter" class="portal-edit"><fieldset ${this.task.disabled?'disabled':''}>
        <label>預算月份<input class="in" type="month" name="month" value="${esc(this.month)}" required></label>
        <label>幣別<select class="in" name="currency">${options}</select></label><button class="btn">查看預算</button></fieldset></form>
      <p>${esc(b.month)} 已用 <strong class="num">${this.amount(b.total_used,b.currency)}</strong></p>
      ${!b.lines.some(line=>line.category===null)?'<p>這個月尚未設定總預算。</p>':''}
      ${this.button('budget','設定月總／分類預算')}
      <ul class="portal-simple-list">${b.lines.map(line=>this.renderLimit(line,b.currency,'',b.month)).join('')}</ul></section>`;
  }
  private renderLimit(line:BudgetLine,currency:string,project='',month=''){
    const shown=this.amount.bind(this);
    return `<li><div><b>${esc(line.name)} · ${esc(currency)}</b>
      <small>${statuses[line.status]} · 已用 ${shown(line.used,currency)} · 剩餘 ${shown(line.remaining,currency)}</small>
      <small>設定 ${shown(line.base,currency)}${line.rollover?' · 結轉 '+shown(line.carry,currency):''}${line.projected!==null?' · 月底預估 '+shown(line.projected,currency):''}</small>
      ${line.effective_month?`<small>設定生效月份 ${esc(line.effective_month)}</small>`:''}
      <div class="portal-actions">${this.button(project?'project-budget':'budget','修改預算',project,line.category??'',currency)}
        ${(project||month===line.effective_month)?this.button(project?'project-budget-remove':'budget-remove','移除預算',project,line.category??'',currency):''}</div></div></li>`;
  }
  private renderProjects(projects:Project[]){
    const label:Record<string,string>={planned:'規劃中',active:'進行中',closed:'已結束',archived:'已封存'};
    return `<section class="card"><h2 class="h2">專案與預算</h2>${this.button('project','新增專案')}</section>`+
      projects.map(p=>`<details class="card" data-plan-item="${esc(p.id)}" ${this.openItems.has(p.id)?'open':''}>
      <summary>${esc(p.name)} · ${esc(label[p.status]??p.status)}</summary>
      <p>${esc(p.start)} — ${esc(p.end)} · ${p.count_monthly?'計入月度預算':'獨立於月度預算'}</p>
      ${p.note?`<p>${esc(p.note)}</p>`:''}
      <p>專案支出 ${Object.entries(p.spent).map(([currency,value])=>this.amount(value,currency)).join(' · ')||'目前無支出'}</p>
      ${Object.entries(p.daily_available??{}).map(([code,value])=>`<p>還有 ${p.days_left} 天 · 每日可用 ${this.amount(value,code)}</p>`).join('')}
      <div class="portal-actions">${this.button('project','修改專案',p.id)}${this.button('project-budget','設定專案預算',p.id)}
        <button class="btn sm" data-a="planning-project-detail" data-id="${esc(p.id)}" ${this.task.disabled?'disabled':''}>查看支出摘要</button>
        <button class="btn sm" data-a="planning-project-search" data-id="${esc(p.id)}" data-start="${esc(p.start)}" data-end="${esc(p.end)}" ${this.task.disabled?'disabled':''}>查看專案紀錄</button></div>
      <ul class="portal-simple-list">${p.lines.map(line=>this.renderLimit(line,line.currency,p.id)).join('')}</ul>
      ${this.summary?.id===p.id?this.renderProjectDetail(this.summary):''}</details>`).join('');
  }
  private renderProjectDetail(detail:ProjectDetail){
    return `<section><h3>支出摘要</h3>${Object.entries(detail.categories).map(([currency,items])=>
      `<h4>${esc(currency)} 分類</h4><ul class="portal-simple-list">${items.map(item=>`<li><span>${esc(item.name)}</span><strong>${this.amount(item.amount,currency)}</strong></li>`).join('')}</ul>`).join('')}
      <h4>每日支出</h4>${detail.days>90?'<p>顯示最後 90 個有支出的日期。</p>':''}
      <ul class="portal-simple-list">${detail.daily.map(day=>`<li><span>${esc(day.date)}</span><strong>${Object.entries(day.amount).map(([code,value])=>this.amount(value,code)).join(' · ')}</strong></li>`).join('')}</ul>
      ${detail.days?'':'<p>目前沒有支出。</p>'}</section>`;
  }
  private renderGoals(goals:Goal[]){
    return `<section class="card"><h2 class="h2">存錢目標</h2>${this.button('goal','新增目標')}</section>`+
      goals.map(g=>{
        const mode=g.mode==='manual'?'手動進度':this.data!.accounts.find(a=>a.id===g.account)?.name??'連結帳戶';
        const done=(g.current===null)?0:Math.min(1,Math.max(0,Number(g.current)/Number(g.target)));
        return `<details class="card" data-plan-item="${esc(g.id)}" ${this.openItems.has(g.id)?'open':''}><summary>${esc(g.name)} · ${g.status==='archived'?'已封存':g.status==='achieved'?'已達成':'進行中'}</summary>
          <p>${esc(mode)} · ${this.amount(g.current,g.currency)} ／ ${this.amount(g.target,g.currency)}</p>
          <progress value="${done}" max="1" aria-label="目標進度"></progress>
          <p>還差 ${this.amount(g.remaining,g.currency)}${g.deadline?' · 期限 '+esc(g.deadline):''}${g.monthly!==null?' · 每月需存 '+this.amount(g.monthly,g.currency):''}</p>
          ${g.projected_date?`<p>依目前進度預計達成 ${esc(g.projected_date)}${g.behind?' · 晚於期限':''}</p>`:g.behind?'<p>已到期限，進度仍不足。</p>':''}
          ${g.progress?.length?`<details><summary>查看累積進度</summary><ul class="portal-simple-list">${g.progress.map(point=>`<li><span>${esc(point.date)}</span><strong>${this.amount(point.amount,g.currency)}</strong></li>`).join('')}</ul></details>`:''}
          ${g.note?`<p>${esc(g.note)}</p>`:''}
          <div class="portal-actions">${this.button('goal','修改目標',g.id)}${g.mode==='manual'&&g.status==='active'?this.button('goal-entry','記錄存入／取出',g.id):''}</div>
          ${g.entries.length?`<ul class="portal-simple-list">${g.entries.map(e=>`<li><div><b>${esc(e.date)}</b><small>${esc(e.note??'')}</small></div><span>${this.amount(e.amount,g.currency)}</span></li>`).join('')}</ul>`:''}</details>`;
      }).join('');
  }

  private renderRules(rules:Rule[]){
    const latest=rules.filter(rule=>rule.due&&rule.active).length;
    return `<section class="card"><h2 class="h2">週期交易與提醒</h2><p>${latest} 條規則已到期，可逐筆確認或略過。</p>${this.button('rule','新增週期規則')}</section>`+
      rules.map(rule=>{
        const template=rule.template;
        const account=this.data!.accounts.find(a=>a.id===template?.account_key)?.name??'原帳戶';
        const cat=this.data!.categories.find(c=>c.id===template?.category_key)?.name??'原分類';
        return `<section class="card"><h3>${esc(rule.name)}</h3>
          <p>${rule.active?'啟用':'暫停'}${rule.next?' · '+(rule.due?'待確認 ':'下次 ')+esc(rule.next)+' '+esc(rule.time):''}</p>
          ${template?`<p>${template.type==='expense'?'支出':'收入'} · ${this.amount(template.amount,template.currency)} · ${esc(account)} · ${esc(cat)}</p>`:''}
          ${rule.message?`<p>${esc(rule.message)}</p>`:''}<div class="portal-actions">${template?this.button('rule','修改週期規則',rule.id):''}
          ${rule.due&&!rule.message?this.button('rule-confirm','確認週期入帳',rule.id):''}
          ${rule.due?this.button('rule-skip','略過這一期',rule.id):''}</div>
          ${rule.history.length?`<ul class="portal-simple-list">${rule.history.map(item=>`<li><b>${esc(item.due_date)}</b><span>${item.status==='skipped'?'已略過':item.active_transaction?'已入帳 #'+item.active_transaction:'原交易已刪除'}</span></li>`).join('')}</ul>`:''}</section>`;
      }).join('');
  }

  private renderEditor({action,fields,fixed}:Draft,disabled:string){
    const get=(key:string)=>esc(String(fields[key]??''));
    const input=(key:string,label:string,type='text',required=true)=>
      `<label>${label}<input class="in" name="${key}" type="${type}" value="${get(key)}" ${required?'required':''}></label>`;
    const select=(key:string,label:string,options:[string,string][],readOnly=false)=>
      `<label for="plan-edit-${key}">${label}</label><select class="in" id="plan-edit-${key}" name="${key}" ${readOnly?'disabled':''}>
        ${options.map(([value,text])=>`<option value="${esc(value)}" ${fields[key]===value?'selected':''}>${esc(text)}</option>`).join('')}</select>`;
    const toggle=(key:string,label:string)=>`<label><input type="checkbox" name="${key}" ${fields[key]?'checked':''}> ${label}</label>`;
    const currencies=this.data!.currencies.map(cur=>[cur.code,cur.code] as [string,string]);
    const categories:[string,string][]=[['','總預算'],...this.data!.categories.filter(c=>c.kind==='expense').map(c=>[c.id,c.name] as [string,string])];
    if(fields.category&&!categories.some(row=>row[0]===fields.category))categories.push([String(fields.category),'原分類（已隱藏）']);
    let body='';
    if(action==='budget'||action==='project-budget'){
      const editLine=Boolean(fixed);
      body=(action==='budget'?`<p>${get('month')} · ${get('currency')}</p>`:select('currency','幣別',currencies,editLine))+
        select('category','預算分類',categories,editLine)+input('amount','設定金額')+
        (action==='budget'?toggle('rollover','結轉上月未用完額度'):'');
    } else if(action==='project'){
      body=input('name','專案名稱')+input('start','開始日期','date')+input('end','結束日期','date')+
        select('status','狀態',[['planned','依日期進行'],['active','進行中'],['closed','已結束'],['archived','已封存']])+
        toggle('count_monthly','將專案支出計入月度預算')+input('note','備註','text',false);
    } else if(action==='goal'){
      const fixed=Boolean(fields.id);
      const accounts:[string,string][]=[['','請選擇帳戶'],...this.data!.accounts.filter(a=>
        a.currency===fields.currency&&(a.balance!==null||a.id===fields.account)).map(a=>[a.id,a.name] as [string,string])];
      if(fields.account&&!accounts.some(row=>row[0]===fields.account))accounts.push([String(fields.account),'原連結帳戶']);
      body=input('name','目標名稱')+select('currency','幣別',currencies,fixed)+input('target','目標金額')+
        (fixed?`<p>開始日期 ${get('start')}</p>`:input('start','開始日期','date'))+
        input('deadline','目標期限','date',false)+select('mode','進度來源',[['manual','手動存入／取出'],['linked_account','連結帳戶餘額']],fixed)+
        (fields.mode==='manual'?(fixed?`<p>起始金額 ${get('start_amount')}</p>`:input('start_amount','起始金額')):select('account','連結帳戶',accounts,fixed))+
        select('status','狀態',[['active','進行中'],['achieved','已達成'],['archived','已封存']])+input('note','備註','text',false);
    } else if(action==='rule'){
      const accounts:[string,string][]=[['','請選擇帳戶'],...this.data!.accounts.map(a=>[a.id,a.name+' · '+a.currency] as [string,string])];
      const ruleCategories:[string,string][]=[['','請選擇分類'],...this.data!.categories.filter(c=>c.kind===fields.kind).map(c=>[c.id,c.name] as [string,string])];
      if(fields.account&&!accounts.some(a=>a[0]===fields.account))accounts.push([String(fields.account),'原帳戶']);
      if(fields.category&&!ruleCategories.some(c=>c[0]===fields.category))ruleCategories.push([String(fields.category),'原分類']);
      body=input('name','規則名稱')+select('kind','類型',[['expense','支出'],['income','收入']])+
        select('account','帳戶',accounts)+select('category','分類',ruleCategories)+input('amount','帳戶原幣金額')+
        select('frequency','頻率',[['daily','每日'],['weekly','每週'],['monthly','每月'],['yearly','每年']],Boolean(fixed))+
        select('interval','間隔',Array.from({length:12},(_,i)=>[String(i+1),String(i+1)]),Boolean(fixed))+
        (fields.frequency==='weekly'?select('weekday','固定星期',[['','沿用開始日'],...['一','二','三','四','五','六','日'].map((day,index)=>[String(index+1),'星期'+day] as [string,string])],Boolean(fixed)):
          fields.frequency==='monthly'||fields.frequency==='yearly'?select('monthday','固定日期',[['','沿用開始日'],...Array.from({length:31},(_,i)=>[String(i+1),i===30?'月底':String(i+1)+' 日'] as [string,string])],Boolean(fixed)):'')+
        (fixed?`<p>開始日期 ${get('start')}</p>`:input('start','開始日期','date'))+
        input('end','結束日期','date',false)+input('time','提醒時間','time')+toggle('active','啟用')+input('note','備註','text',false);
    } else if(action==='reminder-settings'){
      body=input('reconcile_days','幾天未核對後提醒','number')+input('card_days','繳款前幾天提醒','number');
    } else if(action==='goal-entry'){
      body=select('direction','方向',[['in','存入'],['out','取出']])+input('amount','金額')+
        input('date','日期','date')+input('note','備註','text',false);
    }
    return `<section class="card"><h2 class="h2">${title[action]??''}</h2>
      <form id="plan-editor" class="portal-edit"><fieldset ${disabled}>${body}<div class="portal-actions">
      <button class="btn p">儲存規劃</button><button class="btn" type="button" data-a="planning-cancel">取消</button></div></fieldset></form></section>`;
  }
}
