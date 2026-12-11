/* Private owner portal: one origin, original ledger and durable create queue. */
import "./styles.css";
import "./ios-pwa.css";
import "./finance-portal.css";
import type { Catalog, CreateTransactionRequest, CreateTransferRequest, Transaction } from "./types/ledger";
import type { HistoryPage, HistoryQuery, SearchFacets, PortalCapabilities, PortfolioValue } from './types/portal';
import { $, $$, esc, ic, store } from "./lib/dom";
import { fmt, setCurrencies,calc,curInfo } from "./lib/money";
import { app, catLabel, findCat } from "./state";
import { actions, effTheme, startEvents } from "./app";
import { current, navigate, startRouter } from "./router";
import { api } from "./api/ledger";
import { LedgerError } from "./api/client";
import { checkOwner, connectTrustedDevice, lockOwner, loginOwner, logoutOwner, ownerActive, ownerChange } from "./api/owner";
import * as queue from "./api/offline";
import { bindPrivateEntry, privateEntryNetwork, nextPrivateEntry, entryState, openEntry, renderEntry, setPrivateEntry, setPrivatePolicy } from "./ui/entry";
import { bindPullToRefresh } from "./ui/ptr";
import { accountDirectory, accountRows, calendar, cashDetail, cashGroups, cashRow, dateMonths,
  isCashExpense, isPortalTransaction, loading, missingHistory, privateNav, readFailure, recentScope, RECENT_LIMIT, type Tab } from "./ui/private-ledger";
import {searchFields,searchSummary,reportRows,formQuery} from './ui/search-pages';
import {BulkEditor} from './ui/bulk-edit';
import { addDays, monthOf, monthStart, today, weekStart } from "./lib/dates";
import { emptyState } from "./ui/components";
import {accountList,accountsPage,accountManagement,balanceForm,type AccountsData,type AccountDraft,type BalancePreview} from './ui/account-pages';
import {PortalCommand} from './ui/portal-command';
import {portfolioValueRow,portfolioValueContent} from './ui/portfolio-value';
import {mountReportTrend,type TrendSelection} from './ui/report-trend';
let accountsData:AccountsData|null=null,accountDraft:AccountDraft|null=null,balanceDraft:AccountDraft|null=null,balancePreview:BalancePreview|null=null;
let accountBusy=false,accountUncertain=false,accountMessage='',accountTurn=0;
let accountRequest:{path:string;body:Record<string,unknown>}|null=null,previewInputs:Record<string,unknown>|null=null;
const archivedAccountsPreference='finova-hide-archived-accounts';
let hideArchivedAccounts=store.get(archivedAccountsPreference)==='1';
const accountRoutes=['accounts','settings-accounts','opening','reconcile','account-tools','account-cleanup'];
let portfolioValue: PortfolioValue|null = null;
const portfolioCommand = new PortalCommand(
  () => canSend() && current().name === 'accounts' && !detail && !historyOpen && !!capabilities?.features.portfolio_value,
  () => {
    const card = $('#portfolio-value');
    if (!card || !portfolioCommand.canSend()) return;
    const content = portfolioValueContent(portfolioValue, app.online, !!portfolioCommand.status);
    if (card.innerHTML !== content) card.innerHTML = content;
  },
);
const loadPortfolioValue = () => portfolioCommand.read(api.portalPortfolioValue, value => { portfolioValue = value; });
function resetPortfolioValue() {
  portfolioCommand.reset();
  portfolioValue = null;
}
import {AccountTools} from './ui/account-tools';
import {AccountCleanup} from './ui/account-cleanup';
import {OrganizationPanel} from './ui/organization';
import {CardPanel} from './ui/card-panel';
import {FxPanel} from './ui/fx-panel';
import {PlanningPanel,type BudgetData,type Reminders,type PlanAction} from './ui/planning-panel';
import {RecordExtrasPanel} from './ui/record-extras';
import {ObligationsPanel} from './ui/obligations';
import {NotificationDraftsPanel} from './ui/notification-drafts';
const recordExtras=new RecordExtrasPanel(()=>canSend()&&!!detail?.item,()=>paint());
const obligations=new ObligationsPanel(()=>canSend()&&current().name==='obligations',()=>paint(),()=>void readLedger());
const notificationDrafts=new NotificationDraftsPanel(()=>canSend()&&current().name==='notification-drafts',()=>paint());
const planningPanel=new PlanningPanel(()=>canSend()&&current().name==='planning',()=>paint(),()=>void readLedger());
import type {CardAction} from './ui/card-panel';
const cardPanel=new CardPanel(()=>canSend()&&current().name==='card-statements',()=>paint(),()=>void readLedger());
const fxPanel=new FxPanel(()=>canSend()&&current().name==='exchange',()=>paint(),()=>void readLedger());
const organizationPanel=new OrganizationPanel(()=>canSend()&&current().name==='settings',()=>paint(),()=>readLedger());
const accountCleanup=new AccountCleanup({canSend:()=>canSend(),paint:()=>paint(),blockedReason:()=>flushing?'正在同步紀錄，請完成後再整理帳戶。':pending===null?'正在讀取此裝置的待同步紀錄。':pending.length?'此裝置尚有待同步或待處理紀錄，請先完成同步／核對再整理帳戶。':'',updated:async()=>{await readLedger();await loadAccounts();}});
const accountTools=new AccountTools({canSend:()=>canSend(),paint:()=>paint(),updated:async()=>{await readLedger();await loadAccounts();}});

import {templatePage,type TemplateData,type TemplateDraft,type TemplateBody} from './ui/template-pages';
import type {Entry} from './ui/entry';
let templatesData:TemplateData|null=null,templateDraft:TemplateDraft|null=null,templateReturn:Entry|null=null;
let templateBusy=false,templateUncertain=false,templateMessage='',templateTurn=0;
let templateRequest:{action:'create'|'update'|'delete';body:Record<string,unknown>}|null=null;

import {metadataPage,type Metadata} from './ui/metadata-pages';
import {newIdempotencyKey} from './api/client';
let metadata:Metadata|null=null,metadataDraft:Record<string,string>|null=null,metadataBusy=false,metadataUncertain=false;
let metadataRequest:{kind:'categories'|'tags';action:'create'|'update'|'delete'|'structure';body:Record<string,unknown>}|null=null;

import {homePage,reportPage,settingsPage,trashPage,editForm,changeList,
  type PortalReport,type PortalSettings,type TrashItem,type Change} from './ui/portal-pages';
let pageReport:PortalReport|null=null, settingsInfo:PortalSettings|null=null, trashItems:TrashItem[]|null=null;
let portalBusy=false,portalMessage='',portalTurn=0,portalLoaded='';
let reportFrom=monthStart(monthOf(today())),reportTo=today(),reportCurrency='TWD',excludeProjectSpend=false;
let appliedReport={from:reportFrom,to:reportTo,currency:reportCurrency,excludeProjects:excludeProjectSpend};
let homeBudget:BudgetData|undefined,homeReminders:Reminders|undefined;
let openPlanningAlerts=false;
let stopTrend:(()=>void)|undefined;
const trendSelection:TrendSelection={mode:'flows',index:null};
let editing=false,deleteConfirm=false,mutationBusy=false,mutationMessage='',changes:Change[]|null=null;
let editDraft:Record<string,string>={};
let changesFailed=false;
const expanded=()=>!!capabilities?.features.portal_home;
let generation = 0; // invalidate outstanding reads/paint on every lock
let rows: Transaction[] | null = null, pending: queue.QueueItem[] | null = null;
let loginAttempt = false, logoutRunning = false;
const trustedDevices = import.meta.env.VITE_FINOVA_TRUSTED_DEVICES === '1';
const integrationStage = import.meta.env.VITE_FINOVA_INTEGRATION_STAGE === '1';
let deviceLocked = false;
const stocksLink = (() => {
  try {
    const url = new URL(import.meta.env.VITE_STOCK_WATCHER_URL);
    if (url.protocol === 'https:' && url.pathname === '/stocks/' && !url.username && !url.password && !url.search && !url.hash) {
      const label = import.meta.env.VITE_STOCK_WATCHER_STAGE === '1' ? '開啟看盤測試版' : '開啟看盤';
      return `<a class="btn sm" href="${esc(url.href)}" rel="noreferrer">${label}</a>`;
    }
  } catch { /* Optional companion app. */ }
  return '';
})();
let saving = false, authNote = "", syncNote = "", syncPaused = false, readError = false, catalogError = false, queueError = false;
let shellState: "checking" | "safe" | "blocked" = "checking";
let lastConfirmed: Transaction | null = null;
let flushing: Promise<void> | null = null;
let flushTurn = -1;
let refreshing: Promise<void> | null = null;
let readTurn = 0;
let accountKey: string | null = null, selectedDay: string | null = null, viewedMonth: string | null = null;
let entryAccount: string | null = null;
type Detail = { id: number; scrollY: number; state: "loading" | "error" | "ready"; item?: Transaction };
let detail: Detail | null = null;
let restoreAddFocus = false;
let capabilities: PortalCapabilities | null = null;
let historyOpen = false, historyBusy = false, historyError = '', historyTurn = 0;
let historyPage: HistoryPage | null = null;
let historyFacets:SearchFacets|undefined;
let historyRows: Transaction[] = [];
let historyQuery: HistoryQuery = { from: monthStart(monthOf(today())), to: today(), limit: 25 };
const bulkEditor=new BulkEditor({
  canSend:()=>canSend()&&historyOpen&&historyQuery.mode!=='report'&&!historyBusy,
  paint:()=>paint(),
  updated:async()=>{
    portalLoaded='';pageReport=null;lastConfirmed=null;
    await readLedger();
    if(historyOpen&&historyQuery.mode!=='report')await readHistory();
  },
});
const bulkRestore=new BulkEditor({
  canSend:()=>canSend()&&current().name==='trash'&&!portalBusy&&!mutationBusy,
  paint:()=>paint(),
  updated:async()=>{
    await readLedger();
    if(current().name==='trash')await loadPortal(true);
  },
},undefined,true);
const activeBulk=()=>current().name==='trash'?bulkRestore:bulkEditor;
const chrome = new Map<string, string>();
const live = () => !logoutRunning && ownerActive();
const multi = () => !!capabilities?.features.income_create;
const validRow = (t: Transaction) => multi() ? isPortalTransaction(t) : isCashExpense(t);
const formReady = () => !!app.catalog?.accounts.length && !!app.catalog?.categories.length;
const ledgerBadge = () => `<span class="ios-pill ${app.online ? "" : "offline"}">${app.online ? "連線" : "離線"}</span>`;
const privateCatalog = (c: Catalog): Catalog => ({ ...c,
  accounts: c.accounts.filter((a) => (capabilities?.write_scope.account_groups ?? ['cash']).includes(a.group) &&
    (capabilities?.write_scope.account_currency || a.currency === 'TWD') && a.can_record && !a.is_archived),
  categories: c.categories.filter((x) => (x.kind === "expense" || multi() && x.kind === 'income') && !x.is_hidden),
  projects_active: capabilities?.features.planning ? c.projects_active : [], tags: capabilities?.features.transaction_tags ? c.tags : [],
});

function lockView() {
  generation++;
  resetPortfolioValue();
  reportFrom=monthStart(monthOf(today()));reportTo=today();reportCurrency='TWD';excludeProjectSpend=false;saveReportFilters();
  trendSelection.mode='flows';
  homeBudget=undefined;homeReminders=undefined;openPlanningAlerts=current().query.get('tab')==='alerts';
  recordExtras.reset();obligations.reset();
  templatesData=null;templateDraft=null;templateReturn=null;templateBusy=false;templateUncertain=false;templateMessage='';templateRequest=null;templateTurn++;
  accountTools.reset();accountCleanup.reset();organizationPanel.reset();cardPanel.reset();fxPanel.reset();planningPanel.reset();bulkEditor.reset();bulkRestore.reset();accountsData=null;accountDraft=null;balanceDraft=null;balancePreview=null;accountBusy=false;accountUncertain=false;accountRequest=null;previewInputs=null;accountMessage='';accountTurn++;
  metadata=null;metadataDraft=null;metadataBusy=false;metadataUncertain=false;metadataRequest=null;
  pageReport=null;settingsInfo=null;trashItems=null;portalBusy=false;portalMessage="";portalTurn++;portalLoaded="";
  editing=false;deleteConfirm=false;mutationBusy=false;mutationMessage="";changes=null;editDraft={};
  setPrivateEntry(null);
  setPrivatePolicy(null);
  app.catalog = null; rows = null; pending = null; lastConfirmed = null;
  detail = null; accountKey = null; selectedDay = null; viewedMonth = null; entryAccount = null; restoreAddFocus = false;
  syncNote = ""; syncPaused = false; readError = false; catalogError = false; queueError = false;
  historyFacets=undefined; capabilities = null; historyOpen = false; historyPage = null; historyRows = []; historyError = ''; historyBusy = false; historyTurn++;
  $("#view")!.replaceChildren();
}
function canSend() { return live() && navigator.onLine; }
function goHome() {
  setPrivateEntry(null);
  restoreAddFocus = true;
  if (history.state?.finovaEntry) { history.back(); return; }
  navigate("/", { replace: true });
}

