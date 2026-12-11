/* The formal cash portal uses the original rail/tabbar, account groups, calendar and rows.
 * This adapter deliberately does not import the original views (which require the demo/full API).
 * All ledger markup renders only from the owner's live, in-memory v1 response. */
import type { AccountOption, Transaction } from "../types/ledger";
import { addDays, daysBetween, dow, monthEnd, monthLabel, monthOf, monthStart, splitDT, today, wd, weekStart } from "../lib/dates";
import { esc, ic } from "../lib/dom";
import { fmt, MINUS } from "../lib/money";
import { href } from "../router";
import { catColor, catIconName, emptyState, SOURCE_TEXT, transactionTitle } from "./components";

export const RECENT_LIMIT = 25;
export type Tab = "accounts" | "daily" | "home" | "reports" | "settings" | "planning";
const lockedNav = (label: string, icon: string, css = "") => `<span class="ios-nav-off ${css}" role="link" aria-disabled="true" aria-label="${label} · 未開放" title="${label} · 未開放">${ic(icon)}<span aria-hidden="true">${label}<br>未開放</span></span>`;
const navLink = (path: string, label: string, icon: string, css: string, active: boolean) =>
  `<a class="${css}" href="${href(path)}" aria-label="${label}" ${active ? 'aria-current="page"' : ""} data-tip="${label}">${ic(icon)}<span aria-hidden="true">${label}</span></a>`;
const add = (cls: string, enabled: boolean) => `<button type="button" class="${cls}" aria-label="新增記錄" title="${enabled ? "新增記錄" : "尚無可用的支出表單"}" data-tip="新增記錄" data-a="ios-add" ${enabled ? "" : "disabled"}>${ic("plus")}</button>`;
export function privateNav(tab: Tab, enabled: boolean, expanded = false, planning = false) {
  const accounts = (css: string) => navLink("/accounts", "帳戶總覽", "wallet", css, tab === "accounts");
  const daily = (css: string, icon: string) => navLink(expanded ? "/transactions" : "", "每日明細", icon, css, tab === "daily");
  if (expanded) return {
    rail: navLink('', '概覽', 'home', 'rbtn ios-rbtn-live', tab==='home') + accounts('rbtn ios-rbtn-live') + daily('rbtn ios-rbtn-live','list') + navLink('/reports','報表','chart','rbtn ios-rbtn-live',tab==='reports') + (planning?navLink('/planning','預算與目標','target','rbtn ios-rbtn-live',tab==='planning'):lockedNav('預算','target','rbtn')) + navLink('/reconcile','對帳','scale','rbtn ios-rbtn-live',false) + navLink('/settings','設定','gear','rbtn ios-rbtn-live',tab==='settings'),
    foot: add('rbtn add',enabled),
    bottom: accounts('ios-tab-link') + daily('ios-tab-link','cal') + add('fab',enabled) + navLink('/reports','報表','chart','ios-tab-link',tab==='reports') + navLink('/settings','設定','gear','ios-tab-link',tab==='settings'),
  };
  return {
    rail: lockedNav("概覽", "home", "rbtn") + accounts("rbtn ios-rbtn-live") + daily("rbtn ios-rbtn-live", "list") + lockedNav("報表", "chart", "rbtn") + lockedNav("預算", "target", "rbtn") + lockedNav("對帳", "scale", "rbtn") + lockedNav("設定", "gear", "rbtn"),
    foot: add("rbtn add", enabled),
    bottom: accounts("ios-tab-link") + daily("ios-tab-link", "cal") + add("fab", enabled) + lockedNav("報表", "chart") + lockedNav("更多", "gear"),
  };
}

export const recentScope = `僅顯示最近最多 ${RECENT_LIMIT} 筆可讀的已入帳 TWD 現金支出，非完整帳本。`;
export const isCashExpense = (t: Transaction) => Number.isSafeInteger(t.id) && t.id > 0 && t.type === "expense" && t.direction === "out" && t.account.group === "cash" && t.amount.currency === "TWD" && !t.is_pending_sync;
export const isPortalTransaction = (t: Transaction) => Number.isSafeInteger(t.id) && t.id > 0 &&
  (t.type==='expense'&&t.direction==='out'&&(['cash','bank','stored_value'].includes(t.account.group)||t.account.group==='credit_card'&&t.amount.currency==='TWD') ||
   t.type==='income'&&t.direction==='in'&&['cash','bank','stored_value'].includes(t.account.group) ||
   t.type==='adjustment'&&!!t.card_refund_of&&t.account.group==='credit_card' ||
   t.type==='expense'&&!!t.linked_fee ||
   ['transfer','credit_card_payment'].includes(t.type)&&!!t.transfer&&['cash','bank','stored_value','credit_card'].includes(t.account.group)) && !t.is_pending_sync;
