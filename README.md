<p align="center"><img src="docs/logo.png" width="120" alt="Finova logo"></p>

<h1 align="center">Finova 記帳</h1>

日常記帳、iPhone 捷徑、站內通知和後續維護交接都在同一份手冊。 [正式版使用與維護手冊](docs/FINOVA-HANDOFF.md)

> **目前正式範圍（2026-12-04，T 已部署並完成入口驗收）**：版本 T 在原入口提供原幣收支、轉帳／繳卡費／手續費、分類／標籤、修正／復原、複製／連續新增、帳戶管理、期初、餘額與對帳，以及搜尋／篩選／CSV／報表明細。已開名稱建議與常用記帳範本；H 再開多帳戶批次期初、自選最多 366 天餘額走勢及帳戶刪除／合併唯讀評估，詳見 [帳戶工具交付](docs/ACCOUNT-TOOLS-BATCH.md)。I 已開支援範圍內的空帳戶刪除、一般收支合併及 30 天復原，詳見 [帳戶整理交付](docs/ACCOUNT-CLEANUP-BATCH.md)。J 已開同日期期初、完整轉帳／繳卡費與手續費的進階合併及復原，詳見 [進階帳戶合併](docs/ACCOUNT-MERGE-BATCH.md)。K 已開帳戶與交易整組刪除／復原、到期清單，以及歷史收支批次更換分類與加入／移除標籤。L 新增一般收支批次搬移、刪除與復原，詳見 [批次收支交付](docs/BULK-FINANCIAL-BATCH.md)。M 新增不同日期期初的帳戶合併，詳見 [M 批交付](docs/ALIGNED-OPENING-BATCH.md)。N 新增單邊期初合併及分類層級與排序，見 [M/N 合併驗收](docs/OPENING-CATEGORY-BATCH.md)。O 新增帳戶範本與支援週期規則的搬移、一般到期收支永久清理、分類合併與批次分類／標籤復原，見 [O 交付與驗收](docs/ORGANIZATION-BATCH.md)。P 新增台幣刷卡與退款、信用卡帳單 CSV 對帳及跨幣別轉帳，見 [P 交付與驗收](docs/CARD-EXCHANGE-BATCH.md)。Q 新增月度與分類預算、專案、存錢目標與週期確認，Q.1 修正次月新增同幣別預算的版本衝突，見 [Q 交付與驗收](docs/PLANNING-BATCH.md)。R 新增外幣記帳、範本和週期、分類捷徑、信用卡 CSV 欄位對應、外幣批次整理與帶子分類和預算的分類合併，見 [R 交付與驗收](docs/FOREIGN-BOOKKEEPING-BATCH.md)。S 新增複雜帳戶合併、批次專案歸屬、整組到期清理、收據與記帳欄位、應收應付、原幣報表、更多帳單文字格式及規劃提醒，見 [S 交付與驗收](docs/OWNER-COMPLETION-BATCH.md)。下面完整 API／mock 圖片不能當作正式開放清單。
>
> **驗收進度**：前批日常記帳、帳戶／期初／對帳及 F 顯示修正已驗收；G 名稱建議與常用記帳範本六項檢查全部通過；H 使用者實測可驗項目通過；期初確認與走勢負餘額未實測，離線依指示暫跳過。I 帳戶整理已由使用者回報全部通過。J 進階合併已由使用者回報驗收通過。K 使用者回報測試通過。刪除預覽、批次分類／標籤、報表唯讀與登出已實測。整戶刪除確認、整組復原及到期阻擋未實測。L 的批次搬移、刪除與復原已通過工程回歸，使用者已回報驗收通過。M 與 N 已通過工程回歸，使用者已回報合併驗收通過。O、P、R 與 S 已由使用者回報驗收通過。E 當時部分驗證／未實測的項目保留原紀錄。
>
> `npm run build` 現在預設建置整合私網版到 `dist-ios-pwa/`；完整 API 參考版改用 `npm run build:full-api`。正式整合、驗證與同入口替換方式見 [整合記帳說明](docs/INTEGRATED-PORTAL.md)。
>
> K 操作與驗收見 [帳戶與交易整理交付](docs/ACCOUNT-DELETE-BULK-BATCH.md)。最新整理見 [目前進度](docs/PROGRESS.md)，公開資料邊界見 [隱私與本機設定](docs/PRIVACY.md)。
>
> 後續全部功能的相依、交付順序及驗收條件見 [功能推進計畫](docs/ROADMAP.md)；R1 的日期／帳戶歷史查詢契約見 [歷史 API](docs/HISTORY-API.md)。
>
> 正式 web 新交易已使用共用核心及跨版本防重複橋接；來源見 [backend](backend/README.md)。T 已將 CLI、MCP 和 n8n／intake 接到相同核心。iPhone 選單修正版已完成真機支出驗收。 [入口整合](integrations/consumer-entries/README.md) · [捷徑安裝](integrations/iphone/README.md)