function paintChrome(id: string, html: string) {
  if (chrome.get(id) === html) return;
  $(id)!.innerHTML = html;
  chrome.set(id, html);
}
function activeTab(): Tab {
  const name=current().name;
  if(name==='accounts'||name==='reconcile')return 'accounts';
  if(name==='planning'&&capabilities?.features.planning)return 'planning';
  if(expanded()){
    if(name==='overview')return 'home';
    if(name==='reports')return 'reports';
    if(['settings','trash','more','categories','tags','templates','settings-accounts','opening','account-tools','account-cleanup','card-statements','exchange','obligations','notification-drafts'].includes(name))return 'settings';
  }
  return 'daily';
}
function paintTop(owner: boolean, entry: boolean) {
  const tab = activeTab(), enabled = formReady() && !saving;
  document.body.classList.toggle("ios-unlocked", owner);
  document.body.classList.toggle("ios-entry-open", entry);
  const nav = owner && !entry ? privateNav(tab, enabled, expanded(), !!capabilities?.features.planning) : { rail: "", foot: "", bottom: "" };
  paintChrome("#railnav", nav.rail);
  paintChrome("#railfoot", nav.foot);
  paintChrome("#tabbar", nav.bottom);
  if (!owner) {
    paintChrome("#topin", `<div class="ios-brand"><img src="/finance/logo-192.png" alt="" width="32" height="32"><div><b>Finova</b><span>私人記帳</span></div></div>${ledgerBadge()}`);
    return;
  }
  const title = detail ? (multi() ? '記錄詳情' : "支出詳情") : ({"planning":"預算、專案與目標","card-statements":"信用卡帳單與對帳","exchange":"跨幣別轉帳","account-cleanup":"刪除／合併與復原","account-tools":"批次期初與帳戶工具",opening:"期初設定","settings-accounts":"帳戶管理",reconcile:"對帳",templates:"常用記帳範本"} as Record<string,string>)[current().name] || (current().name === "new" ? "新增記錄" : historyOpen ? "歷史明細" : tab === "accounts" ? "帳戶總覽" : tab === "home" ? "首頁概覽" : tab === "reports" ? "收支報表" : tab === "settings" ? (current().name==='categories'?'分類管理':current().name==='tags'?'標籤管理':'設定') : "每日明細");
  const dark = effTheme() === "dark";
  const notificationCenter = capabilities?.features.planning
    ? `<a class="ibtn round" href="/finance/planning?tab=alerts" aria-label="通知中心" title="通知中心">${ic("bell")}</a>`
    : "";
  const left = detail || current().name === "new" || historyOpen
    ? `<button class="ibtn round" data-a="${detail ? "ios-detail-back" : historyOpen ? "ios-history-back" : "ios-entry-back"}" aria-label="返回">${ic("chev-l")}</button>`
    : `${notificationCenter}<button class="ibtn round" data-a="ios-theme" aria-label="${dark ? "切換為淺色" : "切換為深色"}">${ic(dark ? "sun" : "moon")}</button>`;
  paintChrome("#topin", `<div class="ios-top-left">${left}</div><h1 id="ios-page-title" class="ttl" tabindex="-1">${title}</h1><div class="ios-top-right">${expanded()&&!entry?'<a class="ibtn round" href="/finance/" aria-label="首頁">'+ic("home")+"</a>":""}${ledgerBadge()}<button class="btn sm" data-a="ios-logout">${app.online && !trustedDevices ? "登出" : "鎖定"}</button></div>`);
}
function paintBanners(owner: boolean, entry: boolean) {
  const offline = owner && !app.online ? '<p class="ios-banner" role="status">目前離線 · 儲存的紀錄先在此裝置待同步</p>' : "";
  const needsReview = !!pending?.some(x => x.error);
  const waiting = !!pending?.some(x => !x.error);
  const message = syncPaused ? "目前停止寫入，草稿仍留在此裝置。" : syncNote || (needsReview ? "有待同步的紀錄需要核對。" : waiting ? "有尚未確認入帳的本機紀錄。" : "");
  const status = owner && !entry && !detail && message
    ? `<div class="ios-banner ios-sync-banner"><span role="status">${esc(message)}</span>${hasQueueWork()?'<button type="button" class="link" data-a="ios-to-queue">查看同步狀態</button>':''}</div>` : "";
  const stage = integrationStage ? '<p class="ios-banner">整合測試站 · 僅使用合成帳本</p>' : '';
  paintChrome("#banners", stage + offline + status);
}
function paint() {
  stopTrend?.();stopTrend=undefined;
  const focusedHeadingId=['ios-pending','ios-page-title','ios-confirmed'].includes(document.activeElement?.id??'')?document.activeElement!.id:null;
  const focused = document.activeElement instanceof HTMLElement ? document.activeElement.closest<HTMLElement>("[data-a]") : null;
  const owner = live();
  const entry = owner && current().name === "new" && formReady();
  paintTop(owner, entry);
  paintBanners(owner, entry);
  if (entry) {
    if (!$("#entry-page")) {
      $("#view")!.innerHTML = '<section id="entry-page" class="ios-entry" aria-labelledby="sheet-title"></section>';
      if (!entryState()) void openEntry({ target: "page", prefill: { acc: entryAccount } }); else renderEntry();
      $("#sheet-title")?.focus({ preventScroll: true });
    }
    return;
  }
  if (!owner) {
    if (entryState()) lockView();
    const title = !app.online ? "離線・等待連線" : shellState === "checking" ? "正在開啟記帳 App" : shellState === "blocked" ? "需要更新 App" : logoutRunning ? "正在登出" : trustedDevices
      ? (deviceLocked ? "帳本已鎖定" : loginAttempt || !authNote ? "正在確認此裝置" : "無法開啟帳本") : loginAttempt ? "正在確認登入" : "登入私人記帳";
    const intro = trustedDevices ? "連上 Tailscale 後，已授權的裝置可直接開啟帳本。" : "重新開啟或重新整理後須再次登入；未同步的紀錄會留在此裝置，登入後才會同步。";
    const login = trustedDevices
      ? (!loginAttempt && (deviceLocked || authNote) ? '<button class="btn p" data-a="ios-open-device">開啟帳本</button>' : '')
      : `<form id="ios-login" autocomplete="off"><label for="owner-credential">私人記帳登入憑證</label><input class="in" id="owner-credential" type="password" autocomplete="off" required spellcheck="false" ${loginAttempt ? "disabled" : ""}><button class="btn p" ${loginAttempt ? "disabled" : ""}>登入</button></form>`;
    $("#view")!.innerHTML = `<section class="card ios-intro"><span class="ios-kicker">FINOVA · PRIVATE</span><h1>${title}</h1><p>${intro}</p>${authNote ? `<p class="ios-banner" role="status">${esc(authNote)}</p>` : ""}
    ${app.online && !logoutRunning && shellState === "safe" ? login : ""}
    ${app.online && shellState === "blocked" ? '<button class="btn p" data-a="ios-reload-shell">更新 App</button>' : ""}</section>`;
    return;
  }
  if (current().name === "new") {
    $("#view")!.innerHTML = `<section class="card">${catalogError ? readFailure("無法讀取支出選單") : !app.catalog
      ? app.online ? loading("正在讀取支出選單…") : missingOffline()
      : emptyState("目前沒有可記錄的支出選項", "需要已開放的 TWD 現金帳戶與支出分類。")}</section>`;
  } else if (detail) {
    const item=detail.item;
    const accountArchived=!!item&&!item.obligation_id&&!!capabilities?.features.accounts_write&&(item.transfer_accounts_archived??(!app.catalog?.accounts.some(a=>a.account_key===item.account.account_key)||!!item.transfer&&!app.catalog?.accounts.some(a=>a.account_key===item.transfer!.counterpart.account_key)));
    const mutable=!!item&&!item.obligation_id&&!item.linked_fee&&!accountArchived&&!!capabilities?.features.transaction_update;
    if(editing&&item&&app.catalog&&!item.card_refund_of){
      $('#view')!.innerHTML=editForm(item,app.catalog,mutationMessage,mutationBusy,editDraft,!app.online);
      return;
    }
    $("#view")!.innerHTML = `<section class="card ios-detail" aria-label="${multi() ? '記錄詳情' : '支出詳情'}">${!app.online ? missingOffline()
      : detail.state === "ready" && detail.item ? cashDetail(detail.item,mutable) : detail.state === "error" ? readFailure("暫時無法讀取這筆支出", "ios-detail-retry") : loading("正在讀取支出詳情…")}</section>${accountArchived?'<section class="card"><p>此紀錄包含已封存帳戶；請先到帳戶管理恢復帳戶，再修改、複製或刪除。</p><a class="btn" href="/finance/settings/accounts">管理帳戶</a></section>':''}${item&&mutable?`<section class="card"><div class="portal-actions">${item.card_refund_of?'':`<button class="btn" data-a="portal-edit" ${mutationBusy||!app.online?'disabled':''}>修改</button>`}
    ${item.type==='expense'&&item.account.group==='credit_card'&&capabilities?.features.card_statements?`<button class="btn" data-a="card-refund-start" ${mutationBusy||!app.online?'disabled':''}>登記退款</button>`:''}${capabilities?.features.templates_write&&!item.transfer&&!item.card_refund_of&&item.account.group!=='credit_card'?'<button class="btn" data-a="detail-template-save">存成常用範本</button>':''}${item.card_refund_of||item.transfer_accounts_archived!==undefined?'':`<button class="btn" data-a="portal-copy" ${mutationBusy?'disabled':''}>複製成新的一筆</button>`}<button class="btn" data-a="portal-delete" ${mutationBusy||!app.online?'disabled':''}>刪除</button></div>${deleteConfirm?`<p role="alert">確定刪除「${esc(item.merchant||'這筆紀錄')}」？${item.transfer?'兩個帳戶與手續費會整組刪除。':''}30 天內可從設定的最近刪除復原。</p><div class="portal-actions"><button class="btn p" data-a="portal-delete-confirm" ${mutationBusy?'disabled':''}>${mutationBusy?'處理中…':'確認刪除'}</button><button class="btn" data-a="portal-delete-cancel" ${mutationBusy?'disabled':''}>取消</button></div>`:''}<p role="status">${esc(mutationMessage)}</p></section>${changeList(changes,changesFailed)}`:''}${item?.obligation_id?'<section class="card"><a class="btn" href="/finance/settings/receivables">查看應收應付</a></section>':''}${item&&capabilities?.features.record_extras&&(item.type==='expense'||item.type==='income')&&!item.linked_fee?recordExtras.render(item.id,app.online):''}`;
  } else {
    const tab=activeTab();
    const screen=current().name;
    if(screen==='planning'&&capabilities?.features.planning&&!historyOpen){$('#view')!.innerHTML=planningPanel.render(app.online);return;}
    if(screen==='card-statements'&&capabilities?.features.card_statements){$("#view")!.innerHTML=cardPanel.render(app.online);return;}
    if(screen==='obligations'&&capabilities?.features.obligations){$('#view')!.innerHTML=obligations.render(app.online);return;}
    if(screen==='notification-drafts'&&capabilities?.features.notification_drafts){$('#view')!.innerHTML=notificationDrafts.render(app.online,app.catalog);return;}
    if(screen==='exchange'&&capabilities?.features.fx_transfer){$("#view")!.innerHTML=fxPanel.render(app.online,app.catalog);return;}
    $("#view")!.innerHTML = historyOpen ? paintHistory() : current().name==='templates'&&capabilities?.features.templates_write ? templatePage(templatesData,app.catalog,templateDraft,templateMessage,templateBusy,templateUncertain,app.online)+(templateReturn?'<button class="btn" data-a="template-return">返回原記帳表單</button>':'') : capabilities?.features.accounts_write&&accountRoutes.includes(current().name) ? paintAccountRoute() : ['categories','tags'].includes(current().name) ? metadataPage(current().name as 'categories'|'tags',metadata,metadataDraft,portalMessage,metadataBusy,metadataUncertain,app.online,!!capabilities?.features.category_structure) : current().name==='trash'&&expanded() ? trashPage(trashItems,portalMessage,mutationBusy||bulkRestore.confirming||!app.online)+(capabilities?.features.bulk_financial?bulkRestore.render(trashItems??[],null,portalBusy||mutationBusy||!app.online):'') : tab==='home' ? paintHome() : tab==='reports' ? reportPage(pageReport,reportFrom,reportTo,portalMessage,portalBusy,capabilities?.features.report_currency?{currency:reportCurrency,excludeProjects:excludeProjectSpend,currencies:app.catalog?.currencies.map(c=>c.code)??['TWD']}:undefined) : tab==='settings' ? paintSettings(screen) : tab === "accounts" ? paintAccounts() : paintDaily();
    const trend=$<HTMLElement>('#report-trend');
    if(trend&&pageReport)stopTrend=mountReportTrend(trend,pageReport,trendSelection);
  }
  if (focused && !focused.isConnected) {
    const match = $$<HTMLElement>("[data-a]").find(el => el.dataset.a === focused.dataset.a &&
      el.dataset.id === focused.dataset.id && (el.dataset.a === "ios-month" ? el.ariaLabel === focused.ariaLabel : el.dataset.key === focused.dataset.key));
    if (match && !(match as HTMLButtonElement).disabled) match.focus({ preventScroll: true });
  }
  if(focusedHeadingId&&document.activeElement===document.body)document.getElementById(focusedHeadingId)?.focus({preventScroll:true});
}

