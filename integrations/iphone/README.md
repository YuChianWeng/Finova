# Finova 記一筆｜選單修正版

## 在 Mac 簽署

把簽署包解壓縮，在 Mac 的終端機進入該資料夾後執行：

```sh
/usr/bin/shortcuts sign --mode anyone --input "Finova-Menu-v2-unsigned.shortcut" --output "Finova-Menu-v2.shortcut"
```

也可以使用隨附的 `Sign-Finova.command`。Apple 會收到簽署來源以進行驗證，來源只有預留的網址和存取碼欄位。將輸出的 `Finova-Menu-v2.shortcut` 透過 AirDrop 傳給 iPhone，在「捷徑」開啟並加入。沿用原本私用安裝資料所列的 HTTPS 網址與存取碼。若未顯示輸入問題，打開捷徑編輯畫面，修改最上方兩個「文字」動作即可。加入後可改名。

## 記帳

- 從選單選「支出」或「收入」、帳戶及分類。帳戶和分類會從 Finova 讀取，幣別跟著帳戶帶入。
- 金額直接用數字鍵盤輸入。名稱與備註使用文字輸入。
- 核對摘要後確認送出。回覆 `created` 表示已入帳，`duplicate` 表示該識別鍵的紀錄已存在。
- 每次執行都會自動建立一筆新請求。同一個請求重複送達時，Finova 會依識別鍵只入帳一次。
- 安裝資料只用於自己的裝置。要分享捷徑時，請分享簽署包中的範本，讓其他使用者各自填入設定。

Apple 文件 [在 Mac 上從命令列執行捷徑](https://support.apple.com/en-gb/guide/shortcuts-mac/-apd455c82f02/mac)。
