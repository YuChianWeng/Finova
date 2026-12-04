# Finova 正式版使用與維護手冊

正式版為 **2026.12.03-T**，帳本使用 SQLite schema 2。Web、CLI、MCP、n8n 和 iPhone 捷徑共用同一帳本。iPhone 選單修正版已通過一筆真機支出驗收。 [T 版交付紀錄](PROGRESS.md#t-其他入口整合)

## 日常使用

1. 手機或電腦先連上同一個 Tailscale 網路，再開啟帳本擁有人提供的正式 `/finance/` 網址。使用原有 Finova 登入憑證。
2. 按「＋」記錄支出、收入或轉帳。選帳戶與分類，核對金額和幣別後儲存。「已入帳」是伺服器已確認的交易。「待同步」可以從原裝置查進度。
3. 在「每日明細」查看紀錄，或從「報表」選期間與幣別、查看分類明細。需核對餘額時，從「帳戶總覽」選帳戶，再進入帳戶與對帳工具。
4. 從「設定 → 預算、專案與目標」管理預算、專案、存錢目標和週期規則。查提醒時點「待處理」。

| 入口 | 使用方式 |
| --- | --- |
| iPhone 捷徑 | 加入已簽署的選單修正版，填入私下取得的網址和存取碼。選收支、帳戶及分類，輸入金額、名稱和備註，核對摘要後送出。 |
| CLI | 使用 `finance-add --dry-run --json` 預覽。若須重送已發出的命令，沿用原本的 `--idempotency-key`。 |
| MCP | 新增交易預設先預覽。確認入帳時使用 `dry_run=false` 與 `confirm_write=true`，並沿用預覽中的識別鍵。月報與 Web 共用各幣別收支口徑。 |

[捷徑簽署與安裝](../integrations/iphone/README.md) · [CLI、MCP 與 intake 契約](../integrations/consumer-entries/README.md)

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

- Web 由 `finova-instance.service` 提供在 Tailscale 私有 HTTPS。正式路徑為 `/finance/`，認證 API 在同一個 HTTPS 入口。已設定開機啟動，寫入 marker 位於 `/run`，開機時會先以唯讀模式提供服務。
- iPhone 用同一個 HTTPS 入口的 `/finova-intake`，由 `finova-iphone-proxy.service` 驗證請求。選單採唯讀查詢，正式記帳送到 n8n 與 `n8n-finance-intake`，再透過私有 socket 寫入共用核心。
- CLI 和 MCP 同樣透過這個 socket。MCP 安裝依 Finova 內的 `personal-mcp.patch` 和主機上的兩個 MCP 使用者服務管理。
- 帳本在 `/home/ubuntu/data/finance/finance.db`。正式發布封存為 `.finova-integration/consumer-t-release`，本機發布收據記錄套件雜湊及回退程式位置。正式網域綁定、憑證、帳本、收據和備份均使用部署主機的私有資料。

[入口部署細節](../integrations/consumer-entries/README.md#維護及還原) · [私有資料管理](PRIVACY.md)

### 檢查與發布

可先在部署主機確認各程序。這些指令只檢查服務狀態。

```sh
systemctl is-active finova-instance.service
systemctl --user is-active finova-iphone-proxy.service
systemctl --user list-units --type=service --all --no-pager '*mcp*'
docker ps --filter name=n8n-finance-intake
```

1. 從 `main` 準備變更。以合成帳本跑 `npm run test:core`、`npm run test:runtime`、`npm test`、`npm run typecheck`，再跑 `npm run build` 產生正式 PWA。共用核心測試使用 Python 3.14。GitHub Actions 另建置完整 API 參考版與單檔預覽。
2. 若要更新正式程式，以部署主機上**實際已啟用**的封存套件當 baseline，使用 `scripts/verify-portal/package_v2.py --schema-preserving` 封裝新候選。將該候選的合成回歸與雙瀏覽器證據封存到同一套件。
3. 以 `scripts/verify-portal/deploy_owner_update.py` 指定新候選、現行 baseline 和各自的 manifest pin，先執行唯讀預檢。在維護窗口使用 `--apply`，讓工具排空寫入、換版、驗證唯讀入口，再恢復換版前的寫入狀態。部署後核對 Web、捷徑選單、CLI 預覽和 MCP 讀取。
4. 回退時保留現行帳本與 schema，換回已核對的上一版程式及對應 adapter。遇到寫入閘門停止，先核對帳本、schema 和服務入口，再由操作員依發布流程恢復寫入。

[正式替換與回退](INTEGRATED-PORTAL.md#正式替換與回退) · [維護及還原](../integrations/consumer-entries/README.md#維護及還原)
