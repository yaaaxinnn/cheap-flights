# 便宜機票追蹤

每天早晚各自動查價（排在台北7:23、8:47、19:23、20:47，GitHub偶爾會延後或跳過其中一次）台北（桃園、松山）飛日本、韓國、泰國、越南、菲律賓的來回含稅票價，便宜就推到Telegram，另外有一個網頁可以看每條航線的最低價和價格走勢。

- 查價範圍：未來6個月出發，3天2夜到7天6夜，含廉航
- 通知條件（符合一個就通知）：
  - 日本、韓國來回低於6,000元，泰國、越南、菲律賓來回低於5,000元
  - 比該航線近30天的平均最低價便宜兩成以上（價格紀錄要累積滿30天才會開始用這個條件）
- 同一航線同一組日期只通知一次，之後要再降價才會再通知
- 網頁：設定好GitHub Pages後在 `https://你的帳號.github.io/cheap-flights/`

## 先講清楚資料的限制

票價來自Travelpayouts（Aviasales）的Data API，是其他旅客最近7天內在Aviasales搜尋時留下的快取，不是即時票價。所以：

- 通知的價格可能已經漲了或賣完，訂票前請到航空公司官網再查一次
- 冷門航線或冷門日期可能沒人搜尋過，就不會有資料
- 這個工具適合用來「發現哪條航線最近便宜」，不適合當成精準報價

## 設定步驟

整個設定大約20分鐘。**所有token都只存在GitHub的Secrets，不要貼到聊天、Email或任何檔案裡。**

### 1. 申請Travelpayouts API token

1. 到 https://www.travelpayouts.com 註冊帳號（免費）。
2. 註冊時如果要填網站，可以填這個repo的Pages網址 `https://你的帳號.github.io/cheap-flights/`。
3. 登入後進入個人資料（Profile），找到「API token」區塊，複製那串token，下一步要用。
4. 如果找不到token，可能要先在Programs裡加入Aviasales計畫。

### 2. 建立Telegram bot並取得chat ID

1. 在Telegram搜尋 `@BotFather`（認明藍色勾勾），傳 `/newbot`。
2. 依照提示輸入bot的顯示名稱，再輸入帳號名稱（必須以 `bot` 結尾，例如 `yaxin_flight_bot`）。
3. BotFather會回一串像 `123456789:ABC-xxxx` 的文字，這就是 **bot token**。
4. 在Telegram找到你剛建的bot，按「開始」或隨便傳一句話給它。
5. 用電腦瀏覽器打開下面這個網址，把 `<bot token>` 換成你的token：
   `https://api.telegram.org/bot<bot token>/getUpdates`
6. 頁面裡找 `"chat":{"id":` 後面那串數字，這就是 **chat ID**。如果看到 `"result":[]`，回到第4步再傳一次訊息，然後重新整理頁面。

這個網址含有你的token，看完就關掉，不要分享。

### 3. 把三個值存進GitHub Secrets

1. 打開這個repo，點上方的 **Settings**。
2. 左邊選 **Secrets and variables** → **Actions**。
3. 按 **New repository secret**，分三次新增：

| Name | Secret |
|---|---|
| `TRAVELPAYOUTS_TOKEN` | 第1步的API token |
| `TELEGRAM_BOT_TOKEN` | 第2步的bot token |
| `TELEGRAM_CHAT_ID` | 第2步的chat ID |

Secrets存進去後任何人都看不到內容，包括你自己，repo設成公開也不會外流。

### 4. 開啟GitHub Pages

1. 同樣在 **Settings**，左邊選 **Pages**。
2. **Source** 選 **Deploy from a branch**，Branch選 `main`，資料夾選 `/docs`，按 **Save**。
3. 等一兩分鐘，頁面上方會出現網站網址。

### 5. 開啟Actions並試跑

1. 點上方的 **Actions**。如果看到要你啟用workflow的提示，按綠色按鈕啟用。
2. 左邊選 **查機票價格**，右邊按 **Run workflow**。
3. 執行方式先選 **只測試Telegram**，按 Run。跑完你的Telegram應該會收到一則測試訊息。
4. 再按一次 **Run workflow**，這次選 **正常查價**。大約3到5分鐘跑完，有便宜票就會推Telegram，網頁也會有資料。
5. 之後每天早晚會自動跑，不用再管它。GitHub的排程常會延後，甚至跳過某一次，所以早晚各排了兩次互相備援。

如果某次執行出現紅色叉叉，點進去看「查價並通知」那一步的訊息，常見原因：

- `Travelpayouts拒絕存取`：`TRAVELPAYOUTS_TOKEN` 貼錯或多了空白
- `Telegram傳送失敗：Unauthorized`：`TELEGRAM_BOT_TOKEN` 貼錯
- `Telegram傳送失敗：Bad Request: chat not found`：`TELEGRAM_CHAT_ID` 錯了，或你還沒傳訊息給bot

## 調整設定

所有設定都在 [`config.yaml`](config.yaml)，在GitHub網頁上點檔案、按鉛筆圖示就能直接改：

- 增減目的地：在 `destinations` 底下對應的國家加或刪一行，格式是 `機場代碼: 中文名稱`
- 改門檻：`price_caps`
- 改行程天數：`min_trip_days`、`max_trip_days`
- 怕通知太多：調低 `alert` 裡的 `max_per_route`（每條航線每次最多幾筆）和 `max_per_run`（每次最多幾筆）

目的地清單是依2026年12月桃園、松山的直飛航點整理的，航空公司會增減航線，看到新航點可以自己加進去。

## 檔案說明

```
config.yaml                設定檔
tracker/                   查價程式（Python）
  api.py                   呼叫Travelpayouts API
  alerts.py                判斷哪些票要通知
  telegram.py              組通知訊息、送Telegram
  storage.py               價格紀錄
  main.py                  主程式
tests/                     測試（用假資料，不會真的呼叫API）
docs/                      GitHub Pages網頁
  data/latest.json         每條航線目前最便宜的票
  data/history.json        每條航線每天的最低價
  data/notified.json       已經通知過的票
.github/workflows/         自動排程
```

在自己電腦執行：

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -t .          # 跑測試
TRAVELPAYOUTS_TOKEN=xxx python -m tracker.main --no-send   # 查價但不推通知
```