<p align="center">給學生與小資族的個人記帳 App：帳戶總覽、每日明細、報表、預算、存錢目標與對帳，深色／淺色主題，手機與桌面都能用。</p>

<p align="center">
  <img src="docs/screenshots/phone-accounts-dark.webp" width="220" alt="帳戶總覽（深色）">
  <img src="docs/screenshots/phone-daily-dark.webp" width="220" alt="每日明細（深色）">
  <img src="docs/screenshots/phone-entry-light.webp" width="220" alt="記一筆（淺色）">
</p>

<p align="center"><img src="docs/screenshots/desktop-overview-dark.webp" width="860" alt="平板／桌面版概覽"></p>

---

## 使用者介紹

### 誰適合用

- 有好幾個帳戶要管：現金、銀行、LINE Bank、悠遊卡、信用卡，甚至 USDT 或美股帳戶。
- 想知道錢花去哪裡、這個月還能花多少。
- 用 iPhone 捷徑、聊天機器人或從 MOZE 匯入記帳，需要一個地方把所有紀錄看清楚、改正確。

### 畫面導覽

手機底部有五個按鈕（平板和桌面版在左側圖示列）：

| 按鈕 | 頁面 | 做什麼 |
|---|---|---|
| 錢包 | **帳戶總覽**（首頁） | 淨資產總額、總資產／總負債、每週或每月收支圖、各帳戶餘額 |
| 月曆 | **每日明細** | 點月曆上的日期看當天紀錄；下方是本月收支、預算、待處理事項 |
| ＋ | **記一筆** | 支出、收入或轉帳 |
| 長條圖 | **報表** | 日、週、月、年報表與分類趨勢 |
| 齒輪 | **更多** | 全部交易、預算、對帳、設定 |

### 帳戶總覽

<img src="docs/screenshots/phone-accounts-light.webp" width="220" align="right" alt="帳戶總覽（淺色）">

- 最上面的大數字是 **新台幣淨資產**（現金＋投資 − 信用卡 − 負債）。USDT、美元等其他幣別另外列出，**不會換算或加總**。
- 👁 按鈕可以一鍵模糊所有金額，在公共場合打開 App 也不怕被看到。
- 「各分組占比」「各幣種」可以看資產分布。
- 帳戶依類型分組，可收合。信用卡顯示「欠款」與繳款倒數，太久沒對帳的帳戶會標橘色提醒。
- 點任何帳戶進入詳情：餘額走勢、對帳點、最近明細；信用卡還有本期帳單與「繳卡費」按鈕。

<br clear="right">

### 記一筆

1. 按下方 **＋**（桌面版右上「記一筆」），手機會打開全螢幕的「新增記錄」。
2. 上方分頁選 **建議／支出／收入／轉帳**：
   - **建議**：最近常用的分類，支出和收入都有。
   - **支出**：先點主分類（飲食、交通…），再點子分類；第一格「返回」回到主分類。只記主分類也可以。
   - **收入**：直接選分類；最後一格「＋新增」可以新增收入分類。
   - **轉帳**：選轉出、轉入帳戶；轉入信用卡會自動記成「繳卡費」。
3. 選好分類後直接輸入金額。可以打算式，例如 `120+35`，或按金額旁的 **＋**，儲存時會自動算出結果。
4. 需要的話填「名稱」（打幾個字會跳出以前記過的，選了自動帶入分類和帳戶），再點下方按鈕改帳戶、專案、日期、時間、週期、標籤。
5. 按右上 **✓** 儲存；要連續記好幾筆就按最下面的 **儲存並再記一筆**。

- 存完畫面下方會出現「復原」，記錯可以馬上撤回。
- **週期**選「每月」等，儲存後會同時建立週期規則，下一期到了會出現在「待處理」提醒你確認入帳。
- 一般收支儲存後可在明細加入商家、發票、回饋與收據照片。從「設定」管理應收應付及常用範本。餘額調整從「對帳」建立。
- 交易列 **往左滑** 可以編輯或刪除；刪除的紀錄 30 天內可在「設定 › 最近刪除」復原。

### 平板與桌面（iPad 橫向、電腦）

畫面寬度 960px 以上會改用平板版面，手機版不變。

