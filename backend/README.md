# 共用核心的下一版套件來源

`vendor/finance_core` 與 `vendor/ledger_api` 是現有
`/home/ubuntu/services/finance-core` 的固定來源快照，並包含原先驗證的
151 項新增／生命週期／遷移測試及純合成 fixture。`upstream.json` 保存
40 個來源檔的原始 SHA-256，沒有帳本、憑證或環境設定。

這份來源已用於 2026-11-30 正式 owner v2 runtime 的可重現組裝；
`runtime/finova_v2` 透過同一 owner transport 調用共用 core。
原 `runtime/finova_v1` 保留作守衛／認證來源及相容投影；外部服務 checkout 未修改。
本 repo 不維護另一套金額、稽核、交易或遷移實作。

唯一的 core 差異列在 `patches/locked-replay.patch`：
`create_transaction` 增加可選的 `replay_guard` 與 `before_commit`，分別在
`BEGIN IMMEDIATE` 後及 commit 前執行。收支生命週期操作另增加可選的
`locked_guard`／`before_commit`，讓私網範圍與停寫檢查在鎖內成立；修改與
稽核仍由 core 處理。未傳參數的原 consumer 行為不變。
另外新增 metadata_write 與 accounts_write，雜湊列入 local_additions_sha256；去識別化例外（相容帳戶 key、client 與合成 actor）及原始／公開來源雜湊均明列；其餘來源保持原始 bytes。未來更新快照須重新核對來源、
套用這份擴充並跑完整測試，不直接依賴主機上會變動的 import path。

`finova_bridge/legacy_expense.py` 處理既有 v1 佇列格式的相容性，
`web_transaction.py` 將目前收入／支出政策接到相同 replay proof 與 core；
`lifecycle.py` 委派同一 core 的 update／delete／restore，見 [本批交付](../docs/PORTAL-BATCH.md)：

- 使用原 v1 parser、現金帳戶／一般支出政策及原稽核比對。
- 同一 write lock 內檢查 `web:` 與 `finova:web:`，核對交易、raw audit、
  minor、版本、關聯及垃圾桶；舊資料 bytes 不改寫。
- 只接受唯一且可證明的既有結果為 duplicate；矛盾、孤立 audit、已刪除
  或已修改的結果均拒絕。新版結果另核對 create history。
- 新交易全部委派共用 core，寫入失敗／提交前停寫會回滾。
- 沒有預設的驗證或開寫 callback。呼叫者須提供已受限的 v2 connection、
  原 owner authorization context、write gate、伺服器 request id 及時間。
  此處本身沒有 HTTP 入口或檔案開啟；正式 Store 由固定 launcher 選擇，
  沿用原 path／inode／WAL opener 並核對 v2 schema 與 I1–I6。原 core 的
  filesystem production guard 沒有取消。

測試需 Python 3.14（與正式 v1 writer 一致）及
`python -m pip install -r backend/requirements-test.txt`，再執行：

```sh
npm run test:core
# 若 python3 不是 3.14，可指定測試解譯器：
FINOVA_CORE_PYTHON=/path/to/python3.14 npm run test:core
```

scratch 固定在忽略追蹤的 `backend/vendor/private-data/`，原測試的正式庫
拒絕與路徑守衛保留。佇列測試實際使用現行 `Store.create` 寫合成 v1 庫，
停寫並 checkpoint 後執行真正的 migrate，再驗證升級重送不增加交易。

## 帳戶、期初與對帳

`finance_core.accounts_write` 使用相同 BEGIN IMMEDIATE、I1–I6、稽核與 gate。帳戶 revision 比對整列，改名不換 key；封存僅停止新增選用，讀取與歷史保留。新增限生活台幣四類，不改既有幣別、帳戶分組或歷史歸屬。

期初是台北所選日期 00:00 首筆變動之前的餘額，必須明確輸入。未知仍回 null。計算涵蓋帳戶所有已確認資金事件，以共同 exact_minor 與時間正規化函式計算，不使用最近 25 筆或快照推算。不同幣別／待確認資料會阻止計算。

預覽指紋綁定整列帳戶、所有該帳戶交易（包含未來列）與對帳歷史；確認時在鎖內重算。任何中間變動會拒絕舊預覽。相同 key 的原請求可在回覆遺失後重試；不同內容同 key 拒絕。對帳可核對一致、保留差異或明確新增 adjustment；調整、create history、raw audit 和 reconciliation 同一交易提交。既有快照不覆寫；對帳本身保存精確 as-of 的實際觀測。

帳戶刪除／合併、跨幣別、信用卡刷卡與帳單計算另待後續交付；不能使用本批路由繞過。

公開來源的去識別化、私有候選綁定與 patch 重建見 [資料邊界](../docs/PRIVACY.md)。發布來源不修改已部署程式或正式帳本。