function missingOffline() { return '<p class="ios-state" role="status">目前離線，無法讀取已入帳紀錄。</p>'; }

function paintDaily() {
  const available = rows && selectedDay ? rows.filter(t => t.date === selectedDay) : rows;
  const calendarPanel = rows ? calendar(rows, selectedDay, viewedMonth) : "";
  return `<div class="ovw ios-daily-layout ${calendarPanel ? "has-calendar" : ""}">
    ${calendarPanel}${paintRecent(available)}${paintQueue()}</div>`;
}

function paintHistory() {
  const advanced=!!capabilities?.features.advanced_search;
  const accounts = advanced&&historyFacets ? historyFacets.accounts.map(a=>({account_key:a.key,name:a.name})) : app.catalog?.accounts ?? [];
  const archived=[...(accountsData?.accounts??[]),...(accountsData?.foreign_accounts??[])]
    .find(a=>a.id===historyQuery.account&&a.archived&&!accounts.some(x=>x.account_key===a.id));
  const filters = `<form id="ios-history-search" class="ios-history-filters">
    <label>開始日期<input class="in" type="date" name="from" aria-label="開始日期" value="${esc(historyQuery.from)}" max="${today()}" required></label>
    <label>結束日期<input class="in" type="date" name="to" aria-label="結束日期" value="${esc(historyQuery.to)}" max="${today()}" required></label>
    <label>${multi() ? '帳戶' : '現金帳戶'}<select class="in" name="account" aria-label="${multi() ? '帳戶' : '現金帳戶'}"><option value="">全部可查帳戶</option>${accounts.map(a => `<option value="${esc(a.account_key)}" ${historyQuery.account === a.account_key ? 'selected' : ''}>${esc(a.name)}</option>`).join('')}${archived?`<option value="${esc(archived.id)}" selected>${esc(archived.name)}（已封存）</option>`:''}</select></label>
${advanced?searchFields(historyQuery,historyFacets):''}
    <button class="btn p" ${historyBusy || !app.online ? 'disabled' : ''}>查詢</button></form>`;
  const status = !app.online ? missingOffline() : historyError ? `<p class="ios-banner" role="alert">${esc(historyError)}</p>`
    : historyBusy && !historyPage ? loading('正在查詢歷史支出…') : '';
  const notice = historyPage ? `<p class="xs mu" role="status">已載入 ${historyRows.length} 筆${historyPage.coverage.has_more ? '，還有更多' : '，此區間已查詢完畢'}。${historyPage.coverage.excluded_invalid ? `有 ${historyPage.coverage.excluded_invalid} 筆資料格式異常未列出，不能視為完整結果。` : ''}</p>` : '';
  const list = historyRows.length ? historyQuery.mode==='report' ? reportRows(historyRows) : cashGroups(historyRows, multi() ? '紀錄' : '支出', true) : historyPage && !historyBusy && !historyError
    ? emptyState(multi() ? '此區間沒有可顯示的收支' : '此區間沒有可顯示的現金支出', historyQuery.mode==='report'?'此報表篩選結果沒有收入或支出。':'只查詢本版支援的帳戶與類型，其他交易不在範圍內。') : '';
  const more = historyPage?.next_cursor ? `<button class="btn wide" data-a="ios-history-more" ${historyBusy || !app.online ? 'disabled' : ''}>${historyBusy ? '載入中…' : '載入更多歷史紀錄'}</button>` : '';
  const heading = multi() ? '歷史收支' : '歷史現金支出';
  return `<section class="card ios-history" aria-label="${heading}"><h2 class="h2">${heading}</h2><p class="xs mu">依台北日期查詢，每次最多 366 天。${historyQuery.mode==='report'?'目前為報表唯讀範圍：按選定幣別查詢收入、支出、借款利息與舊分類，排除投資帳戶。':`僅含本版支援的${multi()?'收支與轉帳':'台幣現金支出'}。轉帳及繳卡費列出兩邊紀錄，收支合計不含轉帳本金。`}未提供餘額或完整帳本總額。</p>${filters}${advanced&&historyPage?.summary?searchSummary(historyPage.summary,historyRows.length,historyPage.coverage.complete):''}${advanced?`<button class="btn" data-a="search-export" ${historyBusy||!app.online||!historyPage?.coverage.complete?'disabled':''}>匯出篩選結果 CSV</button><p class="xs mu">CSV 涵蓋全部符合條件的紀錄，最多 5,000 筆。下載檔含帳務資料，請自行保管。</p>`:''}${status}${notice}${capabilities?.features.bulk_edit&&historyQuery.mode!=='report'?bulkEditor.render(historyRows,app.catalog,historyBusy||!app.online,!!capabilities?.features.bulk_financial):''}${list}${more}</section>`;
}

async function readHistory(append = false) {
  if (!canSend() || !capabilities?.features.cash_expense_history || historyBusy) return;
  const turn = ++historyTurn, owner = generation;
  const cursor = append ? historyPage?.next_cursor : null;
  if (append && !cursor) return;
  historyBusy = true; historyError = '';
  if (!append) { bulkEditor.leave(); historyPage = null; historyRows = []; }
  paint();
  try {
    const data = await (capabilities?.features.advanced_search?api.portalSearch:api.history)({ ...historyQuery, ...(cursor ? { cursor } : {}) });
    if (owner !== generation || turn !== historyTurn || !canSend() || !historyOpen) return;
    if (data.coverage.scope !== (historyQuery.mode==='report'?'recorded-non-investment-income-expenses':capabilities?.history.scope) || !Array.isArray(data.rows) ||
        !(historyQuery.mode==='report'?data.rows.every(t=>Number.isSafeInteger(t.id)&&(['income','expense','loan_interest_payment'].includes(t.type)||!!t.card_refund_of)):data.rows.every(validRow)) || data.coverage.from !== historyQuery.from || data.coverage.to !== historyQuery.to ||
        data.coverage.account_key !== (historyQuery.account ?? null)) throw new Error('Unexpected history scope');
    if (append && historyPage && (capabilities?.features.advanced_search ? data.coverage.snapshot !== historyPage.coverage.snapshot : data.coverage.as_of !== historyPage.coverage.as_of || data.coverage.id_ceiling !== historyPage.coverage.id_ceiling)) throw new Error('Changed history snapshot');
    const seen = new Set(historyRows.map(t => t.id));
    if (data.rows.some(t => seen.has(t.id))) throw new Error('Repeated history row');
    historyRows = append ? [...historyRows, ...data.rows] : data.rows;
    historyPage = data;historyFacets=data.facets;
  } catch (error) {
    if (owner !== generation || turn !== historyTurn || !live()) return;
    historyError = error instanceof LedgerError && error.code === 'VALIDATION_ERROR'
      ? error.message : '暫時無法查詢歷史紀錄，請重新查詢。';
  } finally {
    if (owner === generation && turn === historyTurn) { historyBusy = false; paint(); }
  }
}

function closeHistory() {
  bulkEditor.leave();
  historyFacets=undefined;historyOpen = false; historyRows = []; historyPage = null; historyError = ''; historyBusy = false; historyTurn++; paint();
}

function paintAccounts() {
  const accounts = app.catalog?.accounts ?? [];
  const selected = accounts.find(a => a.account_key === accountKey) ?? accounts[0];
  const shown = rows && selected ? accountRows(rows, selected.account_key) : null;
  const directory = catalogError ? `<div class="card">${readFailure("暫時無法讀取現金帳戶")}</div>`
    : !app.catalog ? `<div class="card">${app.online ? loading("正在載入現金帳戶…") : '<p class="ios-state" role="status">目前離線，尚未讀取現金帳戶。</p>'}</div>`
    : !accounts.length ? `<div class="card">${emptyState("沒有可記錄的現金帳戶", "這裡只列出本版可用的 TWD 現金帳戶，不是全部帳戶。")}</div>`
    : accountDirectory(accounts, selected);
  return `<section class="acc-hero ios-account-hero"><span class="eyebrow">${multi() ? '收支帳本' : '現金帳本'} · TWD</span><h2>${multi() ? '現金、銀行及儲值帳戶' : '可記錄的現金帳戶'}</h2>
    <p class="mu">僅列出本版可用的帳戶。餘額、總資產與負債金額未提供。</p></section>
    <div class="accw ios-accounts-layout"><div class="ios-account-side">${directory}</div><div class="ios-account-main">
    ${selected && !catalogError ? paintRecent(shown, selected.name, selected.account_key) : ""}${paintQueue()}</div></div>`;
}

function paintRecent(visibleRows: Transaction[] | null, account?: string, key?: string) {
  const heading = account ? `${esc(account)} · 最近紀錄` : "最近紀錄";
  const ack = app.online && lastConfirmed && (!key || lastConfirmed.account.account_key === key) && !rows?.some(t => t.id === lastConfirmed?.id)
    ? `<div class="ios-ack"><p class="eyebrow">本次同步已確認（另列）</p>${cashRow(lastConfirmed)}</div>` : "";
  const data = !app.online ? missingOffline() : readError ? readFailure("暫時無法讀取最近紀錄")
    : !visibleRows ? loading("正在載入最近紀錄…") : !visibleRows.length ? missingHistory(!!account) : cashGroups(visibleRows);
  const filter = !account && selectedDay ? `<p class="ios-filter" role="status">${ic("cal", "s")} 最近紀錄中的 ${esc(selectedDay)}</p>` : "";
  return `<section class="card ios-recent" aria-label="已入帳"><div class="ch"><h2 class="h2" id="ios-confirmed">${ic("list")} ${heading}</h2></div>
    <p class="xs mu ios-scope">${multi() ? '僅顯示最近最多 25 筆本版支援的收支與轉帳，非完整帳本。' : recentScope}${key ? " 此處從中篩選該帳戶。" : ""}</p>${filter}${ack}${data}${capabilities?.features.cash_expense_history ? `<button class="btn wide" data-a="ios-history-open" ${key?'data-key="'+esc(key)+'"':''}>查詢較早紀錄</button>` : ''}</section>`;
}

function hasQueueWork(){
  return !!(queueError||syncPaused||flushing||pending?.length);
}

function readReportFilters(form:HTMLFormElement){
  const data=new FormData(form);
  reportFrom=String(data.get('from')??reportFrom);
  reportTo=String(data.get('to')??reportTo);
  reportCurrency=String(data.get('currency')??reportCurrency);
  if(form.elements.namedItem('exclude_projects') instanceof HTMLInputElement)excludeProjectSpend=data.has('exclude_projects');
}

function saveReportFilters(){
  appliedReport={from:reportFrom,to:reportTo,currency:reportCurrency,excludeProjects:excludeProjectSpend};
  trendSelection.index=null;
}