export function groupDates(rows: readonly Transaction[]) {
  const byDate = new Map<string, Transaction[]>();
  for (const row of rows) {
    const group = byDate.get(row.date);
    if (group) group.push(row);
    else byDate.set(row.date, [row]);
  }
  return [...byDate].sort(([a], [b]) => b.localeCompare(a));
}
export const accountRows = (rows: readonly Transaction[], key: string) => rows.filter((t) => t.account.account_key === key);
export const dateMonths = (rows: readonly Transaction[]) => [...new Set(groupDates(rows).map(([d]) => monthOf(d)))];

export function accountDirectory(accounts: readonly AccountOption[], selected: AccountOption | undefined) {
  const labels = { cash:'現金帳戶', bank:'銀行帳戶', stored_value:'儲值帳戶',credit_card:'信用卡（繳款）' };
  return `<section class="card ios-account-directory" aria-label="可記錄的帳戶">${Object.entries(labels).map(([group,label]) => {
    const members = accounts.filter(a => a.group === group);
    if (!members.length) return '';
    return `<details class="grp" open><summary><span class="sgn" aria-hidden="true"></span>${label} <span class="num">TWD</span></summary>
      <div class="ios-account-list">${members.map(a => `<button type="button" class="acc-row" data-a="ios-account" data-key="${esc(a.account_key)}" aria-pressed="${a.account_key === selected?.account_key}">
        <span class="cat-ic ios-account-icon">${ic("wallet")}</span><span class="tx-m"><span class="tx-t"><span>${esc(a.name)}</span></span><span class="tx-s">餘額未提供</span></span>${ic("chev-r", "s")}</button>`).join("")}</div>
    </details>`;
  }).join('')}</section>`;
}

export function calendar(rows: readonly Transaction[], selected: string | null, viewedMonth: string | null) {
  const groups = groupDates(rows), months = dateMonths(rows);
  const index = viewedMonth === null ? 0 : Math.max(0, months.indexOf(viewedMonth));
  const month = months[index];
  if (!month) return "";
  const active = new Set(groups.map(([d]) => d));
  const from = weekStart(monthStart(month));
  const end = addDays(weekStart(monthEnd(month)), 6);
  const weekday = ["一", "二", "三", "四", "五", "六", "日"].map((name, i) => `<span class="cal-w ${i === 5 ? "sat" : i === 6 ? "sun" : ""}">週${name}</span>`).join("");
  const now = today();
  const days = Array.from({ length: daysBetween(from, end) + 1 }, (_, i) => {
    const d = addDays(from, i), sameMonth = monthOf(d) === month, wdNum = dow(d);
    const cls = `cal-d ${wdNum === 6 ? "sat" : wdNum === 0 ? "sun" : ""} ${d === now ? "today" : ""} ${d === selected ? "sel" : ""}`;
    const n = `<span class="n">${Number(d.slice(8))}</span>`;
    if (!sameMonth || !active.has(d)) return `<span class="${cls} out" aria-hidden="true">${n}</span>`;
    return `<button type="button" class="${cls}" data-a="ios-day" data-key="${d}" aria-label="${d}（週${wd(d)}）的最近紀錄" aria-pressed="${d === selected}">${n}<i class="cal-dot" aria-hidden="true"></i></button>`;
  }).join("");
  const arrow = (i: number, label: string, icon: string) => `<button type="button" class="ibtn round" data-a="ios-month" data-key="${months[i] ?? ""}" aria-label="${label}" ${months[i] ? "" : "disabled"}>${ic(icon, "s")}</button>`;
  return `<aside class="card cal-card ios-calendar" aria-label="最近紀錄月曆">
    <div class="ios-cal-head">${arrow(index + 1, "較早的紀錄月份", "chev-l")}<h2 class="h2 num">${monthLabel(month)}</h2>${arrow(index - 1, "較新的紀錄月份", "chev-r")}</div>
    <div class="cal" role="group" aria-label="有最近紀錄的日期">${weekday}${days}</div>
    <div class="ios-cal-foot"><p class="xs mu">僅標示這批紀錄的日期。未標示不代表當日沒有支出。</p><button type="button" class="btn sm" data-a="ios-all-dates" aria-pressed="${!selected}">全部最近日期</button></div>
  </aside>`;
}

