# R2 入口與資料使用者相容矩陣

2026-11-30 19:35（台北），正式帳本已升到 v2，owner web 已使用共用 core。
下表保留 2026-11-30 當時的相容盤點。T 已完成 CLI、MCP 及 n8n／intake 的共用核心切換。iPhone 選單修正版已通過真機支出驗收。 [T 交付](PROGRESS.md) · [入口操作](../integrations/consumer-entries/README.md)

| 使用者／來源 | 現況依賴 | 本次證據 | 切換條件／接續 |
|---|---|---|---|
| 正式 Finova `runtime/finova_v2` | 精確 v2 schema、舊／新 namespace replay、owner session 與原佇列 | 新 Store／projection、同源 transport、真 v1→v2 舊草稿重送、收入／銀行記帳、雙瀏覽器及同 schema 回退已驗證並部署 | 收支、分類／標籤、轉帳／費用、帳戶／期初／對帳已發布並由使用者回報驗收通過；其他入口統一仍待完成 |
| `/home/ubuntu/bin/finance_add.py` 與 `finance-add` symlink | REAL、v1 欄位 INSERT、自行處理 key、八種 type | 八種類型在合成 v2 庫均通過 I1–I6；minor 為 NULL 走原 exact fallback，沒有新版 create history | 可在相容期保留原 writer；接續將費用／收入改走 core，其他投資／借貸類型保留語義，不靜默降級、不假造 history |
| personal MCP `tools/finance_add.py` | 呼叫相同 CLI；amount 轉 float、source／client 參數；雙確認才寫 | 來源盤點，尚未跑 MCP 整體服務 | 連同 CLI 升級；保留原確認語義，改十進位輸入邊界及來源對應；所有支援 type 列出新舊政策，不能把 web bridge 當 MCP adapter |
| personal MCP `tools/finance_query.py` | 明列 21 個原交易欄位、日期／類型／分類／帳戶篩選 | 擷取實際原查詢，在合成 v1／v2 對照相同結果 | 本次僅無篩選查詢的 SQL 結構相容；其餘參數、symbol 推導及工具 audit 仍待整體驗證 |
| personal MCP `tools/finance_monthly_summary.py` | REAL 加總；部分投資判定使用固定帳戶 key | 來源盤點 | SQL 與完整工具回歸；需統一 bucket、利息、本金、幣別及台北區間口徑，不能將結構相容當作 R7 完整報表完成 |
| wealth dashboard `lib/data/finance-queries.ts` | REAL、原 account／category／loan／snapshot 欄位；bucket 排除投資 | 擷取實際 10 個查詢，遷移前後結果逐值相同 | 這是 SQL 相容，未驗 HTTP／better-sqlite3／畫面；snapshot 顯示不可升格為新帳務餘額；後續移到一致查詢契約 |
| iPhone／n8n intake | 現場實際 workflow → writer 連結尚待核對；舊檔 `retired-obsidian/finance_webhook_intake.py` 仍含 Markdown registry 與 v1 INSERT | 只盤點舊來源；不據檔案存在推定使用中 | 先辨認真正啟用的 workflow、憑證邊界與路由；以合成事件驗 caller key、timestamp、source；registry 轉 canonical DB metadata；此項未完成不得自動重開入口 |
| `finance_import_md_transactions.py` | v1 INSERT、legacy_md_path 去重 | 來源盤點 | 只作明確匯入工作；需要 v2 批次 adapter、exact minor、稽核與對照預覽；本次不執行匯入 |
| `finance_balance_snapshots_sync.py` | Obsidian `Finance/Entries`，snapshot 寫入；缺值可沿用／填零 | 來源盤點 | 沿用／零值不能被當成實際期初；獨立核對 snapshot adapter 與錨點政策，不自動套用舊回填 |
| `finance_nudge_weekly.sh` → `tools/reporting/finance_nudge.py` | 正式庫唯讀、可回退 staging、REAL 摘要 | 來源盤點 | 合成 v2 唯讀檢查，保留來源時間與 fallback 揭露；不要因新 core 封裝就恢復提醒 |
| wealth dashboard 的 `loan_investment_snapshot.py`／workflow | confirmed investment_settlement、帳戶及來源分類 | 來源盤點 | 原欄位保留有助結構相容，但投資來源／key／時間口徑需獨立 golden fixtures；不併入本次現金支出橋接 |

## 證據與範圍

`backend/consumer-fixtures/read-queries.json` 保存擷取的 11 個 SQL、參數與
來源檔 SHA-256；`legacy_finance_add.py` 是原 CLI 的固定來源副本，僅用於
合成控制測試，不是新的執行入口。CI 可在沒有外部 repo 的情況重跑。
本次選用虛構帳戶及交易的原始 fixture，真正執行結構遷移；讀取對照
沒有以修正 REAL 金額來掩蓋差異。

CLI 控制證明「程式回成功」與「已統一共用核心」的差別。原 I3 明確允許
NULL minor，新增八種類型相容測試也確認全數仍通過 I1–I6，因此相容期
不需更動原欄位。正式結構已為 v2；這些控制測試只用合成庫，不在正式庫
建立試驗交易。新版 owner web 則已完整寫入 minor、audit 與 create history。

## 切換完成與接續工作

web 的固定路徑／inode／schema／WAL opener、owner transport、合成切換及
正式備份／遷移已完成；下列 opener／transport 項目保留設計要求。下一批
重點為各工具 adapter 與完整服務回歸，不再次執行 v1→v2 transition。

1. 完成精確正式路徑／inode／schema／WAL 守衛的 v2 opener 設計；既有
   `finance_core.db` 拒絕正式路徑的保護保留，不能直接移除其 guard。
2. 接同一個 owner transport 與寫入 gate；只在已驗能力範圍調度 bridge，
   回應仍符合現有佇列的成功／duplicate／405／409 行為。
3. CLI／MCP／intake 各入口完成自己的 adapter 與 golden fixture，追蹤尚未
   支援類型；新舊 actor 與 client 不互相偽裝。
4. 合成停寫排空、WAL checkpoint、來源指紋、遷移、唯讀驗證、逐入口恢復。
   v1 的 `NO_CKPT_ON_CLOSE` 會留下 sidecar；要在確認全部 writer 排空後
   checkpoint 並正常關閉，不能刪 WAL 讓遷移通過。
5. 正式預檢與窗口另留收據。已有 v2 新交易後不覆蓋回 v1 備份；保留新資料，
   使用相容程式或前向修復。所有未核對的 consumer 維持原狀。