function paintHome(){
  const seen=new Set<string>();
  const recentRows=rows??[];
  const groupedFees=new Set(recentRows.map(row=>row.transfer?.fee_id));
  const latest=recentRows.filter(row=>{
    if(groupedFees.has(row.id))return false;
    if(!row.transfer)return true;
    const key=row.transfer.group_id;
    if(seen.has(key))return false;
    seen.add(key);
    return true;
  }).slice(0,5);
  const content=!app.online?missingOffline():readError?readFailure('暫時無法讀取最近紀錄')
    :!rows?loading('正在載入最近紀錄…'):latest.length?latest.map(row=>cashRow(row,true)).join(''):'<p class="mu">尚無已入帳紀錄。</p>';
  const recent=`<section class="card home-recent"><div class="finance-card-head"><h2 class="h2">最近 5 筆</h2>
    <a class="btn sm" href="/finance/transactions">全部紀錄</a></div>${content}</section>`;
  return homePage(pageReport,portalMessage||'正在讀取本月收支…',{
    recent,stocksLink,canRecord:formReady()&&!saving,budget:homeBudget,reminders:homeReminders,
  })+(hasQueueWork()?paintQueue():'');
}

function paintSettings(screen:string){
  const main=settingsPage(settingsInfo,app.catalog,store.get('fin-theme')||'system',portalMessage);
  const isSettings=screen==='settings';
  const links=[
    capabilities?.features.planning?'<a class="btn" href="/finance/planning">預算、專案與目標</a>':'',
    capabilities?.features.card_statements?'<a class="btn" href="/finance/settings/card-statements">信用卡帳單與對帳</a><a class="btn" href="/finance/settings/exchange">跨幣別轉帳</a>':'',
    capabilities?.features.obligations?'<a class="btn" href="/finance/settings/receivables">應收應付</a>':'',
    capabilities?.features.notification_drafts?'<a class="btn" href="/finance/settings/notification-drafts">通知草稿</a>':'',
  ].join('');
  const organization=isSettings&&capabilities?.features.organization?organizationPanel.render(app.online):'';
  return `<div class="finance-stack">${main}${isSettings&&links?`<section class="card"><h2 class="h2">帳務工具</h2><div class="finance-controls">${links}</div></section>`:''}
    ${organization}${paintQueue()}</div>`;
}

function paintQueue() {
  const waiting = pending?.filter((x) => !x.error).length ?? 0;
  const conflicts = pending?.filter((x) => x.error?.code === queue.PWA_CONFLICT_CODE) ?? [];
  const rejected = pending?.filter((x) => x.error && x.error.code !== queue.PWA_CONFLICT_CODE) ?? [];
  const pendingText = queueError ? "無法讀取此裝置的待同步紀錄；請重新整理或檢查瀏覽器儲存。"
    : pending === null ? "正在讀取此裝置的待同步紀錄…" : waiting ? `${waiting} 筆等待同步 · 尚未確認入帳` : "沒有等待同步的紀錄";
  return `<div class="ios-queue-panel"><p class="ios-cash-scope eyebrow">${ic("wallet", "s")} 正式${multi() ? '收支' : '現金'}帳本 · TWD</p>
    ${!formReady() && app.catalog ? '<p class="ios-banner" role="status">目前沒有可用的現金帳戶或支出分類。</p>' : !app.catalog && catalogError ? '<p class="ios-banner" role="status">支出選單讀取失敗；連線後可更新。</p>' : ""}
    <section class="card ios-list" aria-labelledby="ios-pending"><div class="ios-list-head"><h2 id="ios-pending" tabindex="-1">${ic("clock")} 待同步</h2><button class="btn sm" data-a="ios-refresh" ${!app.online || flushing ? "disabled" : ""}>${flushing ? "同步中…" : "重試同步／更新"}</button></div><p role="status">${pendingText}</p>
    ${syncPaused ? '<p class="xs mu" role="status">伺服器目前不接受寫入；草稿仍留在此裝置。</p>' : ""}
    ${syncNote ? `<p role="status" class="ios-banner">${esc(syncNote)}</p>` : ""}
    ${waiting ? `<ul>${pending!.filter((x) => !x.error).map((x) => pendingRow(x)).join("")}</ul>` : ""}
    ${rejected.length ? `<p class="ios-banner">${rejected.length} 筆需要處理，未列為已入帳。請先確認帳本再重建。</p><ul>${rejected.map((x) => pendingRow(x, true)).join("")}</ul>` : ""}</section>
    ${conflicts.length ? `<section class="card ios-list" aria-labelledby="ios-conflicts"><div class="ios-list-head"><h2 id="ios-conflicts">${ic("alert")} 同步衝突待處理</h2></div>
    <p class="ios-banner" role="status">${conflicts.length} 筆原始草稿仍保留在此裝置，這些草稿的入帳結果未確認。其他支出仍可同步。</p>
    <p>請先核對「已入帳」；若看不到對應紀錄或資料不符，請聯絡帳本管理者。請勿重複記帳。</p><ul>${conflicts.map(conflictRow).join("")}</ul></section>` : ""}</div>`;
}
function queuedSummary(item:queue.QueueItem){
  if(item.kind==='transfer'){
    const b=item.body as CreateTransferRequest;
    return {name:b.type==='credit_card_payment'?'繳卡費':'轉帳',amount:b.amount_out,currency:'TWD',at:b.occurred_at,note:b.note,
      fields:`<small>轉出帳戶：${esc(b.from_account_key)} · 轉入帳戶：${esc(b.to_account_key)}</small>${b.fee?`<small>另計手續費：${esc(b.fee.amount)} TWD</small>`:''}`};
  }
  const b=item.body as CreateTransactionRequest;
  return {name:b.merchant?.trim()||findCat(b.category_key)?.name||catLabel(b.category_key)||(b.type==='income'?'未命名收入':'未命名支出'),amount:b.amount,currency:b.currency,at:b.occurred_at,note:b.note,
    fields:`<small>帳戶代碼：${esc(b.account_key)} · 分類代碼：${esc(b.category_key)}</small>`};
}
function pendingRow(item: queue.QueueItem, rejected = false) {
  const b=queuedSummary(item);
  return `<li><div><b>${esc(b.name)}</b><small>${rejected?esc(item.error!.message):'本機佇列・尚未確認入帳'}</small>${item.kind==='transfer'?b.fields:''}</div><span class="num">${esc(fmt(b.amount,b.currency))}</span>${rejected?`<button class="btn sm" data-a="ios-discard" data-id="${esc(item.key)}" aria-label="移除被拒絕的本機項目">移除</button>`:''}</li>`;
}
function conflictRow(item: queue.QueueItem) {
  const b=queuedSummary(item);
  return `<li><div><b>${esc(b.name)}</b><small>原識別碼與既有交易或稽核資料不符，不會自動重送。</small><details><summary>查看原始草稿資料</summary><small>原始時間：${esc(b.at)}</small><small>原始金額：${esc(b.amount)} ${esc(b.currency)}</small>${b.fields}${b.note?`<small>備註：${esc(b.note)}</small>`:''}<small>識別碼：${esc(item.key)}</small></details></div><span class="num">${esc(fmt(b.amount,b.currency))}</span></li>`;
}

async function refreshQueue() {
  if (!live()) return;
  const turn = generation;
  try { const q = await queue.list(); if (turn === generation && live()) { pending = q; queueError = false; } }
  catch { if (turn === generation && live()) { pending = null; queueError = true; } }
  if (turn === generation) paint();
}
async function readLedger() {
  if (!canSend()) return;
  const turn = generation, request = ++readTurn;
  const currentRead = () => turn === generation && request === readTurn && canSend();
  if (!capabilities) {
    try {
      const data = await api.capabilities();
      if (!currentRead()) return;
      if ([1,2].includes(data.schema_version)) { capabilities = data; setPrivatePolicy(data); }
    } catch { /* Preserve compatibility with the earlier cash-only runtime. */ }
  }
  const catalog = api.catalog().then(c => {
    if (!currentRead()) return;
    app.catalog = privateCatalog(c); setCurrencies(app.catalog.currencies);
    catalogError = false; paint();
  }, () => { if (currentRead()) { catalogError = true; paint(); } });
  const recent = api.transactions().then(data => {
    if (!currentRead()) return;
    rows = data.rows.filter(validRow).slice(0, RECENT_LIMIT);
    if (selectedDay && !rows.some(t => t.date === selectedDay)) selectedDay = null;
    if (viewedMonth && !dateMonths(rows).includes(viewedMonth)) viewedMonth = null;
    readError = false; paint();
  }, () => { if (currentRead()) { rows = null; readError = true; paint(); } });
  await Promise.all([catalog, recent]);
}

async function loadDetail(model: Detail) {
  if (!canSend()) return;
  const turn = generation;
  editing=false;editDraft={};deleteConfirm=false;mutationMessage="";changes=null;changesFailed=false;
  model.state = "loading"; delete model.item; paint();
  try {
    const t = await api.transaction(model.id);
    if (!validRow(t) || t.id !== model.id) throw new Error("Unexpected detail");
    if (turn !== generation || detail !== model || !canSend()) return;
    model.item = t; model.state = "ready";
    if(capabilities?.features.transaction_update) {
      try {const h=await api.portalHistory(t.id);if(turn===generation&&detail===model&&canSend())changes=h.history;}
      catch {if(turn===generation&&detail===model){changes=[];changesFailed=true;}}
    }
  } catch {
    if (turn !== generation || detail !== model || !live()) return;
    model.state = "error";
  }
  paint();
}
function closeDetail() {
  const last = detail;
  if (!last) return;
  recordExtras.reset();
  detail = null;editing=false;deleteConfirm=false;editDraft={};changes=null;mutationMessage="";paint();
  window.scrollTo(0, last.scrollY);
  ($(`[data-confirmed-id="${last.id}"]`) ?? $("#ios-page-title"))?.focus({ preventScroll: true });
}

function syncApproved(): Promise<void> {
  if (!canSend()) return Promise.resolve();
  const turn = generation;
  if (flushing) return flushTurn === turn ? flushing : flushing.then(() => turn === generation && canSend() ? syncApproved() : undefined);
  flushTurn = turn;
  const stillOwner = () => turn === generation && live();
  flushing = (async () => {
    let confirmed = false;
    try {
      for (const item of await queue.list()) {
        if (!stillOwner() || !navigator.onLine) break;
        if (item.error) continue;
        syncPaused = false;
        const b = item.body as CreateTransactionRequest;
        try {
          const reply = item.kind==='transfer' ? await api.portalTransfer(item.body as CreateTransferRequest) : await api.createTransaction(b);
          const res = 'legs' in reply ? {status:reply.status,transaction:reply.legs[0]} : reply;
          if ((res.status !== "created" && res.status !== "duplicate") || !Number.isSafeInteger(res.transaction?.id)) throw new Error("Unconfirmed response");
          // If logout intervened, retain the same key for later reconciliation.
          if (!stillOwner()) break;
          await queue.remove(item.key);
          if (stillOwner()) { confirmed = true; lastConfirmed = res.transaction; syncPaused = false; syncNote = res.status === "duplicate" ? "已確認入帳；沒有重複新增。" : "已入帳"; }
        } catch (e) {
          if (!stillOwner()) break;
          if (e instanceof LedgerError && e.status === 409 && e.code === queue.PWA_CONFLICT_CODE) {
            // Save the conflict alongside the original body/key before processing the next draft.
            await queue.markPwaError(item.key, { code: e.code, message: "原識別碼與既有交易或稽核資料不符" });
            if (stillOwner()) syncNote = "有草稿發生同步衝突；請先核對原始資料。";
            continue;
          }
          if (e instanceof LedgerError && e.status !== 409 && ["VALIDATION_ERROR", "AMOUNT_NOT_POSITIVE", "AMOUNT_PRECISION", "CATEGORY_KIND_MISMATCH", "ACCOUNT_INACTIVE", "UNKNOWN_CATEGORY", "UNKNOWN_ACCOUNT", "UNKNOWN_TAG", "TRANSFER_SAME_ACCOUNT", "CARD_PAYMENT_TARGET_NOT_CARD"].includes(e.code) && e.isClientError) {
            await queue.markPwaError(item.key, { code: e.code, message: "伺服器拒絕這筆紀錄" });
            continue;
          }
          syncPaused = e instanceof LedgerError && e.status === 405;
          syncNote = "未確認同步結果，已保留原紀錄，可重試。";
          break;
        }
      }
    } catch { if (stillOwner()) syncNote = "無法更新裝置儲存；請勿另建同一筆。"; }
    if (stillOwner()) await refreshQueue();
    // A successful POST is acknowledged separately until the committed read catches up;
    // never promote a pending row to the ledger or reorder the recent slice.
    if (confirmed && stillOwner()) { await readLedger(); if(stillOwner())await loadPortal(true); }
  })().finally(() => { flushing = null; paint(); });
  paint();
  return flushing;
}
function refresh(check = true): Promise<void> | undefined {
  if (!app.online || shellState !== "safe" || (!live() && (!trustedDevices || deviceLocked || logoutRunning))) { paint(); return; }
  const turn = generation;
  if (refreshing) return check ? refreshing : refreshing.then(() => turn === generation && live() ? refresh(false) : undefined);
  refreshing = (async () => {
    if (!live()) {
      loginAttempt = true; authNote = ""; paint();
      try { await connectTrustedDevice(); }
      catch { if (turn === generation) authNote = "請確認 Tailscale 連線及此裝置的存取權。"; }
      finally { loginAttempt = false; }
    } else if (check) await checkOwner();
    if (turn !== generation || !canSend()) return;
    const read = readLedger();
    await refreshQueue();
    if (turn === generation) await syncApproved();
    await read;
    if(turn===generation)await loadPortal(true);
  })().finally(() => { refreshing = null; paint(); });
  return refreshing;
}

