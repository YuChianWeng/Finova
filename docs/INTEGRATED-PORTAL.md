# Finova 介面內記帳

> 最新範圍與發布收據見 [搜尋與匯出交付](SEARCH-BATCH.md)，帳戶功能見 [帳戶與對帳交付](ACCOUNTS-BATCH.md)；本頁保留前版記錄。

> 本頁保存前批整合基準。2026-12-01 已接續發布分類／標籤、台幣轉帳／卡費／手續費、複製及連續新增，現行範圍與發布收據見 [日常記帳交付](DAILY-BATCH.md)。

前批於 2026-11-30 23:51（台北）完成同 schema 2 程式更新；詳見
[首頁、報表、設定與收支修正](PORTAL-BATCH.md)。先前收入／銀行版保留在
[OWNER-V2](OWNER-V2.md) 作為結構遷移及前版發布記錄。

## 2026-11-30 批次範圍

- 原登入、帳本、私網 `/finance/` 入口與裝置佇列；「＋」明確儲存收入或支出，
  收到伺服器確認才顯示已入帳。現金／銀行／已有儲值帳戶限可用 TWD 範圍。
- 首頁本月至今日收支；報表按完整日期區間讀取帳本，最多 366 天，含幣別分列、
  台幣分類／趨勢與名稱排行。未知分類保留顯示，資料缺漏及重複收入揭露不遮掩。
- 每日明細與帳戶的最近最多 25 筆仍是受限列表；歷史依日期／帳戶分頁。
  受支援明細可連線修改、確認刪除、30 天內復原，並查看修改紀錄。
- 設定提供主題、帳本狀態、更新與同步入口、唯讀分類清單及最近刪除。
- 新增繼續同鍵重試；修改／刪除以 version 防覆寫，復原沿用 id。
  私有內容與登入憑證不進持久快取，不清網站資料、不重新編號草稿。
- 餘額、轉帳、信用卡、分類／帳戶管理、預算與對帳依 ROADMAP 接續。

## 程式與建置

`src/ios-pwa.ts` 負責正式版登入、導航、讀取與同步，`src/ui/private-ledger.ts` 將現有 API 投影成帳戶、月曆、交易列及受支援明細。新增記錄共用 `src/ui/entry.ts`，不是另一個寫入系統。`src/api/owner.ts` 保留精確 HTTPS 同源及明確交易／portal 端點限制。

```sh
npm test
npm run test:runtime          # 合成歷史查詢與受保護後端邊界
npm run build                 # 正式整合版：dist-ios-pwa/
npm run build:full-api        # 完整 API 參考版：dist/
npm run build:preview         # 純 mock 的單檔預覽
```

正式版建置會產生僅快取固定靜態檔的 SW，保留原 `finova-ios-pwa` v1／`queue`。不清網站資料、不更改 origin、不搬移或重新編號使用者草稿。

## 本機驗證與封裝

以下命令為 R0／R1 歷史重播；現行 schema-preserving 更新使用 `package_v2.py --schema-preserving` 與 `deploy_owner_update.py`，見 PORTAL-BATCH；不能重跑一次性 v1→v2 transition。

`scripts/verify-portal/` 沿用原工作區的真 HTTP／SQLite 合成驗收。它只使用已核對的前版封存、臨時 CA 與無外部網路的本機 Docker 映像；不掛載正式帳本或登入憑證。執行需要本機 Docker 權限及既有封存檔案，沒有假造歷史 Kanban run 或獨立審查結論。

```sh
mkdir -p .finova-integration
python3 -B scripts/verify-portal/package_portal.py candidate \
  --baseline .finova-integration/history-release \
  --baseline-pin 082c816405a371ac770aca6d1c4186e8d750ab10547943703632126fe3421b5b
npm run verify:portal -- chromium --candidate .finova-integration/candidate \
  --screens .finova-integration/chromium
npm run verify:portal -- webkit --candidate .finova-integration/candidate \
  --browser-tools /tmp/finova-browser-tools --screens .finova-integration/webkit
```

