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

# Finova 通知草稿（iOS 27）

銀行 App 的刷卡通知會先存成 Finova 的「通知草稿」，不影響餘額與報表。在 Finova 確認後才成為正式紀錄。

## 建立捷徑

```sh
python3 integrations/iphone/build-shortcut.py --notification Finova-Notice-unsigned.shortcut
/usr/bin/shortcuts sign --mode anyone --input "Finova-Notice-unsigned.shortcut" --output "Finova-Notice.shortcut"
```

加入時填入與「Finova 記一筆」相同的 HTTPS 網址與存取碼。這個捷徑沒有對話框，只把收到的文字送到 Finova。

## 設定自動化

1. 捷徑 App →「自動化」→「+」→「收到通知時」，加入「國泰 CUBE」與「玉山 Wallet」，設定為「立即執行」，關閉「執行時通知」。
2. 動作加入「文字」，內容依序放入自動化的「通知」→「標題」、換行、「通知」→「內文」。
3. 再加入「執行捷徑」→「Finova 通知草稿」，輸入選上一步的「文字」。
   只選這兩個 App。同一筆消費也會出現在「CUBE Rewards」、玉山「e.Fingo」、Apple 錢包與國泰 LINE 官方帳號的通知裡，一起加入會變成重複草稿。Apple 錢包的外幣通知（例如 `US$21.00`）也不是實際入帳的台幣金額。
4. 「設定」→「通知」→ 兩個 App 的通知傳送方式設為「立即傳送」。「摘要排程」中的通知不會觸發自動化。

## 行為

- 沒有金額的通知（點數、活動、帳單提醒）不會存成草稿，也不會保留內容。
- 同一則通知在 2 分鐘內重複送達只存一次。兩筆內容完全相同的真實消費若在 2 分鐘內發生，第二筆請手動記帳。
- 草稿頁顯示建議帳戶與分類。確認記帳會開啟一般記帳表單，沿用草稿的時間與識別鍵，重送也只入帳一次。通知認得出銀行時，會預選該銀行唯一的信用卡帳戶（例如玉山通知對應名稱或別名含「玉山」的卡，國泰通知對應含「國泰」或「CUBE」的卡）。確認一次後，同一張卡下次會預選相同帳戶。
- 外幣、退款、多個金額或帳本已有相近紀錄時，草稿頁會提示核對。退款請用信用卡退款登記或略過。
- 草稿最多 200 筆。略過時通知原文會立即從帳本移除。確認記帳後，草稿頁不再顯示，原文會在下一則通知送達或下次略過時一併移除。
- iOS 的通知自動化可能漏跑且不顯示錯誤，月底仍以信用卡帳單對帳為準。
