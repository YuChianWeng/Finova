# R2 共用核心接續清單

2026-11-30，以現有 `finance-core` 原始碼與合成測試接續。19:35（台北）已完成正式 web core 切換、schema 2 升級及收入／銀行記帳發布；舊 CLI、iPhone intake、MCP 與排程未改動，保留經驗證的相容期。發布收據見 [OWNER-V2](OWNER-V2.md)。

> 後續已部署首頁、區間報表與 web 收支生命週期操作，見 [本批交付](PORTAL-BATCH.md)。owner 分類／標籤、帳戶／期初／對帳亦已交付，見 [帳戶與對帳](ACCOUNTS-BATCH.md)；其餘 consumer 統一及其他規劃寫入仍待完成。

## 已有實作與實際缺口

| 項目 | 現有來源 | 接續工作 |
|---|---|---|
| v1→v2 結構、minor 回填、守恆及備份／恢復 | `finance_core/migrate.py`、`schema_v2.py` | 合成演練結果綁來源；逐一驗 consumer；正式資料例外另列，不為了通過 invariant 靜默修正歷史 |
| create／transfer、版本化 update／delete／restore／bulk | `finance_core/write.py` | 保留同一 transaction 的 audit／history／tags；補舊 v1 網頁 key 的相容查核與金額／來源語義映射 |
| 六個交易寫入路由 | `ledger_api/write_router.py` | 接現有 owner HTTPS transport 的明確 adapter，限制方法／來源；不能把 sandbox token 或 CF Access 模式直接塞進正式 App |
| 讀取、報表、預算、專案、目標、週期 | `ledger_api/service.py`、`reports.py`、`planning.py` | 前端可復用讀取；確認完整歷史與 SQL 定義、snapshot 過期、沒有期初時的未知值 |
| 轉帳 fee | core 明確拒絕非 null fee | 原子加入第三筆 expense 與 fee 關聯、冪等與整組修改／刪除／還原，完成前介面不開 fee |
| 帳戶／分類／標籤／預算／專案／目標／週期設定寫入 | 前端有 wrapper，現有六個交易路由沒有這些設定端點 | 依 R3、R6、R8、R9 分別補 core 操作、路由、版本／稽核及契約測試 |
| 已刪帳戶及 trash purge | 讀取有空結構／交易 trash，帳戶垃圾桶及 purge job 未完整接通 | 帳戶刪除三種策略、還原衝突、到期清理與排程收據，不能只讓前端按鈕能點 |

## 優先修的切換相容問題

### v1 已入帳、但瀏覽器還沒收到回應

正式 v1 將瀏覽器 `web:<uuid>` 存成 `finova:web:<uuid>`，來源／client 為 `finova-pwa`；v2 web 路由預期 `web:<uuid>` 與 `web`／`wealth-dashboard`。直接切核心可能把已承諾但仍留在佇列的舊支出當成新交易，造成重複入帳。

R2 必須先完成相容 adapter：

1. 客戶端保留原 key／payload；新核心收到重試先查標準 key 與既有 `finova:` key。
2. 只有一個既有結果且其交易、稽核與正規化語義相符時回 duplicate，不能為了相容改寫歷史來源或 key。
3. 兩種 namespace 同時存在、內容不同或稽核不一致，回 409 並保留草稿，不任意挑一筆。
4. 尚未入帳的新支出才走新的共用核心，同一請求仍只產生一個交易及對應稽核。
5. 測試升級前儲存、升級前已提交但 ACK 遺失、升級後重試、停寫後重試、同 key 不同內容及服務回退；交易與 raw audit 計數都須守恆。

### v2 結構完成不代表資料已符合全部寫入 invariant

遷移要保留既有 REAL 欄位與歷史 bytes；`amount_minor` 的回填不能被誤認為可直接正規化原欄位。現有 API 合成 fixture 會另外準備「受支援的寫入範圍」，正式資料是否有超精度、缺少關聯、舊時間格式或其他例外仍需獨立盤點。例外不能靠修改 fixture、略過 integrity 或直接改正式資料解決。

## 第一批 R2 任務