新版 WebKit 測試使用獨立的 Playwright 1.65.1、WebKit r2388，安裝在 `/tmp/finova-browser-tools`，不是應用程式依賴。舊 Playwright 1.55.1 的持久 CacheStorage 存取與上游已修復缺陷相符，不能據其空快取跳過離線驗收；新版路徑要求 11 個靜態檔雜湊及離線冷開均通過。[上游修正與原因](https://github.com/microsoft/playwright/pull/41701)

WebKit 會將刻意觸發的跨埠 CORS 拒絕輸出成 pageerror，且可能拆開 URL scheme。驗收只在該負面測試窗口辨識精確 authority、port、path 和錯誤結尾；伺服器端仍獨立要求 403 preflight、零跨埠 POST、沒有 Cookie／Authorization。其他 pageerror 繼續判定失敗。

封裝從 repo 的 `runtime/` 取後端來源，並更新 HTML、JS／CSS、SW 及 `finova_v1/pins.py` 的靜態雜湊。R1 只允許 `http.py` 的唯讀擴充及新增 `history.py`，其餘後端／啟動檔與 baseline 逐位元相同；認證與 POST 前綴另有 AST 邊界測試。SQLite schema、交易語義、入口及認證範圍均沿用。後續版本必須使用當時正式版的完整封存與精確 pin 作 baseline。

## 正式替換與回退

沿用既有 `/finance/` 私網網址，不建立另一個記帳站。替換前保存當時 runtime、unit、入口與帳務指紋；移除精確寫入 marker、向原主 PID 送 SIGUSR1 並確認同 PID 已排空，再停止服務並整套換 runtime。先以 OFF 啟動及驗證匿名拒絕、實際靜態檔與入口，再依操作窗口處理恢復既有寫入。

回退使用替換前實際保存的 Safari 修正版 runtime，不使用更舊、會發生 Safari 403 的 rollback 目錄。回退只換程式，不還原帳本、不清使用者草稿。正式站不寫合成交易；實際 iPhone／PWA 及第一筆真實支出需由擁有者確認。

## 本次交付結果

2026-11-30 14:31（台北）已替換原入口，恢復替換前已開啟的一般 TWD 現金支出寫入。30 項單元測試、型別檢查、整合版／完整 API 參考版／單檔預覽建置通過；Chromium 與新版 WebKit 各完成 11 階段真瀏覽器合成驗收，包括離線冷開鎖定、同鍵重試、回應遺失、405 保留、409 隔離及同源升級保留草稿。

部署封存 manifest SHA-256：`eb5823be43087cd775784d15eef8bd6d8c29c5ab93b8728c23390581e9691178`。套件在 `.finova-integration/release/`；部署收據在 `.finova-integration/activation-20261130T063154Z/activation.json`。OFF 驗證 PID 為 885578，恢復寫入後 PID 為 885762；服務入口不變，替換期間帳務指紋一致，未建立正式測試交易。

回退程式已保存於 `/opt/finova-instance/runtime.rollback-portal-20261130T063154Z/`。本次未宣稱歷史 Kanban run 完成或新增獨立複審 PASS；iPhone 真機及擁有者第一筆真實入帳仍待確認。

## R1 歷史查詢部署結果

2026-11-30 14:53（台北）已在相同入口部署日期／帳戶歷史查詢，恢復原有現金支出寫入。31 項前端單元測試、10 項 runtime 測試、型別檢查及正式／完整 API 建置通過；Chromium、WebKit 各完成 12 階段合成驗收。歷史階段驗證 65 筆分頁、32 筆帳戶篩選、無重複、唯讀詳情返回、非法日期拒絕及鎖定清畫面；兩個引擎均驗證 11 個靜態快取與離線冷開。

正式套件為 `.finova-integration/history-release/`，manifest SHA-256：`082c816405a371ac770aca6d1c4186e8d750ab10547943703632126fe3421b5b`。部署收據為 `.finova-integration/activation-20261130T065344Z/activation.json`；OFF 驗證 PID 922466，恢復寫入後 PID 922550。同源及路由不變，替換期間帳務指紋一致，正式測試交易為零。

本次回退程式為 `/opt/finova-instance/runtime.rollback-portal-20261130T065344Z/`，保存的是 R0 正式版。真機確認仍待進行。其餘未開放功能依 [路線圖](ROADMAP.md) 推進；[R2 核心準備](V2-READINESS.md) 已完成 151 項合成測試，尚未遷移正式帳本。

## 收入／銀行記帳與 v2 發布結果

2026-11-30 19:35（台北）已在原入口啟用收入／銀行記帳。正式 manifest
`a7da50dc5cade12b98c5ec4544213b97af2dee1eba6a2ecb8ef3cfc6a8a452e5`，
封存 `.finova-integration/owner-v2-release/`，部署收據
`.finova-integration/activation-v2-20261130T113543Z/activation.json`。
OFF 驗證 PID 1126490，恢復寫入後 PID 1126558。

原有全部交易及其餘所有原表欄位的雜湊／行數、收支守恆、FK 與完整性檢查
一致；資料庫 inode、入口、unit 及登入不變。已驗證備份
`/home/ubuntu/data/finance/backups/transitions/finance-before-owner-v2-20261130T113544Z.db`，
SHA-256 `98a740fc6ad3326e97a90db72b2b2197234018045056a5b7a61c4b8039351c4d`。
正式測試交易為零。正式只讀檢查確認收入／銀行功能開啟，1 個現金、3 個銀行
帳戶及收入／支出分類均可產生選單，不輸出任何金額。

同 schema 相容程式保存在 `/opt/finova-instance/runtime.compat-v2-20261130T113543Z/`。
`runtime.before-v2-20261130T113543Z` 只保存原 v1 程式，不能直接回套 schema 2。
235 項核心／相容測試、32 項前端、10 項 v1 runtime、全部建置及雙瀏覽器
各 14 階段通過；實際 iPhone／PWA 與使用者第一筆新功能入帳待確認。