async function loadPortal(force=false) {
  if(!canSend()||!expanded()||detail||current().name==='new')return;
  const route=current().name;
  if(route==='planning'&&capabilities?.features.planning&&!historyOpen){
    const alerts=openPlanningAlerts;
    openPlanningAlerts=false;
    return planningPanel.load(alerts);
  }
  if(route==='card-statements'&&capabilities?.features.card_statements)return cardPanel.load();
  if(route==='exchange'&&capabilities?.features.fx_transfer)return fxPanel.load();
  if(route==='obligations'&&capabilities?.features.obligations)return obligations.load();
  if(route==='notification-drafts'&&capabilities?.features.notification_drafts)return notificationDrafts.load();
  if(route==='templates'&&capabilities?.features.templates_write)return loadTemplates();
  if(capabilities?.features.accounts_write&&accountRoutes.includes(route))return loadAccounts();
  if(!['overview','reports','settings','trash','more','categories','tags'].includes(route))return;
  const from=route==='overview'?monthStart(monthOf(today())):appliedReport.from;
  const to=route==='overview'?today():appliedReport.to;
  const showFilters=route==='reports'&&capabilities?.features.report_currency;
  const reportOptions=showFilters?{currency:appliedReport.currency,...(appliedReport.excludeProjects?{exclude_projects:'true' as const}:{})}:undefined;
  const key=route+':'+from+':'+to+':'+JSON.stringify(reportOptions);
  if(!force&&portalLoaded===key)return;
  const turn=++portalTurn,owner=generation;
  portalLoaded=key;portalBusy=true;portalMessage='';pageReport=null;
  if(route==='trash'){bulkRestore.leave();trashItems=null;}
  if(route==='overview'&&capabilities?.features.planning){
    void Promise.allSettled([api.portalBudget(monthOf(to),'TWD'),api.portalReminders()]).then(([budget,reminders])=>{
      if(turn!==portalTurn||owner!==generation||!canSend())return;
      homeBudget=budget.status==='fulfilled'?budget.value:undefined;
      homeReminders=reminders.status==='fulfilled'?reminders.value:undefined;
      paint();
    });
  }
  paint();
  try {
    if(route==='overview'||route==='reports'){
      const data=await api.portalReport(from,to,reportOptions);
      if(turn!==portalTurn||owner!==generation||!canSend())return;
      if(data.from!==from||data.to!==to||!data.coverage.complete_query)throw new Error('Unexpected report');
      pageReport=data;
    }else if(route==='categories'||route==='tags'){
      const data=await api.portalMetadata();
      if(turn!==portalTurn||owner!==generation||!canSend())return;
      metadata=data;
    }else if(route==='trash'){
      const data=await api.portalTrash();
      if(turn!==portalTurn||owner!==generation||!canSend())return;
      trashItems=data.rows;
    }else{
      const data=await api.portalSettings();
      if(turn!==portalTurn||owner!==generation||!canSend())return;
      settingsInfo=data;
    }
  }catch(error){
    if(turn!==portalTurn||owner!==generation||!live())return;
    portalLoaded='';
    portalMessage=error instanceof LedgerError?error.message:'暫時無法讀取，請重新查詢。';
  }finally{if(turn===portalTurn&&owner===generation){portalBusy=false;paint();}}
}
async function mutateRecord(action:'update'|'delete'|'restore',id:number,body:unknown){
  if(!canSend()||mutationBusy)return;
  const owner=generation,model=detail;
  mutationBusy=true;mutationMessage='';portalMessage='';paint();
  try{
    const result=await api.portalMutate(id,action,body);
    if(owner!==generation||!live())return;
    portalLoaded='';pageReport=null;lastConfirmed=null;historyPage=null;historyRows=[];
    if(action==='delete'){
      const deleted=new Set(result.ids);
      rows=rows?.filter(row=>!deleted.has(row.id))??null;
      detail=null;editing=false;deleteConfirm=false;editDraft={};historyOpen=false;
      syncNote='已刪除，可到設定的最近刪除復原。';
    }else if(action==='update'&&detail===model&&model){editing=false;editDraft={};await loadDetail(model);}
    await readLedger();
    if(owner===generation)await loadPortal(true);
    if(action==='restore'&&owner===generation)portalMessage='已復原，原紀錄已回到帳本。';
  }catch(error){
    if(owner!==generation||!live())return;
    const message=error instanceof LedgerError&&error.code==='VERSION_CONFLICT'
      ? '這筆已在其他地方修改，請重新讀取後再修改；本次沒有覆寫。'
      : error instanceof LedgerError&&error.status>=400&&error.status<500 ? error.message
      : '尚未確認操作結果，請先重新讀取紀錄核對，再決定是否重試。';
    mutationMessage=message;portalMessage=message;
  }finally{if(owner===generation){mutationBusy=false;paint();}}
}

function paintAccountRoute(){
  const route=current().name;
  if(route==='accounts'){
    const {selected}=accountList(accountsData,accountKey,hideArchivedAccounts);
    const valuation = capabilities?.features.portfolio_value ? portfolioValueRow(portfolioValue, app.online, !!portfolioCommand.status) : '';
    const recent=selected?paintRecent(rows?accountRows(rows,selected.id):null,selected.name,selected.id):'';
    return accountsPage(accountsData,accountKey,accountMessage,app.online,hideArchivedAccounts,valuation,recent)+(hasQueueWork()?paintQueue():'');
  }
  if(route==='account-cleanup')return accountCleanup.render(accountsData,app.online);
  if(route==='account-tools')return accountTools.render(accountsData,app.online);
  if(route==='settings-accounts')return accountManagement(accountsData,accountDraft,accountMessage,accountBusy,accountUncertain,app.online,hideArchivedAccounts);
  return balanceForm(route==='opening'?'opening':'reconcile',accountsData,balanceDraft,balancePreview,accountMessage,accountBusy,accountUncertain,app.online);
}
function initBalanceDraft(){
  if(!accountsData||balanceDraft||!['opening','reconcile'].includes(current().name))return;
  const a=accountsData.accounts.find(x=>x.id===accountKey&&!x.archived)??accountsData.accounts.find(x=>!x.archived);
  if(!a)return;
  balanceDraft={id:a.id,as_of:accountsData.as_of.slice(0,19),amount:'',opening_date:a.opening_date??today(),resolution:'matched',note:''};
}
async function loadAccounts(){
  if(!canSend())return;
  void loadPortfolioValue();
  const owner=generation,turn=++accountTurn;
  try{
    const data=await api.portalAccounts();
    if(owner!==generation||turn!==accountTurn||!canSend())return;
    accountsData=data;accountTools.init(data);accountCleanup.init(data);if(current().name==='account-cleanup')await accountCleanup.load();if(owner!==generation||turn!==accountTurn||!canSend())return;if(!accountUncertain)accountMessage='';initBalanceDraft();
  }catch(error){if(owner===generation&&turn===accountTurn){accountsData=null;accountMessage=error instanceof LedgerError?error.message:'暫時無法讀取帳戶，請重新讀取。';}}
  finally{if(owner===generation&&turn===accountTurn)paint();}
}
async function sendAccount(){
  if(!canSend()||!accountRequest||accountBusy)return;
  const request=accountRequest,owner=generation;accountBusy=true;accountMessage='';paint();
  try{
    await api.portalAccountWrite(request.path,request.body);
    if(owner!==generation||!live())return;
    accountUncertain=false;accountRequest=null;accountDraft=null;balanceDraft=null;balancePreview=null;previewInputs=null;
    await readLedger();await loadAccounts();
    if(owner===generation)accountMessage=request.path==='accounts/archive'
      ? request.body.archived?'已封存帳戶。':'已恢復帳戶。'
      : '已儲存。帳戶選單及餘額已更新。';
  }catch(error){
    if(owner!==generation||!live())return;
    accountUncertain=!(error instanceof LedgerError&&error.status>=400&&error.status<500);
    accountMessage=error instanceof LedgerError?error.message:'尚未確認儲存結果，請重試原請求。';
    if(!accountUncertain){accountRequest=null;balancePreview=null;previewInputs=null;}
  }finally{if(owner===generation){accountBusy=false;paint();}}
}
async function previewBalance(){
  if(!canSend()||accountBusy||accountUncertain||!balanceDraft)return;
  const owner=generation,turn=accountTurn,route=current().name,d=balanceDraft,kind=route==='opening'?'opening':'reconcile';
  const body:Record<string,unknown>={id:d.id,as_of:d.as_of+(d.as_of.length===16?':00':'')+'+08:00',amount:d.amount};
  if(kind==='opening')body.opening_date=d.opening_date;else{body.resolution=d.resolution;body.note=d.note;}
  accountBusy=true;accountMessage='';balancePreview=null;previewInputs=null;paint();
  try{
    const p=await api.portalAccountPreview(kind,body);
    if(owner!==generation||turn!==accountTurn||current().name!==route||!live())return;
    balancePreview=p;previewInputs=body;
  }catch(error){if(owner===generation)accountMessage=error instanceof LedgerError?error.message:'無法取得預覽，本次未確認寫入。請重試預覽。';}
  finally{if(owner===generation){accountBusy=false;paint();}}
}

async function sendMetadata(){
  if(!metadataRequest||!canSend()||metadataBusy)return;
  const request=metadataRequest,owner=generation;metadataBusy=true;portalMessage='';paint();
  try{
    await api.portalManage(request.kind,request.action,request.body);
    if(owner!==generation||!live())return;
    metadataUncertain=false;metadataRequest=null;metadataDraft=null;portalLoaded='';
    await readLedger();await loadPortal(true);portalMessage='已儲存，記帳選單已更新。';
  }catch(error){
    if(owner!==generation||!live())return;
    metadataUncertain=!(error instanceof LedgerError&&error.status>=400&&error.status<500);
    portalMessage=error instanceof LedgerError?error.message:'尚未確認儲存結果，請重試原請求或重新讀取核對。';
    if(!metadataUncertain)metadataRequest=null;
  }finally{if(owner===generation){metadataBusy=false;paint();}}
}


function templateInputs(form:HTMLFormElement):TemplateBody{
 const f=new FormData(form),account_key=String(f.get('account_key')??'');
 const currency=app.catalog?.accounts.find(a=>a.account_key===account_key)?.currency??templateDraft?.template.currency??'TWD';
 return {type:String(f.get('type')) as 'expense'|'income',amount:String(f.get('amount')??'').trim()||null,currency,account_key,category_key:String(f.get('category_key')??''),merchant:String(f.get('merchant')??'').trim(),note:String(f.get('note')??'').trim()||null,tag_ids:f.getAll('tag_ids').map(String),...(f.get('type')==='expense'&&f.get('project_id')?{project_id:String(f.get('project_id'))}:{})};
}
async function loadTemplates(){
 if(!canSend()||!capabilities?.features.templates_write||templateBusy)return;
 const turn=++templateTurn,owner=generation;templateBusy=true;templateMessage='';paint();
 try{const data=await api.portalTemplates();if(owner===generation&&turn===templateTurn&&canSend())templatesData=data;}
 catch(error){if(owner===generation&&turn===templateTurn&&live())templateMessage=error instanceof LedgerError?error.message:'無法讀取範本，請重新讀取。';}
 finally{if(owner===generation&&turn===templateTurn){templateBusy=false;paint();}}
}
async function sendTemplate(){
 if(!templateRequest||!canSend()||templateBusy)return;
 const request=templateRequest,owner=generation;templateBusy=true;templateMessage='';paint();
 try{
  await api.portalTemplateWrite(request.action,request.body);if(owner!==generation||!live())return;
  templateUncertain=false;templateRequest=null;templateDraft=null;
  try{const data=await api.portalTemplates();if(owner!==generation||!canSend())return;templatesData=data;templateMessage='範本已儲存；沒有新增或修改帳務。';}
  catch{if(owner===generation&&live())templateMessage='範本已儲存，清單更新失敗；請重新讀取範本。';}
 }catch(error){if(owner!==generation||!live())return;templateUncertain=!(error instanceof LedgerError&&error.status>=400&&error.status<500);templateMessage=error instanceof LedgerError?error.message:'尚未確認範本儲存結果，請重試原請求。';if(!templateUncertain)templateRequest=null;}
 finally{if(owner===generation){templateBusy=false;paint();}}
}
function startTemplate(data:TemplateBody,name:string){
 if(!canSend()||!capabilities?.features.templates_write)return;
 templateDraft={id:'webtpl:'+crypto.randomUUID(),name,template:structuredClone(data)};
 navigate('/settings/templates');
}
async function useNotice(id:string){
  if(!canSend()||notificationDrafts.busy)return;
  const owner=generation;
  try{
    app.catalog=privateCatalog(await api.catalog());
    if(owner!==generation||!canSend())return;
    const draft=notificationDrafts.prefill(id,app.catalog);
    if(!draft)return;
    navigate('/new');
    await openEntry({copy:true,keep:true,prefill:{type:'expense',tab:'expense',amt:draft.amt,cur:draft.cur,acc:draft.acc||null,cat:draft.cat||null,m:draft.m,note:'',tags:[],proj:'',key:draft.key,date:draft.date,time:draft.time},target:'page'});
  }catch{if(owner===generation&&live())notificationDrafts.fail('無法開啟記帳表單，請重新讀取。');}
}