- **左側圖示列**：概覽、帳戶、每日明細、報表、預算／專案、對帳、設定、搜尋、股票，最下面的 **＋** 記一筆。滑鼠移上去或用鍵盤選到時會顯示名稱；設定圖示上的小點代表離線（橘色）或有待同步的紀錄（藍色）。
- **概覽**：最近 30 天的餘額（收入 − 支出）、支出、收入，和前 30 天比較（箭頭、百分比、差額）。下面的圖是每日收支長條加累積餘額折線，可以切換按日／週／月；點某一天，右側月曆會跳到那天並列出當天明細。再下面是「通知中心」和「即將到來」的週期交易，往下捲還有本月預算、分類占比、專案、存錢目標與帳戶摘要。
- **帳戶**：左邊是帳戶清單，點一個帳戶，中間顯示帳務統計、餘額走勢與帳戶資訊，右邊列出這個月的記錄和每筆記完後的餘額；網址會跟著變，重新整理或分享連結都會停在同一個帳戶。視窗比較窄（960–1179px）時，中間和右邊改成「帳戶資訊／一般記錄」兩個分頁。

<p><img src="docs/screenshots/desktop-accounts-dark.webp" width="860" alt="平板版帳戶頁"></p>

### 每日明細與全部交易

<img src="docs/screenshots/phone-transactions-dark.webp" width="220" align="right" alt="全部交易">

- 月曆上有小圓點的日期代表有紀錄，點日期看當天明細；拉下方的橫條可以收合成一週。
- 「待處理」會提醒：多久沒對帳、未分類的交易、即將到期的週期扣款與信用卡帳單、預算快用完。
- 任何頁面右上（桌面版左上）的 🔔 鈴鐺會在原地打開同一份待處理清單，不會換頁；點某一項的按鈕才會前往對應頁面。
- **全部交易** 可以搜尋商家與備註，用篩選選日期、類型、帳戶、分類、來源、標籤、金額範圍。
- 按 **批次** 一次修改多筆的分類、帳戶、標籤、專案，或一次刪除。
- 桌面版可以把篩選結果 **匯出 CSV**。

<br clear="right">

### 報表

<p><img src="docs/screenshots/desktop-reports-light.webp" width="860" alt="月報表"></p>

- **月報**：收入、支出、淨額、儲蓄率與上月比較；每日支出圖（可拖動看當天數字）、分類占比（點扇區看子分類）、商家前 10 名、預算達成、固定 vs 變動支出。
- 「排除專案支出」可以把旅行等專案花費拿掉，看日常開銷。
- **年報**：每月收支、各分類每月組成、月平均與最高／最低月份。
- **趨勢**：選一個分類或商家，看每日／每週／每月的花費變化。

### 預算、專案、存錢目標

<p><img src="docs/screenshots/desktop-budgets-dark.webp" width="860" alt="每月預算"></p>

- **每月預算**：設定月總預算和各分類上限。用到 80% 變橘色、超過變紅色條紋；也會依目前速度推估月底花費。第一次使用可以「用過去 3 個月平均快速建立」。
- **專案**：旅行或活動可以獨立設預算（可同時有台幣和日圓預算），看已花、剩餘、每日可用。
- **存錢目標**：設定目標金額與期限，記錄存入／取出，App 會算出每月還要存多少、預計哪個月達成。

<p><img src="docs/screenshots/desktop-goals-light.webp" width="860" alt="存錢目標"></p>

### 對帳

<p><img src="docs/screenshots/desktop-reconcile-dark.webp" width="860" alt="對帳"></p>

1. 選帳戶，輸入銀行 App 上看到的實際餘額（信用卡請填目前欠款）。
2. App 比對計算出的餘額，告訴你差多少。
3. 有差額時可以：檢查上次對帳後的交易找漏記、記一筆「餘額調整」（不計入收支），或先保留差額之後再處理。

#### 信用卡逐筆對帳（電子帳單）

<p><img src="docs/screenshots/desktop-statement-dark.webp" width="860" alt="信用卡逐筆對帳"></p>

信用卡可以依電子帳單一筆一筆核對。從信用卡的帳戶詳情、對帳頁的「信用卡對帳單」，或對帳時選了信用卡，都能進入每期帳單清單（結帳日、繳款日、應繳金額、待核對／已核對）。

