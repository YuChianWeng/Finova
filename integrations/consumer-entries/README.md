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
