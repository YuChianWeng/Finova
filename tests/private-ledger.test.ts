import { describe, expect, it } from "vitest";
import type { AccountOption, Transaction } from "../src/types/ledger";
import { accountDirectory, accountRows, calendar, cashDetail, cashGroups, cashRow, dateMonths, groupDates, isCashExpense, isPortalTransaction, privateNav, recentScope } from "../src/ui/private-ledger";
import { reportRows } from "../src/ui/search-pages";

const account = (key: string, name: string): AccountOption => ({ account_key: key, name, currency: "TWD", group: "cash", icon: null, aliases: [], can_record: true, is_archived: false });
const row = (id: number, date: string, a: AccountOption): Transaction => ({ id, version: 1, date, occurred_at: `${date}T08:30:00+08:00`, direction: "out", type: "expense",
  account: a, amount: { amount: "58.25", currency: "TWD" }, category: { main: { category_key: "food", name: "餐飲", icon: "food" }, sub: null }, merchant: "A & B <測試>", note: "兩行\n備註", source: "web",
  tags: [], project: null, transfer: null, recurring_rule_id: null, balance_after: null, created_at: "2026-01-01T01:00:00+08:00", updated_at: "2026-01-01T01:00:00+08:00" });
const a = account("pocket", "同名帳戶"), b = account("wallet", "同名帳戶");
const rows = [row(3,"2026-11-15", b),row(2,"2026-04-29",a),row(1,"2026-11-15",a)];

describe("formal cash portal view adapter", () => {
  it('renders bank income as a positive receipt and rejects mismatched directions or unopened accounts', () => {
    const income: Transaction = {...rows[0],type:'income',direction:'in',account:{...rows[0].account,group:'bank'}};
    expect(isPortalTransaction(income)).toBe(true);
    expect(isPortalTransaction({...income,direction:'out'})).toBe(false);
    expect(isPortalTransaction({...income,account:{...income.account,group:'investment'}})).toBe(false);
    expect(isPortalTransaction({...income,is_pending_sync:true})).toBe(false);
    expect(cashGroups([income])).toContain('class="amt in">+');
    expect(cashDetail(income)).toContain('已入帳 · 收入');
    expect(accountDirectory([{...b,group:'bank'}],undefined)).toContain('銀行帳戶');
  });
  it("keeps a five-slot mobile tabbar and the original rail; unavailable destinations have no href", () => {
    const nav = privateNav("accounts",true);
    expect(nav.bottom.match(/class="ios-tab-link"/g)).toHaveLength(2);
    expect(nav.bottom).toContain('href="/finance/accounts" aria-label="帳戶總覽" aria-current="page"');
    expect(nav.bottom).toContain('class="fab" aria-label="新增記錄"');
    expect(nav.bottom.match(/aria-disabled="true"/g)).toHaveLength(2);
    expect(nav.rail.match(/href="\/finance/g)).toHaveLength(2);
    expect(privateNav("daily",false).foot).toContain("disabled");
  });
  it("groups provided dates without implying a complete calendar; dates without a row are not controls", () => {
    expect(dateMonths(rows)).toEqual(["2026-11","2026-04"]);
    expect(groupDates(rows).map(([d, l]) => [d, l.map(t => t.id)])).toEqual([["2026-11-15",[3,1]],["2026-04-29",[2]]]);
    const markup = calendar(rows,"2026-11-15",null);
    expect(markup.match(/data-a="ios-day"/g)).toHaveLength(1);
    expect(markup).toContain('data-key="2026-11-15"');
    expect(markup).toContain("未標示不代表當日沒有支出");
    expect(calendar([],null,null)).toBe("");
    expect(recentScope).toContain("非完整帳本");
  });
  it("filters by canonical key, never by displayed name, and doesn't manufacture balances", () => {
    expect(accountRows(rows,a.account_key).map(t => t.id)).toEqual([2,1]);
    const markup = accountDirectory([a,b],b);
    expect(markup).toContain('data-key="wallet" aria-pressed="true"');
    expect(markup.match(/餘額未提供/g)).toHaveLength(2);
    expect(isCashExpense({...rows[0], is_pending_sync:true})).toBe(false);
    expect(isCashExpense({...rows[0], type:"income"})).toBe(false);
    expect(isCashExpense(rows[0])).toBe(true);
  });
  it("escapes ledger content and shows only a read-only detail action and projected fields", () => {
    const list = cashGroups(rows);
    expect(list).toContain("A &amp; B &lt;測試&gt;");
    expect(list).toContain('data-a="ios-detail"');
    expect(list).not.toContain('data-a="edit"');
    const detail = cashDetail(rows[0]);
    expect(detail).toContain("A &amp; B &lt;測試&gt;");
    expect(detail).toContain("兩行\n備註");
    expect(detail).not.toContain("<button");
  });
  it("uses the selected category as the title when the transaction name is blank", () => {
    const dinner: Transaction = {
      ...rows[0],
      merchant: null,
      category: {
        main: rows[0].category!.main,
        sub: { category_key: "food.dinner", name: "晚餐", icon: "moon" },
      },
    };
    expect(cashRow(dinner)).toContain('<span class="tx-t"><span>晚餐</span>');
    expect(cashDetail({ ...dinner, merchant: " " })).toContain("<h2>晚餐</h2>");
    expect(reportRows([dinner])).toContain("<b>晚餐</b>");
    expect(reportRows([{ ...dinner, merchant: "家庭聚餐" }])).toContain("<b>家庭聚餐</b>");
    expect(reportRows([{ ...dinner, category: { ...dinner.category!, sub: null } }])).toContain("<b>餐飲</b>");
  });
});
