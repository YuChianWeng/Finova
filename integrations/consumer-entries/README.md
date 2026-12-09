# CLI、MCP 與 iPhone intake

CLI、MCP 和 n8n 透過私有 Unix socket 使用 Finova 程序的 schema 2 Store 及停寫閘門。原幣金額以十進位字串進入共用核心，寫入整數最小單位、來源及修改歷史。貸款款項指定貸款時，交易與貸款餘額同時提交。轉帳及卡費要求對手帳戶並使用雙腿寫入。

- `finance-add --dry-run --json` 用於預覽，正式重試可帶原本的 `--idempotency-key`。轉帳使用 `--to-account`，跨幣別再填 `--amount-in`。
- MCP 保留預覽及明確寫入確認。金額優先使用十進位字串。交易查詢提供精確金額字串，月報提供與 Finova 報表一致的各幣別收支。
- n8n 原 webhook 轉送經編碼的請求及單次驗證值，intake 驗證後才送交 Finova。存取碼放在 intake 私有檔案與使用者安裝設定，webhook 不接收存取碼本身。原始未驗證請求回傳拒絕。
- `personal-mcp.patch` 對應主機的 MCP 原始碼與驗證測試。CLI 執行檔名稱維持 `finance-add`。原經釘選的舊 Python 寫入實作保留作既有相容性核對。
- iPhone 版本提供一般收支。餘額快照及 Markdown 匯入仍依原專案資料政策，應使用 Finova 的對帳或個別匯入流程。

## 維護及還原