- 點進一期：上面是帳單合計、帳本已配對的合計和**差額**；下面每一列左邊是帳單上的那一筆，右邊是配對到的帳本記錄。
- 每一筆都有狀態（文字加圖示）：**已配對**（完全吻合，或日期有出入要確認）、**帳本沒有**、**金額不同**、**疑似重複**、**已忽略**。需要處理的排在前面，處理完的收進「已處理」。
- 可以做的事：**確認配對**（完全吻合的可以一次全部確認）、**新增到帳本**（打開記一筆表單，帶入日期、金額、名稱和建議分類，帳戶是這張卡，存好後自動配對）、**手動配對**（從候選的帳本記錄選一筆）、**用帳單金額更新帳本**、**忽略**（例如分期的後幾期），以及查看**原始帳單文字**。這些動作都不會自動刪除或覆寫帳本。
- 「帳單沒有的帳本記錄」另外列出（可能下一期才入帳、記錯帳戶或重複記帳），不計入差額。
- 每一筆都處理完、差額為 0，才能按「完成對帳」；不能按時會寫出原因。完成後，配對到的帳本記錄在明細上會顯示「已對帳」，之後編輯或刪除會先提醒。
- 離線時這個畫面只能查看。

帳單的解析（從信箱取得電子帳單）由後端負責，前端只讀取和核對；API 是契約 v1.1 的提案，見 [`docs/CONTRACT-CHANGES.md`](docs/CONTRACT-CHANGES.md) §6。

### 離線與同步

- 沒有網路時仍然可以記帳，紀錄會標「待同步」，連上網路後自動送出。
- 離線時可以看最近一次載入的資料；編輯、刪除和對帳要等連線後再做。
- 登入過期時，填到一半的表單會自動暫存，重新登入後還原。

### 加到 iPhone 主畫面

用 Safari 開啟 `/finance`，按「分享 › 加入主畫面」，就會出現 Finova 圖示，開啟後直接進入帳戶總覽，像一般 App 一樣全螢幕使用。

- 主畫面 App 沒有瀏覽器的重新整理按鈕：在帳戶總覽、每日明細、全部交易頁 **往下拉** 就能更新。
- 主畫面 App 和 Safari 不共用登入狀態，第一次從圖示開啟時要再登入一次。

---

# 開發者說明

依 **FRONTEND-CONTRACT v1.0（凍結版）** 開發。頁面在 `/finance`，只呼叫 `/api/ledger/*`；後端完成前用 `mocks/` 的 mock API 開發。

## 開始

```bash
npm install
npm run dev          # http://localhost:5173/finance/ ，使用 mock API
npm test             # mock 資料與契約行為的測試
npm run typecheck
```

接真實後端：

```bash
VITE_API_TARGET=https://你的網站 npm run dev:api   # 不載入 mock，/api 轉送到後端
npm run build:full-api                           # 完整 API 參考版輸出到 dist/（不含 mock）
```

部署到財富儀表板的 `/finance`（路由衝突、SPA fallback、service worker scope、快取標頭、Cloudflare Access、上線與回滾）請看 **[docs/DEPLOY.md](docs/DEPLOY.md)**。後端 `/api/ledger/*` 上線前不要切換正式的 `/finance`。

和 FRONTEND-CONTRACT v1.0 刻意不同的地方（App 首頁改成帳戶總覽、`start_url`）記在 [docs/CONTRACT-CHANGES.md](docs/CONTRACT-CHANGES.md)，待併入契約 v1.1。

## 目錄

| 路徑 | 內容 |
|---|---|
| `src/types/ledger.ts` | 契約 §1–§4 的型別，**原樣複製**，前後端共用的正式來源 |
| `src/api/client.ts` | 回應信封、錯誤碼、503 自動重試 2 次、登入過期偵測（401／被導向／收到 HTML） |
| `src/api/ledger.ts` | 每個端點的型別化函式（契約 §3、§4） |
| `src/api/offline.ts` | 離線新增佇列（IndexedDB）與同步 |
| `src/lib/money.ts` | 金額字串的十進位運算（BigInt）與顯示格式；不同幣別絕不相加 |
| `src/lib/dates.ts` | Asia/Taipei 時區、週一開始、ISO 週 |
| `src/views/*` | 各頁面 |
| `src/ui/entry.ts` | ＋ 記一筆／編輯表單 |
| `public/sw.js` | Service worker：離線時讀快取（catalog、overview、最近一頁明細） |
| `public/logo-*.png`、`apple-touch-icon.png`、`icon-maskable-*.png` | App 圖示（一般／iOS／Android 自適應） |
| `src/ui/ptr.ts` | 主畫面 App 的下拉更新 |
| `src/ui/remind.ts` | 待處理提醒清單（總覽卡片、鈴鐺面板、平板通知中心共用） |
| `src/lib/layout.ts` | 960px 斷點；跨過斷點時重畫目前頁面 |
| `src/lib/statement.ts` | 信用卡逐筆對帳的純邏輯：需要處理、差額、能否完成對帳、排序與狀態文字 |
| `src/views/statements.ts` | 信用卡對帳單清單與逐筆對帳畫面 |
| `mocks/statements.ts` | 合成的電子帳單（虛構商家、整數金額），涵蓋逐筆對帳的各種狀況 |
| `src/lib/series.ts` | 平板概覽與帳戶頁的序列計算（每日收支、累積餘額、上期比較、週期期數；十進位運算） |
| `deploy/` | 掛到 Next.js（`next-finance.mjs`）或 nginx（`nginx-finance.conf`）的設定範例 |
| `docs/` | 部署說明、契約修訂提案、README 用的 logo 與截圖 |
| `mocks/fixtures/*.json` | DESIGN-BRIEF §8 的假資料，加上契約 §7 要求的情境 |
| `mocks/db.ts`、`mocks/handlers.ts` | 記憶體資料庫、各端點實作 |
| `mocks/browser.ts` | 在瀏覽器攔截 `fetch('/api/ledger/*')`、模擬錯誤 |