async function useTemplate(id:string){
 if(!canSend()||templateBusy||templateUncertain)return;
 const owner=generation;templateBusy=true;templateMessage='';paint();
 try{
  const [data,catalog]=await Promise.all([api.portalTemplates(),api.catalog()]);
  if(owner!==generation||!canSend())return;
  templatesData=data;app.catalog=privateCatalog(catalog);
  const item=data.rows.find(x=>x.id===id),t=item?.template;
  if(!item?.available||!t||!app.catalog.accounts.some(a=>a.account_key===t.account_key)||!app.catalog.categories.flatMap(c=>[c,...c.children]).some(c=>c.category_key===t.category_key)||t.tag_ids.some(id=>!app.catalog!.tags.some(x=>x.tag_id===id))||t.project_id&&!app.catalog.projects_active.some(p=>p.project_id===t.project_id)){templateMessage=item?.unavailable_reason??'範本或選項已變更，請重新讀取後修改。';return;}
  templateReturn=null;templateDraft=null;navigate('/new');
  await openEntry({copy:true,prefill:{type:t.type,tab:t.type,amt:t.amount??'',cur:t.currency,acc:t.account_key,cat:t.category_key,m:t.merchant,note:t.note??'',tags:[...t.tag_ids],proj:t.project_id??''},target:'page'});
 }catch(error){if(owner===generation&&live())templateMessage=error instanceof LedgerError?error.message:'無法套用範本，請重新讀取。';}
 finally{if(owner===generation){templateBusy=false;paint();}}
}

bindPrivateEntry(async (body, form, again) => {
  if (!live() || saving) return;
  const turn = generation;
  saving = true; form.busy = true; renderEntry();
  let stored = false;
  try {
    await queue.enqueue({ key: body.idempotency_key, body, queued_at: new Date().toISOString(), kind: "from_account_key" in body ? "transfer" : "transaction", error: null });
    stored = true;
  } catch {
    form.formErr = "無法存入此裝置，這筆未儲存、也未送出。草稿只留在此畫面，可重試。";
  } finally {
    saving = false; form.busy = false;
  }
  if (stored) {
    if (turn === generation && live()) {
      syncNote = "已存入此裝置，等待同步。";
      if (entryState() === form) {if(again)nextPrivateEntry(form);else goHome();}
      await refreshQueue();
      if (turn === generation && flushing) await flushing;
      if (turn === generation) await syncApproved();
    }
  } else if (live() && entryState() === form) {
    renderEntry();
    $("#entry-page [role=alert]")?.scrollIntoView({ block: "center" });
  }
}, goHome);