const nameOf = (t: Transaction) => t.transfer ? `${t.type==='credit_card_payment'?'繳卡費':'轉帳'} · ${t.transfer.leg==='out'?'轉至':'來自'}${t.transfer.counterpart.account_name}` : t.card_refund_of ? '信用卡退款 · '+(t.merchant?.trim()||'#'+t.card_refund_of) : transactionTitle(t, t.type === "income" ? "收入" : "現金支出");
const categoryOf = (t: Transaction) => [t.category?.main.name, t.category?.sub?.name].filter(Boolean).join(" › ");
const outflow = (t: Transaction) => (t.direction === 'in' ? '+' : MINUS) + esc(fmt(t.amount.amount, t.amount.currency));
export function cashRow(t: Transaction, showDate=false) {
  const main = t.category?.main;
  const key = main?.category_key ?? "", icon = main?.icon;
  return `<div class="tx"><button type="button" class="tx-b" data-a="ios-detail" data-id="${t.id}" data-confirmed-id="${t.id}">
    <span class="cat-ic" style="--cc:${catColor(key, icon)}">${ic(esc(catIconName(key, icon)))}</span>
    <span class="tx-m"><span class="tx-t"><span>${esc(nameOf(t))}</span></span><span class="tx-s"><span>${esc(categoryOf(t))}</span><span class="num">${showDate?esc(t.date)+' · ':''}${esc(splitDT(t.occurred_at).time)}</span><span class="src">${esc(SOURCE_TEXT[t.source] ?? "其他")}</span></span></span>
    <span class="tx-r"><span class="amt ${t.direction === 'in' ? 'in' : 'out'}">${outflow(t)}</span><span class="pill">${esc(t.account.name)}</span></span>${ic("chev-r", "s ios-row-arrow")}
  </button></div>`;
}
export function cashGroups(rows: readonly Transaction[], label = '近期紀錄', preserveOrder = false) {
  // Search results are already sorted and paginated by the server. Group only
  // consecutive dates so amount sorting can revisit a date without moving rows.
  const groups: [string, Transaction[]][] = [];
  if (preserveOrder) {
    for (const row of rows) {
      const last = groups[groups.length - 1];
      if (last?.[0] === row.date) last[1].push(row);
      else groups.push([row.date, [row]]);
    }
  }
  return (preserveOrder ? groups : groupDates(rows)).map(([day, tx]) => `<section class="ios-day-group"><h3 class="gh"><time datetime="${esc(day)}">${esc(day)} · 週${wd(day)}</time><span>${tx.length} 筆${esc(label)}</span></h3>${tx.map(row=>cashRow(row)).join("")}</section>`).join("");
}
export function cashDetail(t: Transaction, mutable = false) {
  const date = splitDT(t.occurred_at);
  const fields = [["日期與時間（台北）", `${date.date} ${date.time}`], ["帳戶", t.account.name], ["分類", categoryOf(t)], ["來源", SOURCE_TEXT[t.source] ?? "其他"]];
  if(t.tags.length)fields.push(['標籤',t.tags.map(x=>'#'+x.name).join(' ')]);
  if(t.transfer){const counter=t.transfer.counterpart;fields.push([t.transfer.leg==='out'?'轉入帳戶':'轉出帳戶',counter.account_name]);fields.push(['對手帳戶金額',fmt(counter.amount.amount,counter.amount.currency)]);if(t.transfer.fee)fields.push(['另計手續費',fmt(t.transfer.fee.amount,t.transfer.fee.currency)]);}
  if(t.card_refund_of)fields.push(['原刷卡紀錄','#'+t.card_refund_of]);
  if(t.project)fields.push(['專案',t.project.name]);
  if(t.linked_fee)fields.push(['操作方式','這是轉帳手續費，請從原轉帳整組修改或刪除']);
  if (t.note) fields.push(["備註", t.note]);
  const kind = t.transfer ? (t.type==='credit_card_payment'?'繳卡費':'轉帳') : t.type === 'income' ? '收入' : t.account.group === 'credit_card' ? (t.card_refund_of?'信用卡退款':'信用卡刷卡') : t.account.group === 'bank' ? '銀行支出' : t.account.group === 'stored_value' ? '儲值帳戶支出' : '現金支出';
  return `<div class="ios-detail-hero"><span class="eyebrow">已入帳 · ${kind}</span><h2>${esc(nameOf(t))}</h2><div class="amt ${t.direction === 'in' ? 'in' : 'out'}">${outflow(t)}</div></div>
    <dl class="ios-detail-facts">${fields.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>
    <p class="xs mu">${mutable ? "修改或刪除需連線，並核對紀錄版本。" : "此頁可查閱，未開放編輯或刪除。"}</p>`;
}
export const missingHistory = (account: boolean) => emptyState(account ? "這個帳戶未出現在最近紀錄中" : "沒有可顯示的最近紀錄", "這裡不是完整歷史，不能據此判斷是否曾有支出。");
export const loading = (label: string) => `<p class="ios-state" role="status">${esc(label)}</p><div class="ios-skeleton" aria-hidden="true"><i></i><i></i><i></i></div>`;
export const readFailure = (label: string, action = "ios-read") => `<div class="ios-state" role="alert">${ic("alert")}<div><b>${esc(label)}</b><p>請確認連線後重試。</p></div><button type="button" class="btn sm" data-a="${action}">重試讀取</button></div>`;
