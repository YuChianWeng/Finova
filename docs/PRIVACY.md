# 公開來源與本機設定

來源僅包含程式、資料結構及合成 fixture；不包含實際帳本、登入憑證、私人主機位址、帳戶個人化設定或真實收支。

`.gitignore` 排除資料庫／WAL、憑證檔、私有設定、發布證據、暫存測試資料與建置目錄。範例 `.env` 檔只可包含前端模式及同源路徑，不能放私人金鑰或 bearer。

## 固定正式來源的去識別化

公開程式中的主機名稱使用保留網域 `finova.example.invalid`，部署專屬的 client 與少數帳戶相容 key 使用占位文字。合成測試 actor 使用 `fixture@example.test`。

操作主機在 Git 排除的 `.finova-private/source-bindings.json` 保存部署綁定。目錄須為 0700、檔案 0600 且由操作使用者持有；不保存登入憑證。其結構如下，所有值均為虛構示例：

```json
{
  "finova.example.invalid:18450": "fixture.example.test:18450",
  "deployment-personal-mcp": "fixture-mcp",
  "ExampleInsuranceAccount": "FixtureInsurance",
  "ExampleLiabilityAccount": "FixtureLiability"
}
```

`scripts/verify-portal/local_config.py` 僅在組裝新私有候選時替換明列的固定字串；缺少設定或權限不符會拒絕組裝。部署工具也要求本機設定。公開占位網域不作為可直接啟動的正式預設。

替換完成後，組裝仍逐檔比對實際前版的受保護 runtime；認證、同源政策、gate、寫入者與 schema 守衛不放寬。正式封存套件與收據保持原樣；發布 Git 來源不會部署或重啟正式服務。

`backend/upstream.json` 保留原始來源雜湊並明列去識別化覆寫；patch 以同樣去識別化的 upstream 作基底。更新來源時先驗證原 upstream 雜湊，再以 `scripts/refresh-core-pins.py --upstream /path/to/finance-core` 重建 patch 與雜湊。

## 提交前核對

- 檢查暫存區檔案清單與差異，不使用包含私有資料的整目錄盲目提交。
- 掃描私網網域、真實身分、憑證樣式、資料庫及產物；只回報位置，不輸出疑似秘密內容。
- 僅使用合成帳本跑工程檢查；真實財務筆數、金額與個人收入規則不寫入公開進度。
- Git commit 作者使用 GitHub noreply 位址，避免公開私人電子郵件。
