"""AI 輔助股票分析：趨勢報告、自動選股程式碼生成。

功能與課本的 Ch06 模組等效，實作重寫：
- 股名對照表改為延遲載入，初始化不再需要網路
- 新聞與基本面資料抓取失敗時降級處理，不再讓整份報告報銷
- 移除已淘汰的 datetime/pandas API
- 新增 stock_gpt_batch：平行產生多檔股票的趨勢報告
"""
import datetime as dt
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd
import requests
import yfinance as yf
from bs4 import BeautifulSoup
from openai import OpenAI, OpenAIError

from .info import StockInfo

DEFAULT_MODEL = "gpt-6-luna"


class StockAnalysis:
    """AI 股票分析。api_key 為 OpenAI API 金鑰，model 可指定模型。"""

    def __init__(self, openai_api_key, model=DEFAULT_MODEL, name_cache=None):
        self.client = OpenAI(api_key=openai_api_key)
        self.model = model
        self.stock_info = StockInfo()
        self.name_cache = name_cache  # 股號對照表 CSV 快取路徑（可選）
        self._name_df = None

    @property
    def name_df(self):
        """股號對照表，第一次使用時才讀取（有快取走快取）。"""
        if self._name_df is None:
            self._name_df = self.stock_info.stock_name(cache_path=self.name_cache)
        return self._name_df

    @name_df.setter
    def name_df(self, value):
        self._name_df = value

    # 從 yfinance 取得近期股價資料
    def stock_price(self, stock_id="大盤", days=15):
        if stock_id == "大盤":
            stock_id = "^TWII"
        else:
            stock_id += ".TW"

        end = dt.date.today()
        start = end - dt.timedelta(days=days)
        df = yf.download(stock_id, start=start, auto_adjust=False,
                         multi_level_index=False, progress=False)
        if len(df) == 0:
            raise RuntimeError(f'{stock_id} 股價抓不到（可能被 Yahoo 限流）')

        df.columns = ['調整後收盤價', '收盤價', '最高價', '最低價', '開盤價', '成交量'][:len(df.columns)]

        return {
            '日期': df.index.strftime('%Y-%m-%d').tolist(),
            '收盤價': df['收盤價'].tolist(),
            '每日報酬': df['收盤價'].pct_change().tolist(),
        }

    # 基本面資料（每季營收與 EPS）
    def stock_fundamental(self, stock_id="大盤"):
        if stock_id == "大盤":
            return None

        stock = yf.Ticker(stock_id + ".TW")
        qf = stock.quarterly_financials
        if qf is None or len(qf) == 0 or 'Total Revenue' not in qf.index:
            return None  # 被限流或無資料時降級，報告中省略基本面段落

        growth = qf.loc["Total Revenue"].pct_change(-1).dropna().tolist()
        data = {
            '季日期': [d.strftime('%Y-%m-%d') for d in qf.columns][:len(growth)],
            '營收成長率': np.round(growth, 2).tolist(),
        }
        if 'Basic EPS' in qf.index:
            data['EPS'] = np.round(qf.loc["Basic EPS"].dropna().tolist(), 2)
            data['EPS 季增率'] = np.round(
                qf.loc["Basic EPS"].pct_change(-1).dropna().tolist(), 2)
        return data

    # 新聞資料（鉅亨網）
    def stock_news(self, stock_name="大盤", limit=6):
        if stock_name == "大盤":
            stock_name = "台股 -盤中速報"

        try:
            resp = requests.get(
                f'https://ess.api.cnyes.com/ess/api/v1/news/keyword'
                f'?q={stock_name}&limit={limit}&page=1', timeout=30)
            items = resp.json()['data']['items']
        except Exception:  # noqa: BLE001 — 新聞是輔助資訊，失敗可省略
            return []

        data = []
        for item in items:
            try:
                news_id = item["newsId"]
                title = item["title"]
                publish_at = item["publishAt"]
                date = dt.datetime.fromtimestamp(
                    publish_at, dt.timezone.utc).strftime('%Y-%m-%d')

                url = requests.get(f'https://news.cnyes.com/news/id/{news_id}',
                                   timeout=30).content
                soup = BeautifulSoup(url, 'html.parser')
                p = ''.join(paragraph.get_text()
                            for paragraph in soup.find_all('p')[4:])
                data.append([stock_name, date, title, p])
            except Exception:  # noqa: BLE001 — 單則新聞失敗略過
                continue
        return data

    # 呼叫 LLM 取得回覆
    def get_reply(self, messages):
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
            )
            reply = response.choices[0].message.content
        except OpenAIError as err:
            err_type = getattr(err, 'type', type(err).__name__)
            reply = f"發生 {err_type} 錯誤\n{err}"
        return reply

    # 依使用者需求產生選股用的 pandas 程式碼
    def ai_helper(self, user_msg):
        code_example = """
    def calculate(table_company, table_daily, table_quarterly):
        table_quarterly['營業收入'] = pd.to_numeric(table_quarterly['營業收入'], errors='coerce')
        latest_two_dates = table_quarterly['日期'].drop_duplicates().sort_values(ascending=False).head(2)
        recent_two_quarters_data = table_quarterly[table_quarterly['日期'].isin(latest_two_dates)].copy()
        recent_two_quarters_data['營業收入成長率'] = recent_two_quarters_data.groupby('股號')['營業收入'].pct_change()
        df_company_with_growth_rate = pd.merge(table_company, recent_two_quarters_data[['股號', '營業收入成長率']], on='股號', how='left')
        df_company_with_growth_rate['市值'] = pd.to_numeric(df_company_with_growth_rate['市值'], errors='coerce')
        top_10_percent_market_cap = df_company_with_growth_rate.nlargest(int(len(df_company_with_growth_rate) * 0.1), '市值')
        top_10_growth_stocks = top_10_percent_market_cap.sort_values(by='營業收入成長率', ascending=False).head(10)

        return top_10_growth_stocks
      """

        user_requirement = [{
            "role": "user",
            "content":
            f"The user requirement: {user_msg}\n\
            The table_company table contains basic company information with columns: ['股號', '股名', '產業別', '股本', '市值']\n\
            The table_daily table is a daily stock price table with columns: ['股號', '日期', '開盤價', '最高價', '最低價', '收盤價', '還原價', '成交量', '殖利率', '日本益比', '股價淨值比', '三大法人買賣超股數', '融資買入', '融卷賣出']\n\
            The table_quarterly table is a quarterly revenue table with columns: ['股號', '日期', '營業收入', '營業費用', '稅後淨利', '每股盈餘']\n\
            Your task is to develop a Python function named 'calculate(table_company, table_daily, table_quarterly)'.Only using Pandas.Using the groupby() function in calculate() and return a new DataFrame table that includes a unique list of stocks.Please rely on table_company to consolidate the stock list and ensures that there are no NaN or Inf values."
        }]

        msg = [{
            "role": "system",
            "content": "As a stock selection strategy robot, your task is to generate Python code based on user requirements. The code should utilize three DataFrame tables for stock selection, namely table_company, table_daily, and table_quarterly. Please note that your response should solely consist of the code itself, and no additional information should be included. After processing, please return a new DataFrame table that includes a unique list of stocks and ensures that there are no NaN or Inf values."
        }, {
            "role": "user",
            "content": "The user requirement:請選出大市值股(前10%)且近期營收成長最高的10檔股票"
        }, {
            "role": "assistant",
            "content": f"{code_example}"
        }]
        msg += user_requirement

        reply_data = self.get_reply(msg)
        cleaned_code = reply_data.replace("```", "").replace("python", "")
        return user_requirement, cleaned_code

    # 程式碼出錯時請 AI 修正
    def ai_debug(self, history, code_str, error_msg):
        msg = [{
            "role": "system",
            "content":
            "You will act as a professional Python code generation robot. \
            I will send you the incorrect code and error message.\
            Please correct and return the fixed code. \n\
            Only using Pandas. \
            Please note that your response should solely \
            consist of the code itself, \
            and no additional information should be included."
        }]
        msg += history
        msg += [{
            "role": "assistant",
            "content": f"{code_str}"
        }, {
            "role": "user",
            "content": f"The error code:{code_str} \n\
            The error message:{error_msg} \n\
            Please reconfirm user requirements \n\
            Your task is to develop a Python function named \
            'calculate(table_company, table_daily, table_quarterly)', \
            Please only using the Pandas library. \
            Please note that your response should solely \
            consist of the code itself, \
            and no additional information should be included."
        }]

        reply_data = self.get_reply(msg)
        cleaned_code = reply_data.replace("```", "").replace("python", "")
        return cleaned_code

    # 建立趨勢報告的訊息指令（Prompt）
    def generate_content_msg(self, stock_id, name_df):
        stock_name = self.stock_info.get_stock_name(
            stock_id, name_df) if stock_id != "大盤" else stock_id

        price_data = self.stock_price(stock_id)
        news_data = self.stock_news(stock_name)

        content_msg = '你現在是一位專業的證券分析師, '\
            '你會依據以下資料來進行分析並給出一份完整的分析報告:\n'
        content_msg += f'近期價格資訊:\n {price_data}\n'

        if stock_id != "大盤":
            stock_value_data = self.stock_fundamental(stock_id)
            if stock_value_data is not None:
                content_msg += f'每季營收資訊：\n {stock_value_data}\n'

        content_msg += f'近期新聞資訊: \n {news_data}\n'
        content_msg += f'請給我{stock_name}近期的趨勢報告,請以詳細、'\
            '嚴謹及專業的角度撰寫此報告,並提及重要的數字, reply in 繁體中文'
        return content_msg

    # StockGPT：單一股票趨勢分析報告
    def stock_gpt(self, stock_id):
        content_msg = self.generate_content_msg(stock_id, self.name_df)
        msg = [{
            "role": "system",
            "content": "你現在是一位專業的證券分析師, 你會統整近期的股價漲幅"
                       "、基本面、新聞資訊等方面並進行分析, 然後生成一份專業的趨勢分析報告, tokens數量上限為1600"
        }, {
            "role": "user",
            "content": content_msg
        }]
        return self.get_reply(msg)

    # 平行產生多檔股票的趨勢報告，回傳 {股號: 報告內容}
    def stock_gpt_batch(self, stock_ids, max_workers=4):
        results = {}

        def worker(sid):
            try:
                return sid, self.stock_gpt(sid)
            except Exception as e:  # noqa: BLE001 — 單檔失敗不影響其他
                return sid, f'{sid} 趨勢報告產生失敗：{e}'

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(worker, sid): sid for sid in stock_ids}
            for future in as_completed(futures):
                sid, report = future.result()
                results[sid] = report
                print(f'{sid} 完成')
        return results