- R2-01（合成驗證通過）：合成來源副本執行 core create／lifecycle／migration 測試，記錄 exact source SHA 與 JUnit 結果。
- R2-02（已部署）：`legacy_expense.py` 的跨版本 replay proof 與 `web_transaction.py` 已接入正式 owner HTTP；舊 key 與既有草稿保持不變。
- R2-03（盤點與部分合成驗證完成）：[consumer 矩陣](CONSUMER-MATRIX.md) 已列 CLI／intake／MCP／讀取者與舊 Obsidian registry 依賴；11 個實際讀取 SQL 遷移前後相同，舊 CLI 的 v2 缺口已由合成控制重現。其餘服務整體與所有入口 adapter 尚待完成。
- R2-04（web 切換演練完成）：合成帳本驗證停寫、遷移、同入口恢復與同 schema 程式回退；新增收入與銀行支出保留，不恢復舊 DB。其他入口的獨立 adapter 持續接續。
- R2-05（正式 web 遷移完成）：正式只讀預檢通過；原有全部交易與其餘原表欄位守恆、備份驗證、FK／完整性／I1–I6 通過後完成單一 commit；未恢復舊看板或排程。

## 驗證紀錄

本次使用 `/tmp/finova-v2-readiness-source` 的純來源副本和其 `private-data/` 合成 scratch 執行；沒有複製任何既有帳本或憑證。最初指定一般 `/tmp` 作為 basetemp，被測試的 scratch 位置守衛拒絕，該次中止，不算產品驗證結果。正式結果以符合來源副本目錄規則的重跑及 `.finova-integration/v2-readiness.xml` 為準。

重跑結果：**151 passed，零 failure／error／skip，197.55 秒**。範圍為 `test_write_core.py`、`test_write_lifecycle.py`、`test_migrate.py`。40 個來源／fixture 檔案均與 `/home/ubuntu/services/finance-core` 原來源逐位元一致；雜湊及測試摘要保存在 `.finova-integration/v2-readiness.json`。JUnit SHA-256：`3637b9bb3edb9b624098782c68bb56baa24da88b720723cb8b329f5f2cb89d35`。

R2-02 的 bridge 使用同一 v2 核心，在 `BEGIN IMMEDIATE` 後進行 replay proof，
commit 前再檢查 gate；原 v1 writer／owner／launcher 不改動。共用核心來源、
原測試與精確小幅擴充已放入 [backend](../backend/README.md)，可在 CI 重現。

v2 受限 opener／owner transport、合成切換演練與正式資料窗口已完成。
既有 core 的正式路徑拒絕保留；正式 web 新交易透過相同 core，其他入口
暫以已驗證的舊格式相容。I3 原契約允許 NULL minor 並使用 exact fallback，
因此不需為了相容期改寫舊數值或假造 history。CLI、MCP、n8n 及 iPhone 入口後續於 T 完成整合。 [T 版交付](PROGRESS.md)

## 接續實作的驗收結果

新增 bridge 後，**203 項合成測試通過**：原核心 151 項、bridge 51 項、
來源釘選 1 項。另有 **3 項 consumer 控制測試通過**，涵蓋 11 個實際
SQL 的遷移對照、舊 CLI 來源釘選，以及舊 CLI 在 v2 結構缺少 minor／
history 的重現。現有前端 31 項、v1 runtime 10 項也通過；本次沒有改
前端或正式 runtime；該次不代表後續 transport 已通過。

JUnit 分別為 `.finova-integration/r2-bridge-core.xml` 與
`.finova-integration/r2-consumers.xml`，來源雜湊及結果收據為
`.finova-integration/r2-bridge-verification.json`。CI 已加入
`npm run test:core`；本次結果為本機執行，尚未宣稱 GitHub CI 或獨立複審結果。

後續正式發布驗收：234 項新版核心＋1 項相容回退、32 項前端、10 項 v1
runtime 及雙瀏覽器各 14 階段通過，包含收入／銀行／子分類、舊版佇列、
離線冷開、同鍵重試、405／409、同 schema 回退，以及完整合成 operator
備份／遷移。正式入口已通過匿名及靜態 bytes 健康檢查並恢復開寫；另外的
正式只讀檢查確認 1 個現金、3 個銀行帳戶及收入／支出分類可用。
精確證據封存在 `.finova-integration/owner-v2-release/`。
