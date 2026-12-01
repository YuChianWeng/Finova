# 收入與銀行記帳交付

> 最新帳戶／期初／對帳範圍與發布收據見 [帳戶與對帳交付](ACCOUNTS-BATCH.md)；本頁保留前版記錄。

> 本文件保存前版 19:35 結構遷移與發布記錄。後續為 [首頁、報表、設定與收支修正](PORTAL-BATCH.md)，現行功能見 [日常記帳交付](DAILY-BATCH.md)；下方「本次」均指當時收入／銀行版本。

本版沿用原私網 `/finance/` 入口、登入與裝置佇列，在原本的新增記錄介面
加入收入及正確的現金／銀行／儲值帳戶分組。不是另一個記帳站或另一份帳本。

## 本次可驗收功能

1. 「＋」的新增記錄有支出／收入分頁。選擇既有分類、台幣帳戶、日期、時間、
   名稱與備註後明確儲存；收到伺服器確認才顯示已入帳。
2. 已入帳收入顯示正號，支出顯示負號。帳戶頁按現金／銀行／儲值分組，
   每日明細及日期／帳戶歷史查詢均可查看本版支援的收入與支出。
3. 已有兩層分類時可選主／子分類。分類新增、標籤、專案及帳戶新增尚未開放。
4. 離線新增仍進原 IndexedDB 佇列；重新開啟先鎖定，登入並連線後用原 key／
   payload 同步。舊草稿不搬家、不重新編號；405 保留，409 隔離並繼續其他筆。

本次仍不提供餘額、完整報表、信用卡、轉帳、編輯或刪除；查詢明確揭露
支援的帳戶／類型與每次最多 366 天的日期區間，不以部分歷史計算總額。

## 帳本與核心

以原 v1 DDL 加上既有 `finance_core.migrate` 的同一套結構及 backfill 升到
schema 2。所有原資料欄位、行數與守恆摘要在同一 transaction 中逐一核對，
沒有為了通過驗證修改歷史 REAL 金額、來源、分類或未決映射。

新增的 owner web 收入／支出統一透過共用 core 寫入 minor、raw audit 及
create history。舊 `finova:web:` 與新版 `web:` 在同一寫入鎖內核對；舊結果
不改 key，內容或稽核不符時拒絕重複建立。

`finova_v2.Store` 沿用原 Store 的 canonical path、inode、單一 hardlink、
WAL、query-only、defensive、foreign-key 與 FULL synchronous 開啟方式，
額外核對固定 v2 schema 與 I1–I6。正式 launcher 的 DB／入口／帳號固定值
不變。`finance_core.db` 的正式路徑拒絕沒有移除，也沒有 monkeypatch。

## 其他入口的相容期間

舊 CLI／MCP／intake 尚未全部改成呼叫共用 core。這是明確的相容期間，
不是把「CLI 回成功」當成核心統一完成：原 CLI 的八種類型已在合成 v2 庫
檢查，保留原欄位及 audit 後仍通過 I1–I6。原 core 的 I3 明確允許 NULL
minor，讀取以相同 exact conversion 回退；舊 writer 也不會假造新版 history。
後續繼續把入口改到共同操作，並保留原支援的投資與借貸類型。

這項相容驗證允許先交付 web 收入／銀行記帳；不自動重開原本停用的看板、
cron 或 intake。11 個實際儀表板／MCP SQL 已驗證遷移前後結果一致，其他
工具整體與報表口徑仍按 [consumer 矩陣](CONSUMER-MATRIX.md) 接續。

## 發布及回退

`package_v2.py` 同時組裝主程式、與 schema 2 相容的舊 R1 介面及固定實例的
operator。`deploy_v2.py` 預設只讀預檢；明確 `--apply` 才會：

1. 核對既有正式 runtime、同源入口、所有封存雜湊與雙瀏覽器證據；先把新版
   及相容程式放到 root 管理目錄，驗靜態套件，不讀登入憑證。
2. 移除 web write marker、向同一 PID 排空，再停服務。取得 SQLite
   `BEGIN IMMEDIATE` 鎖後，以 SQLite backup API 備份到正式 backups／
   transitions，核對原表雜湊、結構、FK 與 quick_check，fsync 後才遷移。
3. 呼叫原核心的結構／backfill／守恆實作，核對 v2 schema 與 I1–I6，單一
   commit 完成。任何 commit 前的錯誤回滾；commit 後不自動還原舊帳本。
4. 換程式，先 OFF 啟動、驗匿名拒絕與實際 HTTPS 靜態 bytes，才恢復原開寫
   狀態。入口、unit、登入與資料庫 inode 不換，正式帳本不寫測試交易。

如已進入 schema 2 而程式需要回退，使用同 schema 的相容程式及 R1 介面，
保留所有新交易。相容畫面的查詢維持舊支出範圍，不能當作新收入消失；
收入草稿回 405、保留原 key 等前向恢復，不能變成永久拒絕或被丟棄。
`runtime.before-v2-*` 是原 v1 程式保全，不能直接套到 schema 2 上啟動。

## 驗證證據

新核心測試 234 項與相容回退測試 1 項通過；前端 32 項、v1 runtime 10 項
通過。Chromium／WebKit 的發布驗收包含原流程、收入／銀行／子分類、離線
冷開保留草稿、同鍵重送、405／409、相容回退與合成 operator 備份遷移。

隔離測試只掛載空的可丟棄 home、合成資料及臨時 CA，network none、非 root、
read-only rootfs、cap-drop；未掛載正式帳本。operator 演練使用合成固定路徑
與只接受精確查詢的 systemctl stub，另證明 core 正式路徑拒絕仍有效。

2026-11-30 19:35（台北）已在原入口部署並恢復記帳。manifest SHA-256：
`a7da50dc5cade12b98c5ec4544213b97af2dee1eba6a2ecb8ef3cfc6a8a452e5`，
封存 `.finova-integration/owner-v2-release/`，收據
`.finova-integration/activation-v2-20261130T113543Z/activation.json`。
235 項核心／相容、32 項前端、10 項 runtime 及雙瀏覽器各 14 階段通過。
全部建置通過；原有全部交易及其他原表欄位保持一致，備份已驗證。

實際使用：重新整理原 Finova 並登入，從「＋」檢查收入分頁、銀行帳戶選單，
儲存實際收支後在每日明細／帳戶／歷史查詢核對。真實 iPhone／PWA 與使用者
實際入帳須另外確認，不以桌面 WebKit 代替真機。此處暫停等待使用者驗收，
其餘工程接續不需要每個小步驟再次取得同意。
