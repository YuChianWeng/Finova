# R1 歷史現金支出 API

沿用原 HTTPS 同源、owner bearer、CSRF／登入及 v1／WAL。這次只增加讀取端點；寫入 core、gate、owner 與 launcher 保持原 bytes，HTTP 的認證與 POST 分派由邊界測試保護。

## 能力描述

`GET /api/ledger/capabilities` 需登入，回應仍用 `{version:1,data:...}`。`features` 只有現金支出新增、單筆唯讀及現金支出歷史為 true，其餘能力明確 false。`history` 描述端點、區間／分頁上限與資料範圍；`write_scope` 保留 expense／cash／TWD。

前端取得能力後才顯示「查詢較早紀錄」。舊 server 沒有這個端點時保留既有新增及最近紀錄；不因取得能力失敗改走 mock 或放寬寫入。

## 歷史查詢

`GET /api/ledger/history?from=YYYY-MM-DD&to=YYYY-MM-DD&limit=25&account=<canonical-key>&cursor=<opaque>`

| 參數 | 規則 |
|---|---|
| `from`、`to` | 必填有效 ISO 日期；台北日期、含頭尾；開始不晚於結束，結束不晚於今天，最多 366 天 |
| `limit` | 選填，預設 25，整數 1–100 |
| `account` | 選填，只接受當下 catalog 可用且無名稱／alias 歧義的 TWD living cash canonical key |
| `cursor` | 選填，伺服器產生的游標；後續頁必須沿用相同 from／to／account／limit |

未知、重複、空值、非法 UTF-8、過長或無效分頁一律 `400 VALIDATION_ERROR`。`types`、`sources`、`q` 等其他選擇器沒有開放。所有回應維持 `private, no-store`；未登入為 401，跨來源仍被原邊界拒絕。

每頁只查目前已支援的 confirmed TWD 現金 expense 與分類白名單，不包含信用卡、外幣、投資、收入、利息或未確認交易。明細採相同投影與檢查。區間以 timestamp 正規化後的台北日期判斷，不以其他時區的原始字串日界代替。

## 分頁與覆蓋語義

首次請求固定 `id_ceiling` 與 `as_of`，後續按 timestamp 瞬時及 id 倒序前進。中途新增、包含補記到舊日期的新交易，都不加入這次查詢；重新查詢才會看到。讀取游標以伺服器記憶體中的 HMAC key 綁定篩選與位置，重啟 server 後失效。v1 網頁目前是 append-only；未來加入 update／delete 時，R2/R4 必須補上版本化讀取或修訂失效機制，不能沿用 append-only 的一致性假設。

回應含 `rows`、`next_cursor` 與 `coverage`：

- `scope = supported-twd-cash-expenses`，以及 from、to、account_key、as_of、id_ceiling。
- `has_more` 表示本次固定資料集合仍有候選列。
- `excluded_invalid` 是截至目前頁累積遇到、無法安全投影的異常列數；`complete` 只有掃完且未遇到異常列時為 true，僅對此資料範圍成立。
- 單頁最多掃描 limit 列並多讀一列判斷後頁；異常列不顯示，但游標仍前進。因此可能有空頁及非空 next_cursor，客戶端不能用 rows.length 判斷已讀完。
- 不回傳 summary、帳戶餘額、淨資產或完整帳本總額，避免拿分頁或受限資料估算。

前端不持久化歷史資料；離線、到期、登出或重開即清除私人讀取畫面。原 `finova-ios-pwa` v1／queue 和既有最近 25 筆 API 不變。

## 驗證

`npm run test:runtime` 使用純合成 v1 DDL，覆蓋固定上界、補記插入、同時戳、游標綁定與竄改、台北跨日、未來時間、異常列、範圍與唯讀性。雙瀏覽器另外覆蓋 65 筆分頁、32 筆帳戶篩選、歷史單筆詳情及返回、錯誤日期和登出鎖定，並回歸現有離線記帳與升級流程。