## 契約對照

| 契約 | 前端做法 |
|---|---|
| §1.2 金額是字串 | 顯示一律由 `lib/money` 格式化；加總、相減、平均都用 BigInt 十進位（`add`、`sub`、`sumByCurrency`、`div`）；多幣別分開列出；`num()` 轉成浮點數只用在圖表比例 |
| §1.5 冪等 | 開表單時產生 `web:<uuid>`，重送與離線佇列沿用同一把；`duplicate` 視同成功；`IDEMPOTENCY_CONFLICT` 會先問你，再決定是否當成新的一筆 |
| §1.6 樂觀鎖 | PATCH／DELETE 帶 `expected_version`；`VERSION_CONFLICT` 時顯示 `error.current` 的最新內容並提供「重新載入」 |
| §2.1 catalog | 啟動時載入、快取 5 分鐘；遇到 `UNKNOWN_*` 錯誤時強制重新載入。分類、帳戶、標籤、常用項目都來自 catalog，前端沒有寫死 |
| §2.3 符號約定 | 信用卡、負債的負數餘額顯示成「欠款 NT$ 3,870」 |
| §5 錯誤碼 | `details` 顯示在對應欄位旁；503 自動重試 2 次（同一把 key），仍失敗時顯示重試按鈕 |
| §6 登入過期 | 表單存到 sessionStorage，顯示「重新登入」，導向 `/cdn-cgi/access/login?redirect_url=…`；回來後自動還原 |
| §6 離線 | 新增進佇列並標「待同步」；`online`、回到前景或按「同步」時依序送出；4xx 留在佇列等你修正；編輯、刪除、對帳在離線時停用 |
| §8 路由 | `/finance`、`/transactions`（篩選放在 query，名稱和 API 參數相同）、`/transactions/:id`、`/new?type=`、`/accounts[/:key]`、`/reports/daily…trend`、`/budgets`、`/projects[/:id]`、`/goals[/:id]`、`/reconcile?account=`、`/reconcile/statements[?account=｜/:id]`（v1.1 提案）、`/settings/*` |

## Mock 錯誤模擬

在「設定 › 開發用 Mock」切換，或在網址加 `?mock=<情境>`：

| 情境 | 效果 |
|---|---|
| `validation` | 下一次寫入回 `VALIDATION_ERROR`，附欄位錯誤 |
| `version` | 下一次修改或刪除回 `VERSION_CONFLICT`（模擬別處先改過） |
| `idempotency` | 下一次新增回 `IDEMPOTENCY_CONFLICT` |
| `auth` | 下一個請求被導向登入頁（HTML）→ `AUTH_EXPIRED` |
| `busy` | 寫入先回 503 兩次後成功（看自動重試） |
| `down` | 寫入一律回 503（看重試按鈕） |
| `offline` | 模擬離線 |
| `slow` | 每個請求延遲 1.2 秒 |

Mock 的「今天」固定是 2026-11-03，和 DESIGN-BRIEF 的假資料一致。1–10 月的歷史交易由 `mocks/db.ts` 依 `history.json` 決定性產生，所以每次重新整理數字都相同；重新整理也會把 mock 資料還原。

## 單檔預覽版

```bash
npm run build:preview   # dist-preview/finova-preview.html：含 mock、記憶體路由，可直接開啟或分享
```
