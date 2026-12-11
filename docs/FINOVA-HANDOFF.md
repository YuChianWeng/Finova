# Finova 正式版使用與維護手冊

2026.12.11-X.5 使用 SQLite schema 2。Web、CLI、MCP、n8n 和 iPhone 捷徑共用同一帳本。X.5 在左上角加入通知中心入口。交易名稱留白時，畫面顯示選定的子分類或主分類。 [T 版交付紀錄](PROGRESS.md#t-其他入口整合)

## 日常使用

1. 用核准的手機或電腦連上 Tailscale，開啟原本的正式 `/finance/` 網址即可進入帳本。首頁的「開啟看盤」可切到看盤。看盤總覽的「回記帳」會回到正式帳本。
2. 按「＋」記錄支出、收入或轉帳。選帳戶與分類，核對金額和幣別後儲存。支出和收入的名稱可留白，例如選「餐飲 › 晚餐」就會顯示「晚餐」。「已入帳」是伺服器已確認的交易。「待同步」可以從原裝置查進度。
3. 在「每日明細」查看紀錄，或從「報表」選期間與幣別、查看分類明細。需核對餘額時，從「帳戶總覽」選帳戶，再進入帳戶與對帳工具。「帳戶管理」可封存與恢復台幣或外幣帳戶。「帳戶總覽」與「帳戶管理」可一鍵切換封存帳戶，偏好記在當前裝置。
4. 點左上角鈴鐺開啟通知中心，查看待處理提醒與待確認的刷卡草稿。從「設定 → 預算、專案與目標」管理預算、專案、存錢目標和週期規則。

首頁顯示本月收支、最近五筆、月度預算與待處理提醒。帳戶總覽將銀行、現金、儲值、信用卡、外幣與證券列在同一份清單。報表可切換收入／支出與累計結餘，選擇日期後可查該期明細。

| 入口 | 使用方式 |
| --- | --- |
| iPhone 捷徑 | 加入已簽署的選單修正版，填入私下取得的網址和存取碼。選收支、帳戶及分類，輸入金額、名稱和備註，核對摘要後送出。 |
| CLI | 部署主機上用 `finova --socket /home/ubuntu/data/finance/.finova-consumers/cli.sock commands` 列出完整操作。既有 `finance-add --dry-run --json` 可繼續使用。 |
| MCP | 新增交易預設先預覽。確認入帳時使用 `dry_run=false` 與 `confirm_write=true`，並沿用預覽中的識別鍵。月報與 Web 共用各幣別收支口徑。 |

[捷徑簽署與安裝](../integrations/iphone/README.md) · [CLI、MCP 與 intake 契約](../integrations/consumer-entries/README.md)

## 證券戶市值

從「帳戶總覽」可查看看盤台幣庫存的總市值、未實現報酬率和今日漲跌幅。前景頁面每 15 秒更新，並標示行情截至時間。缺少盤中行情時，使用最近可得的未還原收盤價估算。部分商品缺價時，標示可估值範圍，報酬率資料不足時顯示「—」。證券明細在看盤查看。這項讀取不會產生帳務紀錄。

正式服務由 Finova 透過同服務帳號的 `/run/user/<uid>/stockwatch-agent/api.sock` 唯讀取得行情。正式帳本的核准使用者可讀取 `GET /api/ledger/portal/portfolio-value`。回應包含總額、幣別、行情時間、行情狀態與兩項報酬率。發生連線失敗時，證券列顯示暫時無法讀取，帳戶餘額可以照常查看。

## 提醒如何出現

目前唯一的 Finova 通知管道是站內的「待處理」。登入並連線後，開啟分頁或按「更新提醒」時，伺服器依台北時間和目前帳本計算。這是查看財務待辦的入口。

| 項目 | 出現條件 |
| --- | --- |
| 週期交易 | 規則到了設定的台北時間，該期顯示為待確認。去「週期提醒」按確認才會入帳，也可以略過本期。 |
| 月度和分類預算 | 用到預算的 80% 時提醒，達到或超過上限時標示。不同幣別分開計算。 |
| 對帳與期初 | 可用台幣帳戶超過設定天數未核對，或缺少期初設定。對帳預設 30 天，可在「提醒設定」調整。 |
| 信用卡 | 已結帳且仍有應繳金額，距繳款日達提醒條件。預設提前 3 天，可在「提醒設定」調整。 |
| 其他待辦 | 最近 30 天待確認分類的收支、落後的存錢目標、有到期日且距今 7 天內或已逾期的未結清款項。 |

## 交接給維護者

### 正式環境

- Web 由 `finova-instance.service` 提供在 Tailscale 私有 HTTPS。正式路徑為 `/finance/`，Serve 的根路由轉至 `/run/finova-trusted-serve/finova.sock`。服務已設定開機啟動，寫入 marker 位於 `/run`，開機時會先以唯讀模式提供服務。
- iPhone 用同一個 HTTPS 入口的 `/finova-intake`，由 `finova-iphone-proxy.service` 驗證請求。選單採唯讀查詢，正式記帳送到 n8n 與 `n8n-finance-intake`，再透過私有 socket 寫入共用核心。
- 既有 CLI 和 MCP 使用 `ledger.sock`，完整 CLI 使用同目錄的 `cli.sock`，皆共用服務的寫入閘門。MCP 安裝依 Finova 內的 `personal-mcp.patch` 和主機上的兩個 MCP 使用者服務管理。
- 帳本在 `/home/ubuntu/data/finance/finance.db`。T 版封存為 `.finova-integration/consumer-t-release`。U 版與後續的本機發布收據記錄套件雜湊及回退程式位置。正式網域綁定、憑證、帳本、收據和備份均使用部署主機的私有資料。

[入口部署細節](../integrations/consumer-entries/README.md#維護及還原) · [私有資料管理](PRIVACY.md)

### 指定裝置模式

Finova Web 目前允許四台核准裝置直接開啟帳本。每台裝置的 Tailscale 帳號與個別 IPv4、IPv6 位址會在每次 API 讀寫時核對。Finova 與看盤各自使用獨立的 HTTPS 來源。

前端建置使用 `VITE_FINOVA_TRUSTED_DEVICES=1`。看盤網址由 `VITE_STOCK_WATCHER_URL` 指定，指向測試站時以 `VITE_STOCK_WATCHER_STAGE=1` 標示。正式名單為 `/etc/finova-instance/credentials/trusted-devices.json`，由服務帳號唯讀，含 `ip` 和 `login`。systemd 建立 0700 的 socket 目錄，服務只接收 root 身分的 Tailscale Serve 連線。同源寫入檢查、寫入閘門與稽核仍適用。

2026-12-07 切換前使用合成帳本核對授權裝置、鎖定與記帳。切換後，正式頁面和靜態資產已核對，名單外裝置的帳本 API 回 403，原 `/finova-intake` 路由已確認，帳本 inode、schema 和原寫入狀態已核對。

同日帳本擁有人用原本的 iPhone 確認能免登入查看正式帳本，並成功從正式 Finova 切到看盤測試版、再回到正式 Finova。此次真機操作限查看和切換頁面。

回退時先停止服務，將 Serve 的 18450 根路由指回 `http://127.0.0.1:18452`，保留 `/finova-intake`。將 `/opt/finova-instance/runtime.before-trusted-device-20261207` 恢復為正式目錄，停用 `trusted-devices.json` 和 `finova-instance.service.d/trusted-device.conf`，重新載入 systemd 並啟動。核對原登入、寫入閘門及帳本 schema。部署收據保存在本機私有的 `stock-watch/backend/.local/finova-device-release-2026-12-07/`。

### 檢查與發布

X.3 版於 2026-12-10 切換，只更新報表查詢區的版面，核對項目與 X 版相同。

X.4 版於 2026-12-10 切換，加入 24 個子分類圖示；目錄依子分類名稱指定圖示，未對應的名稱從備用圖示中挑未使用者，核對項目與 X 版相同。

X.2 版於 2026-12-10 切換，只更新通知草稿的建議帳戶，核對項目與 X 版相同。

X.1 版於 2026-12-10 切換，只更新通知解析，核對項目與 X 版相同。

X 版於 2026-12-09 切換，同時更新 n8n intake 以接受 `finance_notification`。核對正式首頁、報表、指定裝置讀取、通知草稿讀取、CLI 及 iPhone 入口後，恢復原本的寫入狀態。帳本 inode、schema 及原有路由已核對，回退程式位置記錄在部署主機的私有發布收據。

W 版於 2026-12-08 切換。核對正式首頁、帳戶總覽、報表、指定裝置讀取、兩項證券報酬率和 CLI 後，恢復原本的寫入狀態。帳本 inode、schema 及原有路由已核對。回退程式位置記錄在部署主機的私有發布收據。

V 版於 2026-12-08 切換。核對正式 HTTPS 靜態資產、指定裝置讀取、看盤市值、外幣帳戶與 CLI。回退時排空寫入並替換程式，沿用目前的指定裝置路由與帳本。

可先在部署主機確認各程序。這些指令只檢查服務狀態。

```sh
systemctl is-active finova-instance.service
systemctl --user is-active finova-iphone-proxy.service
systemctl --user list-units --type=service --all --no-pager '*mcp*'
docker ps --filter name=n8n-finance-intake
```

1. 從 `main` 準備變更。以合成帳本跑 `npm run test:core`、`npm run test:runtime`、`npm test`、`npm run typecheck`，再跑 `npm run build` 產生正式 PWA。共用核心測試使用 Python 3.14。GitHub Actions 另建置完整 API 參考版與單檔預覽。
2. 若要更新正式程式，以部署主機上**實際已啟用**的封存套件當 baseline，使用 `scripts/verify-portal/package_v2.py --schema-preserving` 封裝新候選。將該候選的合成回歸與雙瀏覽器證據封存到同一套件。
3. `scripts/verify-portal/deploy_owner_update.py` 的入口檢查仍以舊登入和 loopback 路由為準。指定裝置模式的發布依本機部署收據中的流程排空寫入、換版並驗證唯讀入口，再恢復原寫入狀態。部署後核對 Web、捷徑選單、CLI 預覽和 MCP 讀取。
4. 回退時保留現行帳本與 schema，換回已核對的上一版程式及對應 adapter。遇到寫入閘門停止，先核對帳本、schema 和服務入口，再由操作員依發布流程恢復寫入。

[正式替換與回退](INTEGRATED-PORTAL.md#正式替換與回退) · [維護及還原](../integrations/consumer-entries/README.md#維護及還原)