- 正式 Web 以 `finova-instance.service` 執行。開機依賴可用 `sudo systemctl add-wants multi-user.target finova-instance.service` 設定。本機寫入 marker 存在 `/run`，重開機後會先提供唯讀服務。操作員核對正式 schema、帳本與入口後，再依既有發布流程恢復 marker 並重啟寫入服務。 [正式替換與回退](../../docs/INTEGRATED-PORTAL.md#正式替換與回退)
- `finance-add` 指向本目錄的 CLI 安裝副本，`finova_consumer_client.py` 與它同目錄。正式 runtime 由同一個寫入閘門管理 Web 與客戶端 socket。保留服務使用者擁有的 `.finova-consumers` 目錄和 `0700` 權限，socket 由 runtime 在啟動時建立。
- n8n 的 `finance-intake` 使用 `finance_intake_server.py` 與 `finova_consumer_client.py`。容器使用與 owner 程序相同的本機 UID，唯讀掛載 adapter 及 socket 目錄。私用驗證資料保留在 adapter 的 `.intake-key`，僅該使用者可讀。一般收支請求經既有 n8n 工作流程轉送。
- 使用者服務 `finova-iphone-proxy.service` 執行 `tailnet_intake_proxy.py`，採用與 owner runtime 相同的 Python，讀取本機私有轉送目標及驗證檔。`shortcut_catalog.py` 透過 schema 2 的唯讀 Store 供應選單，Tailscale Serve 將專用 HTTPS 路徑送到這個 loopback 服務。
- `personal-mcp.patch` 基底為本機 MCP 來源的 `6164a4b`。部署時可用 `git apply --check` 先核對，再套用並重啟兩個 MCP 使用者服務。回退保留現行帳本，按來源版本換回對應的 adapter 及 runtime。

iPhone 安裝資料內的私用網址與存取碼以本機私有附件交付。 [捷徑說明](../iphone/README.md)

## 本機完整 CLI

`finova` 提供目前正式 Web 的帳務操作。它使用明確指定的本機 Unix socket，和 Web 共用帳本驗證、版本檢查、寫入閘門及稽核。交易歷史會把這個 CLI 的操作標成 `cli:owner`。既有 `finance-add` 仍是原本的入口。

### 用合成帳本試用

測試服務使用 Python 3.14 和 OpenSSH 的 `ssh-keygen`。在工作區根目錄執行以下命令，第一個終端會建立合成帳本、測試核准金鑰和私有 socket，並輸出它們的路徑。按 Ctrl-C 會結束服務並清除這個測試帳本。

```sh
python3.14 -B scripts/serve-cli-sandbox.py
```

在第二個終端，把服務輸出的 `socket` 路徑填入 `socket` 變數。兩個終端在同一台主機上執行。

```sh
socket=/tmp/finova-cli-sandbox-例子/cli.sock
cli=./integrations/consumer-entries/finova

"$cli" --socket "$socket" commands
"$cli" --socket "$socket" catalog
"$cli" --socket "$socket" accounts
"$cli" --socket "$socket" report --arg from=2026-11-01 --arg to=2026-11-30 --arg currency=TWD
"$cli" key
```

使用 `key` 輸出的 UUID 作為每個新操作的識別鍵。下例使用合成帳戶，日期可換成當日或較早日期。每次重試送原本的整份 JSON，包含識別鍵和日期。

```sh
"$cli" --socket "$socket" tx-create --apply --data - <<'JSON'
{
  "idempotency_key": "web:02facfe8-740b-4c8a-9d8d-fb7d857d9533",
  "type": "expense",
  "account_key": "DemoWallet",
  "category_key": "food",
  "currency": "TWD",
  "amount": "24.50",
  "occurred_at": "2026-11-02T12:00:00+08:00",
  "merchant": "測試午餐"
}
JSON
```

### 給 agent 的操作方式

- `commands` 列出讀取、預覽、可送出及需人工確認的命令。`--arg key=value` 傳字串，`--data FILE` 或 `--data -` 可傳完整 JSON。金額、餘額及匯率使用十進位字串。從查詢結果取得實際帳戶、分類、標籤和專案 ID。
- 寫入用 `--apply` 明確送出。需要版本的操作先讀明細拿 `version` 或 `revision`。需要預覽的操作將原輸入和預覽的 `proof` 帶回，通常欄名是 `expected_preview`。信用卡帳單匯入使用 `expected_revision`，跨幣別轉帳將原輸入放在 `transfer`，另帶 `expected_preview`。
- stdout 固定是 JSON。`ok: true` 的內容在 `data`，錯誤有 `error.code` 和 `error.message`。退出碼 0 是成功，2 是輸入、資源或操作條件錯誤，3 是版本／識別鍵／復原衝突或核准已過期，4 是缺少明確送出或授權，5 是服務結果未確認或輸出超限。碰到 `VERSION_CONFLICT` 應重讀比對。服務逾時時，帶識別鍵的操作沿用原請求重試。單筆編輯、刪除或復原先讀明細和垃圾桶確認結果。
- `export` 使用和 `search` 相同的篩選條件及結果的 `coverage.snapshot`，移除分頁游標。CSV 和 JPEG 收據可以用 `--output 路徑` 另存成新的私有檔案。信用卡帳單可用 `--file 帳單.csv` 傳 UTF-8 或 Big5。收據上傳用 `--file 收據.jpg`，沿用伺服器 60 KiB 的 JPEG 限制。
- `tx-copy` 讀取 `id` 後回傳待送出的草稿。`template-draft` 讀取範本 `id`，可同時提供 `amount` 和 `occurred_at`。兩者在 `data.command` 說明後續命令，`data.data` 是可核對與修改的草稿。
- 透過 `cleanup-request` 申請整戶刪除或合併，透過 `organization-request` 申請分類合併或永久清理，透過 `trash-schedule-request` 申請啟用或變更清理排程。CLI 回傳預覽和十分鐘內有效的 `ticket`。有阻擋原因時回傳 `status: blocked`。擁有人在可信終端執行 `finova --socket "$socket" approve "$ticket" --identity "$owner_key"`，閱讀服務回傳的預覽再輸入「確認」。簽署只授權這一份預覽，服務會再次核對帳本版本。測試時可用合成服務輸出的 `test_identity`。
- 核准私鑰由帳本擁有人保管，agent 取得 ticket 和操作結果即可。能直接操作正式帳本檔案或 runtime 的主機帳號也具備相應的系統權限。要把核准作為代理的權限界線，需在代理執行環境限制那些入口。

| 操作 | 要帶的主要欄位 |
| --- | --- |
| `tx-detail`、`tx-changes`、`tx-copy`、`tx-update`、`tx-delete`、`tx-restore` | 都帶 `id`。修改與刪除帶 `expected_version`，修改另帶 `patch`。 |
| `transfer-create`、`fx-preview` | `type`、`idempotency_key`、`from_account_key`、`to_account_key`、`amount_out`、`occurred_at`。跨幣別帶 `amount_in`。手續費透過 `fee.amount` 和 `fee.category_key` 帶入。 |
| `account-archive` | 先用 `accounts` 從 `accounts` 或 `foreign_accounts` 取得帳戶 `id` 和 `revision`。提交時帶 `id`、`expected_revision`、`idempotency_key` 和 JSON 布林值 `archived`。用 `true` 封存、`false` 恢復，兩者都需 `--apply`。 |
| `opening-preview`、`reconcile-preview`、`opening-batch-preview`、`account-impact` | 期初用 `id`、`opening_date`、`as_of`、`amount`。對帳改用 `resolution`、`note` 取代 `opening_date`。批次用 `as_of` 及 `rows`。 |
| `bulk-preview`、`bulk-confirm` | `action`、`value`、`ids`。確認增加 `expected_preview` 和 `idempotency_key`。 |
| `cleanup-request` | `kind`、來源帳戶 `id`、`target`。整戶刪除且沒有目標時用 `null`。需要補期初的合併帶 `missing_amount`。 |
| `organization-request` | `action` 可用 `category-merge`、`purge` 或 `purge-groups`。另帶 `source`、`target`，清理時兩個都用空字串。 |
| `trash-schedule-request` | `enabled: true` 和台北時間 `hour` 的整數小時。 |
| `card-preview`、`card-import` | `account`、`month`、`csv` 或 `--file`。欄名需對應時用 `mapping`。 |
| `receipt-info`、`receipt-photo`、`receipt-attach` | `id` 是交易 ID，查照片另帶 `photo`。上傳另帶 `label`、`expected_revision`、`idempotency_key` 和 `--file`。 |
| 預算、專案、目標、週期與提醒的寫入 | `planning`、`budget` 和 `reminders` 傳回設定與版本。寫入的各動作欄位以 [同一套規劃驗證](../../backend/finova_bridge/planning.py#L419) 為準。 |

### 正式啟用的交接

新版服務可由操作員放置 root 管理的 `/etc/finova-instance/credentials/cli-allowed-signers` 後啟用 `cli.sock`。檔案採 OpenSSH allowed signers 格式，principal 為 `finova-owner`，內容只有擁有人核准公鑰。現有消費入口仍使用原本的 `ledger.sock`。擁有人若使用已載入 SSH agent 的對應私鑰，可把 `--identity` 指到部署主機的 `/etc/finova-instance/credentials/cli-approval-owner.pub`，由 agent 代簽。正式部署和端到端驗收遵循既有換版流程。

通知草稿使用同一個 iPhone intake 與簽署方式，`event_type` 為 `finance_notification`，只接受 `app`、`title`、`body`。runtime 只對 `iphone` 通道開放 `notification` 操作，草稿存在 `meta` 的 `finova.notification-draft.v1:` 命名空間，不寫入交易或 raw events。 [通知草稿設定](../iphone/README.md#finova-通知草稿ios-27)
