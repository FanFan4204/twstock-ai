# twstock-ai

台股 AI 輔助投資分析教學套件。提供與《AI 選股》課程教材（F3933）相同的使用介面，
但以現代化實作重寫：**不需要每次執行時 clone 再修補**、`pip install` 裝完即用，
本機與 Google Colab 通用。

## 安裝

```bash
pip install git+https://github.com/FanFan4204/twstock-ai.git
```

## 使用方式

```python
from twstock_ai import StockAnalysis, StockInfo, PdfLoader, StockDB

# 資料庫（公司/日頻/季頻 三個資料表，schema 與教材相容，可直接讀取既有 stock.db）
stock_db = StockDB('stock.db 路徑')
df_company = stock_db.get("公司")
df_daily = stock_db.get("日頻", psdate=True)
df_quarterly = stock_db.get("季頻", psdate=True)

# AI 分析（OpenAI API 金鑰；模型可換）
six = StockAnalysis(openai_api_key)
reply = six.stock_gpt("2330")                       # 單檔趨勢報告
reports = six.stock_gpt_batch(['2330', '2317'])     # 多檔平行產生（快很多）

# 年報分析
seven = PdfLoader(openai_api_key, base_dir='./StockGPT')
seven.annual_report('2330', '113')                  # 下載年報 PDF → base_dir/PDF/
db = seven.pdf_loader('./StockGPT/PDF/113_2330.pdf', 600, 60)  # 建立向量庫 → base_dir/DB/
result = seven.analyze_chain(db, '營收成長如何？')   # 檢索 + 摘要
```

## 預建資料庫下載

不想花時間 renew 的話，可直接下載已更新好的 stock.db（2015-01-05 ~ 2026-11-26，
約 750MB）：

```
https://github.com/FanFan4204/twstock-ai/releases/download/db-2026-11/stock.db
```

SHA256：`7ae46ef5469dc60253447b8a7a8fd06ffc890cb57ffce0780eb3e8b9fe69ff01`

已知缺口：2026-10-23 證交所本身未公佈進階資料（BWIBBU 等三個端點皆無資料），
當天股價正常但本益比/法人/融資券欄位為 NULL，屬上游缺失無法回填。

## 資料庫更新（renew）

```python
stock_db = StockDB('stock.db 路徑')
stock_db.renew()   # 公司 + 日頻 + 季頻 全部更新
```

更新流程已併發化，全量追補一年份的資料約 15~20 分鐘（舊版教材需 2 小時以上）：

- `renew_daily(workers=3, req_interval=1.0, batch_write=30)`
  證交所進階資料跨日併發抓取、全域速率限制統一節流；
  每 30 個交易日寫入一次，中途斷線只損失最後一批，重跑會自動接續。
  **注意：req_interval 不要調快**——實測 1.7 req/s 持續近千次請求會被
  TWSE 暫時封 IP（預設 1.0 是實測後的安全值）
- `repair_daily_advanced(start_date, end_date=None)`
  若 renew 中途曾被限流，進階欄位會出現 NULL 率異常的「死區」；
  此方法掃描指定期間、只對異常的交易日重抓進階資料並 UPDATE 現有列，
  不需要重跑整個 renew，可重複執行（已修復的天自動跳過）
- 所有數值欄位入庫前會去掉 TWSE 的千分位逗號並轉 numeric
  （未清理時含逗號值會以 TEXT 儲存，數值比較靜默錯誤）
- `renew_quarterly_frequency_basic(workers=4)`
  季頻併發抓取，資料源為 yfinance `quarterly_income_stmt`（提供最近 6~7 季，
  可回填錯過的季度），且只插入比資料庫更新的季度。
  金額自動從「元」換算成資料庫沿用的「千元」。
  已知限制：yfinance 最舊的一季常缺營收欄位（EPS 仍在），個別股票可能有缺漏
  （教材原本的 Yahoo 網頁刮取在 2026 年改版後只剩最新一季，已棄用）

## 與教材原始碼的差異

功能介面一致（類別與方法同名），實作全部重寫，主要改善：

| 項目 | 教材原始碼 | twstock-ai |
|---|---|---|
| 安裝 | clone repo + runtime 修補十幾行 | `pip install` 一行 |
| 路徑 | 寫死 Colab 雲端路徑 | 建構子傳入，Colab/本機通用 |
| langchain | 1.x 不相容需修補 import | 原生支援 langchain 1.x |
| 股價下載 | 一次抓千檔易被限流 | 內建分批 + 重試 |
| TWSE 進階資料 | 非 JSON 回應直接崩潰 | 單一來源失敗可降級 |
| 新聞/基本面 | 失敗整份報告報銷 | 降級省略該段落 |
| API 呼叫 | 逐檔序列 | 內建平行批次（`stock_gpt_batch`） |
| deprecated API | `utcfromtimestamp` 等 | 已清除 |

### 相依性更新

- `datetime.utcfromtimestamp` → `datetime.fromtimestamp(ts, timezone.utc)`
- pandas 3.x：不使用 `inplace` 改寫、`pct_change` 不傳已淘汰的 `fill_method`
- `requests` 全部加上 timeout
- `more_itertools` 不再需要（embedding 層本來就會分批）

## 環境需求

- Python ≥ 3.11
- OpenAI API 金鑰（環境變數 `OPENAI_API_KEY` 或建構子傳入；自訂端點可用 `OPENAI_BASE_URL`）
- 資料更新與 AI 分析需要網路

## 注意事項

- `renew()` 全量更新資料庫非常耗時（千檔股票 × 證交所逐日資料），教學上建議直接使用
  已建好的 stock.db，不建議在課堂中執行
- Yahoo Finance 與證交所都有 rate limit，套件已內建分批與延遲，仍建議避免短時間大量重複執行

## License

MIT