actions({
  "entry-template-list"(){const e=entryState();if(!canSend()||e?.busy||saving)return;templateReturn=e?structuredClone(e):null;navigate('/settings/templates');},
  "entry-template-save"(){const e=entryState();if(!e||e.type==='transfer'||!canSend()||e.busy||saving)return;templateReturn=structuredClone(e);startTemplate({type:e.type,amount:e.amt?(calc(e.amt,curInfo(e.cur).decimals)??e.amt):null,currency:e.cur,account_key:e.acc??'',category_key:e.cat??'',merchant:e.m,note:e.note||null,tag_ids:[...e.tags],...(e.proj?{project_id:e.proj}:{})},e.m.trim()||'常用記帳');},
  "detail-template-save"(){const t=detail?.item;if(!t||t.transfer||t.linked_fee||!canSend())return;templateReturn=null;detail=null;startTemplate({type:t.type as 'expense'|'income',amount:t.amount.amount,currency:t.amount.currency,account_key:t.account.account_key,category_key:t.category?.sub?.category_key??t.category?.main.category_key??'',merchant:t.merchant??'',note:t.note,tag_ids:t.tags.map(x=>x.tag_id),...(t.project?{project_id:t.project.project_id}:{})},t.merchant||'常用記帳');},
  "template-new"(){if(!canSend()||templateBusy||templateUncertain)return;templateDraft={id:'webtpl:'+crypto.randomUUID(),name:'',template:{type:'expense',amount:null,currency:'TWD',account_key:'',category_key:'',merchant:'',note:null,tag_ids:[]}};paint();},
  "template-edit"(el){if(!canSend()||templateBusy||templateUncertain)return;const item=templatesData?.rows.find(x=>x.id===el.dataset.key);if(item){templateDraft={id:item.id,name:item.name,template:structuredClone(item.template),revision:item.revision};paint();}},
  "template-cancel"(){if(templateBusy||templateUncertain)return;templateDraft=null;paint();},
  "template-refresh"(){return loadTemplates();},
  "template-retry"(){return sendTemplate();},
  "template-use"(el){return useTemplate(el.dataset.key??'');},
  "template-return"(){if(!templateReturn||templateBusy||templateUncertain)return;const draft=templateReturn;templateReturn=null;templateDraft=null;navigate('/new');setPrivateEntry(draft);renderEntry(false);},
  "template-delete"(el){if(!canSend()||templateBusy||templateUncertain)return;const item=templatesData?.rows.find(x=>x.id===el.dataset.key);if(!item||!window.confirm('刪除此常用範本？既有帳務會保留。'))return;templateRequest={action:'delete',body:{id:item.id,expected_revision:item.revision,idempotency_key:newIdempotencyKey()}};return sendTemplate();},
  "account-cleanup-retry"(){return accountCleanup.send();},
  "account-cleanup-restore"(el){return accountCleanup.preview(el.dataset.key);},
  "account-tools-confirm"(){return accountTools.confirm();},
  "account-tools-retry"(){return accountTools.send();},
  "account-select"(el){
    accountKey=el.dataset.key??null;paint();
    if(matchMedia('(max-width:760px)').matches){
      const title=$<HTMLElement>('#account-detail-title');
      title?.focus({preventScroll:true});
      title?.scrollIntoView({block:'start'});
    }
  },
  "account-toggle-archived"(){
    hideArchivedAccounts=!hideArchivedAccounts;
    store.set(archivedAccountsPreference,hideArchivedAccounts?'1':'0');
    if(hideArchivedAccounts&&accountsData?.accounts.some(row=>row.id===accountKey&&row.archived)){
      accountKey=accountList(accountsData,accountKey,true).selected?.id??null;
    }
    paint();
  },
  "account-refresh"(){if(current().name==='account-cleanup')accountCleanup.leave();if(current().name==='account-tools')accountTools.leave();accountMessage='';return loadAccounts();},
  "account-new"(){if(accountBusy||accountUncertain)return;accountDraft={id:'webacc:'+crypto.randomUUID(),name:'',group:'bank',statement_day:'',due_day:'',credit_limit:'',archived:'false'};paint();},
  "account-edit"(el){if(accountBusy||accountUncertain)return;const a=accountsData?.accounts.find(x=>x.id===el.dataset.key);if(!a)return;accountDraft={id:a.id,name:a.name,group:a.group,revision:a.revision,archived:String(a.archived),statement_day:String(a.statement_day??''),due_day:String(a.due_day??''),credit_limit:a.credit_limit??''};paint();},
  "account-archive-foreign"(el){
    if(!canSend()||accountBusy||accountUncertain||current().name!=='settings-accounts')return;
    const account=accountsData?.foreign_accounts?.find(row=>row.id===el.dataset.key);
    if(!account?.revision)return;
    accountRequest={path:'accounts/archive',body:{
      id:account.id,expected_revision:account.revision,archived:!account.archived,idempotency_key:newIdempotencyKey(),
    }};
    return sendAccount();
  },
  "account-cancel"(){if(!accountBusy&&!accountUncertain){accountDraft=null;paint();}},
  "account-retry"(){return sendAccount();},
  "account-confirm"(){if(accountBusy||accountUncertain||!balancePreview||!previewInputs)return;accountRequest={path:(current().name==='opening'?'opening':'reconcile')+'/confirm',body:{...previewInputs,expected_preview:balancePreview.proof,idempotency_key:newIdempotencyKey()}};return sendAccount();},
  "metadata-new"(){if(metadataBusy||metadataUncertain)return;metadataDraft={id:(current().name==='categories'?'webcat:':'webtag:')+crypto.randomUUID(),name:'',kind:'expense',parent_key:''};metadataRequest=null;paint();},
  "metadata-edit"(el){if(metadataBusy||metadataUncertain)return;const kind=current().name as 'categories'|'tags',item=metadata?.[kind].find(x=>x.id===el.dataset.key);if(!item)return;metadataDraft={id:item.id,name:item.name,kind:item.kind??'expense',parent_key:item.parent_key??'',is_hidden:String(!!item.is_hidden),revision:item.revision};metadataRequest=null;paint();},
  "metadata-structure"(el){
    if(metadataBusy||metadataUncertain||!capabilities?.features.category_structure)return;
    const item=metadata?.categories.find(x=>x.id===el.dataset.key);
    if(!item)return;
    metadataDraft={mode:'structure',id:item.id,kind:item.kind??'expense',revision:item.revision,
      parent_key:item.parent_key??'',sort_order:String(item.sort_order)};
    metadataRequest=null;paint();
  },
  "metadata-cancel"(){if(metadataBusy||metadataUncertain)return;metadataDraft=null;metadataRequest=null;paint();},
  "metadata-retry"(){return sendMetadata();},
  "metadata-delete"(){if(!metadataDraft||metadataBusy||metadataUncertain)return;if(!window.confirm('刪除此標籤？仍被紀錄使用時會保留。'))return;metadataRequest={kind:'tags',action:'delete',body:{id:metadataDraft.id,expected_revision:metadataDraft.revision,idempotency_key:newIdempotencyKey()}};return sendMetadata();},
  "portal-copy"(){
    const t=detail?.item;if(!t||!app.catalog||mutationBusy)return;
    const transfer=t.transfer,out=transfer?.leg==='out';
    const prefill={type:transfer?'transfer' as const:t.type==='income'?'income' as const:'expense' as const,tab:transfer?'transfer' as const:t.type==='income'?'income' as const:'expense' as const,
      amt:transfer?(out?t.amount.amount:transfer.counterpart.amount.amount):t.amount.amount,
      acc:transfer?(out?t.account.account_key:transfer.counterpart.account_key):t.account.account_key,
      to:transfer?(out?transfer.counterpart.account_key:t.account.account_key):null,
      cat:transfer?transfer.fee_category_key??null:t.category?.sub?.category_key??t.category?.main.category_key??null,
      fee:transfer?.fee?.amount??'',m:t.merchant??'',note:t.note??'',tags:t.tags.map(x=>x.tag_id),proj:t.type==='expense'&&app.catalog?.projects_active.some(p=>p.project_id===t.project?.project_id)?t.project!.project_id:''};
    detail=null;historyOpen=false;navigate('/new');void openEntry({copy:true,prefill,target:'page'});
  },
  "extras-show"(el){return recordExtras.show(Number(el.dataset.id));},
  "extras-photo"(el){if(el.dataset.id)return recordExtras.photo(el.dataset.id);},
  "extras-remove"(el){if(el.dataset.id)return recordExtras.remove(el.dataset.id);},
  "extras-retry"(){return recordExtras.retry();},
  "trash-schedule-retry"(){return organizationPanel.schedule();},
  "obligation-load"(){return obligations.load();},
  "notice-load"(){return notificationDrafts.load();},
  "notice-retry"(){return notificationDrafts.retry();},
  "notice-dismiss"(el){if(el.dataset.id&&window.confirm('略過這筆通知？不會建立紀錄。'))return notificationDrafts.dismiss(el.dataset.id);},
  "notice-use"(el){return useNotice(el.dataset.id??'');},
  "obligation-retry"(){return obligations.retry();},
  "obligation-cancel"(){obligations.cancel();},
  "obligation-open"(el){
    const action=el.dataset.action;
    if(action==='open'||action==='settle'||action==='reverse')obligations.open(action,el.dataset.id??'');
  },
  "planning-load"(){return planningPanel.load();},
  "planning-tab"(el){planningPanel.selectTab(el.dataset.key??'');},
  "planning-reminders"(){return planningPanel.readReminders();},
  "planning-project-detail"(el){if(el.dataset.id)return planningPanel.projectDetail(el.dataset.id);},
  "planning-retry"(){return planningPanel.retry();},
  "planning-cancel"(){planningPanel.cancel();},
  "planning-open"(el){planningPanel.open(el.dataset.action as PlanAction,el.dataset.id,el.dataset.category,el.dataset.currency);},
  "planning-project-search"(el){
    if(!canSend()||!el.dataset.id||!el.dataset.start||!el.dataset.end)return;
    const to=[el.dataset.end,today()].sort()[0];
    const from=[el.dataset.start,addDays(to,-365)].sort()[1];
    if(from>to)return;
    historyOpen=true;historyQuery={from,to,project:el.dataset.id,type:'expense',limit:25};
    window.scrollTo(0,0);return readHistory();
  },
  "card-load"(){return cardPanel.load();},
  "card-retry"(){return cardPanel.retry();},
  "card-close-refund"(){return cardPanel.closeRefund();},
  "card-refund-start"(){
    const item=detail?.item;
    if(item&&canSend()&&cardPanel.refundFor(item))navigate('/settings/card-statements');
  },
  "card-action"(el){return cardPanel.action(el.dataset.key as CardAction,el.dataset.id?{line:Number(el.dataset.id)}:{});},
  "fx-load"(){return fxPanel.load();},
  "fx-retry"(){return fxPanel.retry();},
  "fx-confirm"(){return fxPanel.confirm();},
  "fx-cancel"(){return fxPanel.cancelQuote();},
  "organization-open"(){return organizationPanel.show();},
  "organization-retry"(){return organizationPanel.send();},
  "portal-retry"(){return loadPortal(true);},
  "portal-period"(el){
    if(portalBusy)return;
    reportTo=today();const key=el.dataset.key;
    reportFrom=key==='today'?reportTo:key==='week'?weekStart(reportTo):key==='year'?reportTo.slice(0,4)+'-01-01':monthStart(monthOf(reportTo));
    saveReportFilters();
    return loadPortal(true);
  },
  "portal-theme"(el){
    const value=el.dataset.key!;
    if(!['light','dark','system'].includes(value))return;
    if(value==='system')delete document.documentElement.dataset.theme;else document.documentElement.dataset.theme=value;
    store.set('fin-theme',value);paint();
  },
  async "portal-check-update"(){
    try{await navigator.serviceWorker?.getRegistration('/finance/')?.then(r=>r?.update());portalMessage='已檢查更新。請先完成手上的紀錄，再重新整理並登入。';}
    catch{portalMessage='無法檢查更新，請連線後再試。';}paint();
  },
  "portal-edit"(){if(detail?.item&&canSend()&&!mutationBusy){editing=true;editDraft={};mutationMessage='';paint();}},
  "portal-edit-cancel"(){if(!mutationBusy){editing=false;editDraft={};mutationMessage='';paint();}},
  "portal-delete"(){if(canSend()&&!mutationBusy){deleteConfirm=true;mutationMessage='';paint();}},
  "portal-delete-cancel"(){if(!mutationBusy){deleteConfirm=false;paint();}},
  "portal-delete-confirm"(){if(detail?.item&&deleteConfirm)return mutateRecord('delete',detail.id,{expected_version:detail.item.version});},
  "portal-restore"(el){return mutateRecord('restore',Number(el.dataset.id),{});},
  "ios-history-open"(el) {
    if (!canSend() || !capabilities?.features.cash_expense_history) return;
    historyOpen = true; historyQuery = { from: monthStart(monthOf(today())), to: today(), limit: 25,
      ...(el.dataset.key ? {account:el.dataset.key} : activeTab() === 'accounts' && accountKey ? { account: accountKey } : {}),
      ...(el.dataset.currency?{currency:el.dataset.currency}:{}) };
    window.scrollTo(0, 0); void readHistory();
  },
  "report-drilldown"(el) {
    if(!canSend()||!capabilities?.features.advanced_search||!pageReport)return;
    const from=el.dataset.from??pageReport.from,to=el.dataset.to??pageReport.to;
    if(from<pageReport.from||to>pageReport.to||from>to)return;
    historyOpen=true;historyQuery={from,to,limit:25,mode:'report',currency:el.dataset.currency||'TWD',
      ...(pageReport.exclude_projects?{exclude_projects:'true'}:{}),
      ...(el.dataset.category?{category:el.dataset.category}:{}),...(el.dataset.merchant?{merchant:el.dataset.merchant}:{}),...(el.dataset.type?{type:el.dataset.type}:{})};
    window.scrollTo(0,0);void readHistory();
  },
  "bulk-edit-toggle"(){activeBulk().toggle();},
  "bulk-edit-select"(el){const form=el.closest('form');if(form)activeBulk().selectLoaded(form,true);},
  "bulk-edit-clear"(el){const form=el.closest('form');if(form)activeBulk().selectLoaded(form,false);},
  "bulk-edit-confirm"(){return activeBulk().confirm();},
  "bulk-edit-retry"(){return activeBulk().send();},
  async "search-export"(){
    if(!canSend()||historyBusy||!historyPage?.coverage.snapshot||!historyPage.coverage.complete)return;
    const form=document.querySelector<HTMLFormElement>('#ios-history-search');
    const normalized=(q:HistoryQuery)=>JSON.stringify(Object.entries(q).filter(([k,v])=>k!=='limit'&&!!v&&!(k==='sort'&&v==='newest')&&!(k==='currency'&&v==='TWD')).sort(([a],[b])=>a.localeCompare(b)));
    if(!form)return;
    if(normalized(formQuery(form,historyQuery))!==normalized(historyQuery)){historyQuery=formQuery(form,historyQuery);await readHistory();if(historyPage&&!historyError){historyError='已依新條件重新查詢，請確認結果後再匯出。';paint();}return;}
    const turn=++historyTurn,owner=generation,snapshot=historyPage.coverage.snapshot;
    historyBusy=true;historyError='';paint();
    try{
      const data=await api.portalExport({...historyQuery,snapshot});
      if(owner!==generation||turn!==historyTurn||!canSend()||!historyOpen)return;
      if(data.coverage.snapshot!==snapshot||!data.coverage.complete||!/^finova-\d{4}-\d{2}-\d{2}-\d{4}-\d{2}-\d{2}\.csv$/.test(data.filename)||!data.csv.startsWith('\ufeff'))throw new Error('Invalid export');
      const url=URL.createObjectURL(new Blob([data.csv],{type:'text/csv;charset=utf-8'}));
      const a=document.createElement('a');a.href=url;a.download=data.filename;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
      historyError=`已匯出全部 ${data.summary.count} 筆符合條件的紀錄。`;
    }catch(error){if(owner===generation&&turn===historyTurn&&live())historyError=error instanceof LedgerError?error.message:'匯出失敗，請重新查詢後再試。';}
    finally{if(owner===generation&&turn===historyTurn){historyBusy=false;paint();}}
  },
  "ios-history-more"() { return readHistory(true); },
  "ios-history-back"() { closeHistory(); },
  "ios-reload-shell"() { location.reload(); },
  "ios-add"() {
    if (!live() || !formReady() || saving) return;
    entryAccount = activeTab() === "accounts" && app.catalog?.accounts.find(a=>a.account_key===accountKey)?.group!=='credit_card' ? accountKey : null;
    navigate("/new");
    history.replaceState({ finovaEntry: true }, "");
  },
  "ios-entry-back"() { if (live() && !saving) goHome(); },
  "ios-theme"() {
    const theme = effTheme() === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = theme; store.set("fin-theme", theme); paint();
  },
  "ios-account"(el) {
    if (!live() || !app.catalog?.accounts.some(a => a.account_key === el.dataset.key)) return;
    accountKey = el.dataset.key!; paint();
  },
  "ios-day"(el) {
    if (!live() || !rows?.some(t => t.date === el.dataset.key)) return;
    selectedDay = el.dataset.key!; viewedMonth = monthOf(selectedDay); paint();
  },
  "ios-all-dates"() { if (live()) { selectedDay = null; paint(); } },
  "ios-month"(el) {
    if (!live() || !rows || !dateMonths(rows).includes(el.dataset.key ?? "")) return;
    const move = el.ariaLabel;
    viewedMonth = el.dataset.key!; paint();
    if (document.activeElement === document.body) {
      const buttons = $$<HTMLButtonElement>(".ios-cal-head button");
      (buttons.find(b => !b.disabled && b.ariaLabel !== move) ?? $<HTMLElement>("[data-a=ios-all-dates]"))?.focus({ preventScroll: true });
    }
  },
  "ios-read"() { return readLedger(); },
  "ios-to-queue"() {
    if (!live()) return;
    if (!$("#ios-pending")) navigate("/settings");
    const heading = $("#ios-pending");
    heading?.scrollIntoView({ block: "center" }); heading?.focus({ preventScroll: true });
  },
  "ios-detail"(el) {
    if (!canSend()) return;
    const id = Number(el.dataset.id);
    if (!Number.isSafeInteger(id) || id < 1 || !rows?.some(t => t.id === id) && !historyRows.some(t => t.id === id) && lastConfirmed?.id !== id) return;
    const model: Detail = { id, scrollY: window.scrollY, state: "loading" };
    detail = model;
    const result = loadDetail(model);
    window.scrollTo(0, 0); $("#ios-page-title")?.focus({ preventScroll: true });
    return result;
  },
  "ios-detail-back"() { if (live()) closeDetail(); },
  "ios-detail-retry"() { if (detail&&!mutationBusy) return loadDetail(detail); },
  "ios-refresh"() { return refresh(); },
  "ios-open-device"() { if (trustedDevices) { deviceLocked = false; return refresh(); } },
  async "ios-logout"() {
    if (logoutRunning || !ownerActive()) return;
    if (trustedDevices) {
      deviceLocked = true;
      authNote = "";
      lockOwner();
      navigate("/", { replace: true });
      return;
    }
    logoutRunning = true;
    authNote = "此畫面已鎖定。伺服器未確認登出；舊登入會到期，或在下次登入時失效。";
    try {
      const done = logoutOwner();
      navigate("/", { replace: true });
      if (await done) authNote = "已登出。未同步的紀錄會留在此裝置。";
    } catch { /* local lock already happened; do not claim server revocation */ }
    finally { logoutRunning = false; paint(); }
  },
  async "ios-discard"(el) {
    if (!live()) return;
    const item = pending?.find((x) => x.key === el.dataset.id && x.error && x.error.code !== queue.PWA_CONFLICT_CODE);
    if (!item) return;
    try { await queue.discardPwaRejection(item.key); await refreshQueue(); }
    catch { if (live()) { syncNote = "無法移除：此裝置儲存不可用。"; paint(); } }
  },
});
document.body.classList.add("ios-private");
$("#railnav")!.setAttribute("aria-label", "主導覽");
startEvents();
startRouter(() => {
  openPlanningAlerts=current().name==='planning'&&current().query.get('tab')==='alerts';
  if (current().name !== 'accounts') resetPortfolioValue();
  recordExtras.reset();if(current().name!=='obligations')obligations.reset();if(current().name!=='notification-drafts')notificationDrafts.reset();
  templateTurn++;if(!templateRequest&&!templateUncertain)templateBusy=false;
  if(!templateBusy&&!templateUncertain&&current().name!=='templates')templateDraft=null;
  if(!['templates','new'].includes(current().name))templateReturn=null;
  accountTools.leave();accountCleanup.leave();organizationPanel.leave();accountTurn++;accountsData=null;accountMessage='';
  if(!accountBusy&&!accountUncertain){accountDraft=null;balanceDraft=null;balancePreview=null;previewInputs=null;accountRequest=null;}
  if(!metadataBusy&&!metadataUncertain){metadataDraft=null;metadataRequest=null;}
  portalTurn++;portalBusy=false;portalLoaded="";pageReport=null;portalMessage="";editing=false;deleteConfirm=false;editDraft={};changes=null;mutationMessage="";
  detail = null;
  bulkEditor.leave(); bulkRestore.leave(); historyOpen = false; historyRows = []; historyPage = null; historyBusy = false; historyTurn++;
  if (current().name !== "new") { setPrivateEntry(null); entryAccount = null; }
  paint(); window.scrollTo(0, 0);
  void loadPortal();
  if (!live() || current().name === "new") return;
  const add = restoreAddFocus ? $$<HTMLElement>("[data-a=ios-add]:enabled").find(el => el.getClientRects().length) : null;
  restoreAddFocus = false;
  (add ?? $<HTMLElement>("#ios-page-title"))?.focus({ preventScroll: true });
});
window.addEventListener(ownerChange, () => {
  if (!ownerActive()) lockView();
  paint();
});
document.addEventListener("keydown", e => {
  if (e.key !== "Escape" || !live() || saving) return;
  if (detail) closeDetail();
  else if (historyOpen) closeHistory();
  else if (current().name === "new") {
    const pickerBack = $("#entry-page [data-a=e-pick-back]");
    if (pickerBack) pickerBack.click(); else goHome();
  }
});
matchMedia("(prefers-color-scheme: light)").addEventListener?.("change", paint);
function keepEditDraft(e:Event){
  const target=e.target as HTMLInputElement;
  accountTools.input(target);accountCleanup.input(target);organizationPanel.input(target);cardPanel.input(target);fxPanel.input(target);planningPanel.input(target);activeBulk().input(target);
  if(target instanceof HTMLInputElement)recordExtras.input(target);
  obligations.input(target);
  if(target.form?.id==='portal-template-form'&&templateDraft&&!templateBusy&&!templateUncertain){templateDraft.name=String(new FormData(target.form).get('name')??'');const before=templateDraft.template.currency;templateDraft.template=templateInputs(target.form);if(target.name==='type'){templateDraft.template.category_key='';delete templateDraft.template.project_id;}if(target.name==='account_key'&&before!==templateDraft.template.currency)templateDraft.template.amount=null;if(target.name==='type'||target.name==='account_key')paint();}
  if(target.form?.id==='portal-account-form'&&accountDraft&&!accountBusy&&!accountUncertain&&target.name){
    accountDraft[target.name]=target.type==='checkbox'?String(target.checked):target.value;
    if(target.name==='group')paint();
  }
  if(target.form?.id==='portal-balance-form'&&balanceDraft&&!accountBusy&&!accountUncertain&&target.name){
    balanceDraft[target.name==='account_key'?'id':target.name]=target.value;balancePreview=null;previewInputs=null;
    if(target.name==='account_key'){accountKey=target.value;balanceDraft.amount='';balanceDraft.opening_date=accountsData?.accounts.find(x=>x.id===target.value)?.opening_date??today();paint();}
    else document.querySelector('.portal-preview')?.remove();
  }
  if(target.form?.id==='portal-edit'&&target.name){
    if(target.name==='tag_ids')editDraft.tags_json=JSON.stringify(new FormData(target.form).getAll('tag_ids'));else editDraft[target.name]=target.value;
  }
  if(target.form?.id==='portal-metadata-form'&&metadataDraft&&!metadataBusy&&!metadataUncertain&&target.name){
    metadataDraft[target.name]=target.type==='checkbox'?String(target.checked):target.value;
    if(target.name==='kind'){metadataDraft.parent_key='';paint();}
  }
  if(target.form?.id==='portal-report-search')readReportFilters(target.form);
}
document.addEventListener('input',keepEditDraft);
document.addEventListener('change',keepEditDraft);
document.addEventListener('toggle',event=>{
  if(event.target instanceof HTMLDetailsElement)planningPanel.toggle(event.target);
},true);
document.addEventListener("submit", async (e) => {
  const form = e.target as HTMLFormElement;
  if(form.id.startsWith('extras-')){e.preventDefault();await recordExtras.submit(form);return;}
  if(form.id==='trash-schedule-form'){e.preventDefault();await organizationPanel.schedule(form);return;}
  if(form.id==='obligation-form'){e.preventDefault();await obligations.submit(form);return;}
  if(form.id.startsWith('plan-')){e.preventDefault();await planningPanel.submit(form);return;}
  if(form.id.startsWith('card-')){e.preventDefault();await cardPanel.submit(form);return;}
  if(form.id.startsWith('fx-')){e.preventDefault();await fxPanel.submit(form);return;}
  if(form.id==='organization-preview'){e.preventDefault();await organizationPanel.preview();return;}
  if(form.id==='organization-confirm'){e.preventDefault();await organizationPanel.confirm();return;}
  if(form.id==='bulk-edit-form'){e.preventDefault();await activeBulk().preview();return;}
  if(form.id==='account-cleanup-form'){e.preventDefault();await accountCleanup.preview();return;}
  if(form.id==='account-cleanup-confirm-form'){e.preventDefault();await accountCleanup.confirm();return;}
  if(['account-tools-series','account-tools-batch','account-tools-impact'].includes(form.id)){e.preventDefault();await accountTools.read(form.id==='account-tools-series'?'series':form.id==='account-tools-batch'?'batch':'impact');return;}
  if(form.id==='portal-template-form'){e.preventDefault();if(!templateDraft||!canSend()||templateBusy||templateUncertain)return;const edit=!!templateDraft.revision;templateDraft.template=templateInputs(form);templateDraft.name=String(new FormData(form).get('name')??'');templateRequest={action:edit?'update':'create',body:{idempotency_key:newIdempotencyKey(),id:templateDraft.id,name:templateDraft.name,template:templateDraft.template,...(edit?{expected_revision:templateDraft.revision}:{})}};await sendTemplate();return;}
  if(form.id==='portal-account-form'){
    e.preventDefault();if(!accountDraft||!canSend()||accountBusy||accountUncertain)return;
    const d=accountDraft,edit=!!d.revision,card=d.group==='credit_card';
    const body:Record<string,unknown>={id:d.id,name:d.name,idempotency_key:newIdempotencyKey(),statement_day:card&&d.statement_day?Number(d.statement_day):null,due_day:card&&d.due_day?Number(d.due_day):null,credit_limit:card&&d.credit_limit?d.credit_limit:null};
    if(edit){body.expected_revision=d.revision;body.archived=d.archived==='true';}else body.group=d.group;
    accountRequest={path:'accounts/'+(edit?'update':'create'),body};await sendAccount();return;
  }
  if(form.id==='portal-balance-form'){e.preventDefault();await previewBalance();return;}
  if(form.id==='portal-metadata-form'){
    e.preventDefault();if(!metadataDraft||!canSend()||metadataBusy||metadataUncertain)return;
    const kind=current().name as 'categories'|'tags',d=metadataDraft,edit=!!d.revision;
    if(d.mode==='structure'){
      metadataRequest={kind:'categories',action:'structure',body:{id:d.id,parent_key:d.parent_key||null,
        sort_order:Number(d.sort_order),expected_revision:d.revision,idempotency_key:newIdempotencyKey()}};
      await sendMetadata();return;
    }
    const body:Record<string,unknown>={idempotency_key:newIdempotencyKey(),id:d.id,name:d.name};
    if(edit)body.expected_revision=d.revision;
    if(kind==='categories'){if(edit)body.is_hidden=d.is_hidden==='true';else{body.kind=d.kind;body.parent_key=d.parent_key||null;}}
    metadataRequest={kind,action:edit?'update':'create',body};await sendMetadata();return;
  }
  if(form.id==='portal-report-search'){
    e.preventDefault();if(!canSend()||portalBusy)return;
    readReportFilters(form);saveReportFilters();
    await loadPortal(true);return;
  }
  if(form.id==='portal-edit'){
    e.preventDefault();if(!canSend()||mutationBusy||!detail?.item)return;
    const formData=new FormData(form);
    editDraft=Object.fromEntries([...formData].map(([k,v])=>[k,String(v)]));
    editDraft.tags_json=JSON.stringify(formData.getAll('tag_ids'));
    const {tags_json,tag_ids,...fields}=editDraft;void tags_json;void tag_ids;
    const patch:Record<string,unknown>={...fields,occurred_at:editDraft.occurred_at+(editDraft.occurred_at.length===16?':00':'')+'+08:00'};
    if(!detail.item.transfer){
      patch.tag_ids=formData.getAll('tag_ids');
      if(formData.has('project_id'))patch.project_id=fields.project_id||null;
    }
    await mutateRecord('update',detail.id,{expected_version:detail.item.version,patch});return;
  }
  if (form.id === 'ios-history-search') {
    e.preventDefault();
    if (!live() || historyBusy || !historyOpen) return;
    const data = new FormData(form);
    historyQuery = capabilities?.features.advanced_search?formQuery(form,historyQuery):{ from: String(data.get('from') ?? ''), to: String(data.get('to') ?? ''), limit: 25,
      ...(data.get('account') ? { account: String(data.get('account')) } : {}) };
    await readHistory(); return;
  }
  if (form.id !== "ios-login") return;
  e.preventDefault();
  const input = form.querySelector<HTMLInputElement>("#owner-credential")!;
  if (trustedDevices || loginAttempt || logoutRunning || live() || !input.value || !app.online || shellState !== "safe") return;
  let credential = input.value; input.value = "";
  loginAttempt = true; authNote = ""; paint();
  try {
    const result = loginOwner(credential);
    credential = "";
    await result;
  } catch { authNote = "登入未成功，請確認憑證與連線後重試。"; }
  finally { credential = ""; loginAttempt = false; paint(); }
  if (live()) await refresh(false);
});
window.addEventListener("offline", () => {
  app.online = false;privateEntryNetwork(); readTurn++; rows = null; lastConfirmed = null;
  resetPortfolioValue();
  homeBudget=undefined;homeReminders=undefined;
  accountTools.offline();accountCleanup.offline();organizationPanel.leave();bulkEditor.leave();bulkRestore.leave();accountsData=null;accountTurn++;balancePreview=null;previewInputs=null;accountMessage='目前離線，連線後才能讀取帳戶或確認操作。';
  pageReport=null;settingsInfo=null;trashItems=null;changes=null;portalTurn++;portalBusy=false;portalLoaded="";portalMessage="目前離線，連線後才能讀取帳本及操作修改。";
  historyRows = []; historyPage = null; historyBusy = false; historyTurn++;
  if (detail) detail = { id: detail.id, scrollY: detail.scrollY, state: "error" };
  paint();
});
window.addEventListener("online", () => { app.online = true;privateEntryNetwork(); void refresh(); });
window.setInterval(() => {
  if (document.visibilityState === 'visible' && $('#portfolio-value')) void loadPortfolioValue();
}, 15_000);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  app.online = navigator.onLine;
  void refresh();
});
window.addEventListener("pagehide", lockOwner);
window.addEventListener("pageshow", (e) => { if (e.persisted) { app.online = navigator.onLine; lockOwner(); if (trustedDevices) void refresh(); } });
bindPullToRefresh({ enabled: () => current().name !== "new", refresh: async () => { await refresh(); } });
function isStaticWorker(worker: ServiceWorker | null) {
  if (!worker) return Promise.resolve(false);
  return new Promise<boolean>((resolve) => {
    const ch = new MessageChannel();
    const done = (ok: boolean) => { clearTimeout(timer); ch.port1.close(); resolve(ok); };
    const timer = setTimeout(() => done(false), 450);
    ch.port1.onmessage = (e) => done(e.data === "finova-static-only-v1");
    try { worker.postMessage("finova-static-only-v1", [ch.port2]); } catch { done(false); }
  });
}
async function startShell() {
  // A legacy worker also sees subresource fetches by its controlled pages. Do not
  // start any owner API traffic until we have replaced it with the static-only worker.
  if (import.meta.env.PROD && "serviceWorker" in navigator) {
    const workers = navigator.serviceWorker;
    void workers.register("/finance/sw.js", { scope: "/finance/", updateViaCache: "none" }).catch(() => {});
    for (let i = 0; i < 18; i++) {
      if (await isStaticWorker(workers.controller)) break;
      if (!workers.controller && !navigator.onLine) break;
      await new Promise((resolve) => setTimeout(resolve, 150));
    }
    shellState = workers.controller && !(await isStaticWorker(workers.controller)) ? "blocked" : "safe";
  } else shellState = "safe";
  if (shellState === "blocked") authNote = "仍由舊版離線程式控制；確認新版就緒前不讀取帳本。";
  await refresh();
}
void startShell();
