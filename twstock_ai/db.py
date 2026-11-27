"""台股 SQLite 資料庫管理。

資料表結構與課本相容，可直接讀取既有的 stock.db：

- 公司：股號、股名、產業別、股本、市值
- 日頻：股號、日期、開盤價、最高價、最低價、收盤價、還原價、成交量、
        日報酬、殖利率、日本益比、股價淨值比、三大法人買賣超股數、
        融資買入、融卷賣出
- 季頻：股號、年份、季度、營業收入、營業費用、稅後淨利、每股盈餘

與課本原始碼的差異（功能等效、實作重寫）：
- 股價下載內建分批與失敗重試，不需要再 monkeypatch
- TWSE 進階資料對「回傳非 JSON / 被限流」有防護，單一來源失敗不會整批報銷
- requests 全部有 timeout
- 不使用已淘汰的 pandas / Python API
"""
import os
import sqlite3
import time
import math
from datetime import datetime, timedelta

import pandas as pd
import requests
import yfinance as yf
from bs4 import BeautifulSoup

from ._utils import http_get_json, default_data_dir

TWSE_URLS = (
    'https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d'
    '?date={date}&selectType=ALL&response=json',
    'https://www.twse.com.tw/rwd/zh/fund/T86'
    '?date={date}&selectType=ALLBUT0999&response=json',
    'https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN'
    '?date={date}&selectType=STOCK&response=json',
)


class StockDB:
    """台股資料庫。db_path 預設為環境對應的 StockGPT/stock.db。"""

    def __init__(self, db_path=None, db_start_date='2015-01-01'):
        if db_path is None:
            db_path = os.path.join(default_data_dir(), 'stock.db')
        exist = os.path.exists(db_path)  # 是否已建立資料庫
        self.db_path = db_path
        self.db_start_date = db_start_date
        self.conn = sqlite3.connect(db_path)
        self.ids = None
        if not exist:  # 如果未建立資料庫
            print('建立資料庫：' + db_path)
            self.create_tables()

    # 建立資料表（不存在時才會建立）
    def create_tables(self):
        self.conn.execute('''
        CREATE TABLE IF NOT EXISTS 公司 (
            股號 TEXT PRIMARY KEY NOT NULL,
            股名 TEXT,
            產業別 TEXT,
            股本 INTEGER,
            市值 INTEGER
        )
        ''')
        self.conn.execute('''
        CREATE TABLE IF NOT EXISTS 日頻 (
            股號 TEXT,
            日期 TEXT,
            開盤價 REAL, 最高價 REAL, 最低價 REAL,
            收盤價 REAL, 還原價 REAL, 成交量 INTEGER,
            日報酬 REAL, 殖利率 REAL, 日本益比 REAL,
            股價淨值比 REAL, 三大法人買賣超股數 REAL,
            融資買入 REAL, 融卷賣出 REAL,
            PRIMARY KEY (股號, 日期)
        )
        ''')
        self.conn.execute('CREATE INDEX IF NOT EXISTS 日期索引 ON 日頻(日期)')
        self.conn.execute('''
        CREATE TABLE IF NOT EXISTS 季頻 (
            股號 TEXT,
            年份 TEXT,
            季度 REAL,
            營業收入 REAL,
            營業費用 REAL,
            稅後淨利 REAL,
            每股盈餘 REAL,
            PRIMARY KEY (股號, 年份, 季度)
        )
        ''')
        self.conn.commit()

    # 更新股票資訊
    def renew(self, if_renew_qu=True):
        self.renew_company()
        self.renew_daily()
        if if_renew_qu:
            self.renew_quarterly_frequency_basic()

    # 顯示資料表的結構及索引資訊
    def info(self, table):
        cursor = self.conn.execute(f"PRAGMA table_info({table})")
        print(f"\n【{table}】資料表的結構：")
        for column in cursor.fetchall():
            print(column)

        cursor = self.conn.execute(f"PRAGMA index_list({table})")
        print("\n索引資訊：")
        for index in cursor.fetchall():
            print('-------------')
            print(index)
            index_name = index[1]
            cursor = self.conn.execute(f"PRAGMA index_info({index_name})")
            print('索引欄位：')
            for column in cursor.fetchall():
                print(column)

    # 讀取資料（可有多個資料表，以逗號分隔，此時要加上 where 條件。
    #       若有同名欄位，則要寫成 "資料表.欄位"）
    # 參數 psdate (parse_date) 表示是否將日期欄的資料轉為日期型別
    def get(self, table, select=None, where=None, psdate=False):
        if not isinstance(table, str):
            table = ", ".join(table)
        if not select:
            select = "*"
        elif not isinstance(select, str):
            select = ", ".join(select)

        sql = f"SELECT {select} FROM {table}"
        if where:
            sql += f" WHERE {where}"

        if psdate:
            if table == '日頻':
                return pd.read_sql(sql, self.conn, parse_dates=['日期'])
            if table == '季頻':
                sql = '''
                SELECT 股號,
                    營業收入,
                    營業費用,
                    稅後淨利,
                    每股盈餘,
                    strftime('%Y-%m-%d', 年份 || '-' ||
                    CASE
                        WHEN 季度 = 'Q1' THEN '03'
                        WHEN 季度 = 'Q2' THEN '06'
                        WHEN 季度 = 'Q3' THEN '09'
                        WHEN 季度 = 'Q4' THEN '12'
                    END || '-01') as 日期
                FROM 季頻
                ORDER BY 股號 ASC, 日期 DESC'''
                df = pd.read_sql(sql, self.conn, parse_dates=['日期'])
                column_order = ['股號', '日期', '營業收入', '營業費用', '稅後淨利', '每股盈餘']
                return df[column_order]
        return pd.read_sql(sql, self.conn)

    def close(self):
        self.conn.close()

    # ── 以下為更新資料庫的相關方法 ─────────────────────────

    def stock_name(self):
        """讀取上市股票的股號、股名、產業別（證交所 ISIN 頁面）。"""
        if self.ids is not None:
            return self.ids
        print("線上讀取股號、股名、及產業別")
        from ._utils import http_get
        response = http_get('https://isin.twse.com.tw/isin/C_public.jsp?strMode=2')
        url_data = BeautifulSoup(response.text, 'html.parser')
        stock_company = url_data.find_all('tr')

        data = []
        for row in stock_company[2:]:
            cells = row.find_all('td')
            parts = cells[0].text.split('　')
            if len(parts[0].strip()) == 4:
                data.append([parts[0].strip(), parts[1], cells[4].text.strip()])
            else:
                break
        df = pd.DataFrame(data, columns=['股號', '股名', '產業別'])
        self.ids = df
        return df

    def renew_company(self, all=False):
        """更新公司基本資料。預設只加入新上市公司，all=True 則全部重建。"""
        df_old = self.get("公司", '股號,股名,產業別')
        if all or df_old.empty:
            self.conn.execute("DELETE FROM 公司")
            df = self.stock_name()
            print('更新所有的公司：', df)
        else:
            df_new = self.stock_name()
            mask = df_new['股號'].isin(df_old['股號'])
            df = df_new[~mask]
            print('要更新的公司：', df)

        for sid, name, industry in zip(df['股號'], df['股名'], df['產業別']):
            try:
                stock = yf.Ticker(sid + ".TW")
                shares = stock.info.get('sharesOutstanding')
                market_cap = stock.info.get('marketCap')
                self.conn.execute(
                    "INSERT OR REPLACE INTO 公司 values(?,?,?,?,?)",
                    (sid, name, industry, shares, market_cap))
                self.conn.commit()
            except Exception:  # noqa: BLE001 — 單一股票失敗不影響其他
                pass

    @staticmethod
    def quarter_to_int(year, quarter):
        quarter_dict = {"Q1": 1, "Q2": 2, "Q3": 3, "Q4": 4}
        return int(year) * 10 + quarter_dict[quarter]

    def renew_quarterly_frequency_basic(self):
        """更新季頻基本資訊（自 Yahoo 股市頁面抓取）。"""
        cursor = self.conn.execute(
            'SELECT 年份, 季度 FROM 季頻 ORDER BY 年份 DESC, 季度 DESC LIMIT 1')
        m_date = cursor.fetchone()
        if not m_date:
            print('季頻資料表是空的，請先還原資料庫再更新')
            return
        latest_year, latest_quarter = m_date
        print('季頻基本資料的最後更新日：', m_date)

        today = datetime.now()
        q1_release = datetime(today.year, 5, 15)
        q2_release = datetime(today.year, 8, 14)
        q3_release = datetime(today.year, 11, 14)
        q4_release = datetime(today.year, 3, 31)
        if q1_release <= today < q2_release:
            report_type = "Q1"
        elif q2_release <= today < q3_release:
            report_type = "Q2"
        elif q3_release <= today < datetime(today.year + 1, 3, 31) \
                or datetime(today.year - 1, 11, 14) <= today < q4_release:
            report_type = "Q3"
        else:
            report_type = "Q4"
        print(f"當前狀態: {report_type}")

        if report_type == latest_quarter:
            print("不用更新")
            return

        print('更新季頻')
        ids_df = self.stock_name()
        for sid in ids_df['股號']:
            try:
                urls = [f'https://tw.stock.yahoo.com/quote/{sid}.TW/income-statement',
                        f'https://tw.stock.yahoo.com/quote/{sid}.TW/eps']
                df = self.url_find(urls[0]).transpose()
                df.columns = df.iloc[0]
                df = df[1:]
                df.insert(0, '年度/季別', df.index)
                df.columns.name = None
                df = df.reset_index(drop=True)

                df_eps = self.url_find(urls[1])
                combined = df.merge(df_eps, on='年度/季別')
                combined = combined.iloc[:, [0, 1, 3, 5, 6]]
                combined[['年份', '季度']] = combined['年度/季別'].str.split(' ', expand=True)
                combined = combined.drop(columns=['年度/季別'])
                combined = combined[['年份', '季度', '營業收入', '營業費用', '稅後淨利', '每股盈餘']]
                combined.insert(0, '股號', sid)
                try:
                    combined.to_sql('季頻', self.conn, if_exists='append', index=False)
                except Exception:  # noqa: BLE001
                    continue
                print(sid)
            except Exception as e:  # noqa: BLE001 — 單一股票失敗繼續
                print(f'{sid} 季頻更新失敗：{e}')
        print("更新完成")

    def url_find(self, url):
        """從 Yahoo 股市頁面解析財報表格。"""
        key = url.split('/')[-1]
        from ._utils import http_get
        response = http_get(url)
        soup = BeautifulSoup(response.content, 'html.parser')

        table_soup = soup.find('section', {'id': f'qsp-{key}-table'})
        if table_soup is None:
            raise ValueError(f'找不到表格：{url}')
        table_fields = table_soup.find('div', class_='table-header')
        header = list(table_fields.stripped_strings)
        rows = table_soup.find_all('li', class_='List(n)')

        data = []
        for row in rows:
            row_data = list(row.stripped_strings)
            row_data[1] = row_data[1].replace(',', '')
            data.append(row_data[0:2])
        return pd.DataFrame(data, columns=header[0:2])

    def stock_price(self, stock_list, start_date, batch=40, pause=3, retries=3):
        """下載日頻股價（yfinance）。內建分批與失敗重試，避免一次抓太多被限流。"""
        frames = []
        total = math.ceil(len(stock_list) / batch)

        for n in range(total):
            chunk = stock_list[n * batch:(n + 1) * batch]
            df = None
            for attempt in range(1, retries + 1):
                try:
                    df = yf.download(chunk, start=start_date, auto_adjust=False,
                                     progress=False, threads=False, group_by='ticker')
                    if len(df) > 0:
                        break
                except Exception as e:  # noqa: BLE001
                    print(f'  第 {n + 1} 批第 {attempt} 次失敗：{e}')
                    df = None
                time.sleep(pause * attempt * 2)

            if df is None or len(df) == 0:
                print(f'  第 {n + 1}/{total} 批沒抓到，跳過')
                continue

            for stock in chunk:
                sdf = self._extract_stock_frame(df, stock)
                if sdf is None or sdf.dropna(how='all').empty:
                    continue
                sdf['Stock_Id'] = stock.replace('.TW', '')
                frames.append(sdf)

            print(f'  第 {n + 1}/{total} 批完成（累計 {len(frames)} 檔）')
            time.sleep(pause)

        if not frames:
            raise RuntimeError('Yahoo 一檔都沒給，應該是被限流了，過一段時間再試')

        yf_df = pd.concat(frames).reset_index()
        yf_df = yf_df[['Date', 'Stock_Id', 'Open', 'High', 'Low',
                       'Close', 'Adj Close', 'Volume']]
        yf_df = yf_df.rename(columns={
            'Stock_Id': '股號', 'Date': '日期', 'Open': '開盤價', 'High': '最高價',
            'Low': '最低價', 'Close': '收盤價', 'Adj Close': '還原價',
            'Volume': '成交量'})
        yf_df['日期'] = yf_df['日期'].dt.strftime('%Y-%m-%d')
        print('股價下載完成，共 %d 筆' % len(yf_df))
        return yf_df

    @staticmethod
    def _extract_stock_frame(df, stock):
        """從 yfinance 多股票結果取出單一股票，相容不同的欄位階層順序。"""
        if not isinstance(df.columns, pd.MultiIndex):
            return df.copy()  # 單一股票下載本來就是平面欄位
        for level in range(df.columns.nlevels):
            try:
                return df.xs(stock, axis=1, level=level).copy()
            except (KeyError, IndexError):
                continue
        return None

    def stock_advanced(self, date, pause=2):
        """下載單一交易日的證交所進階資料（本益比/法人/融資券）。

        任一來源失敗只會缺該來源的欄位，不會讓整個更新流程中斷。
        date 格式：YYYYMMDD。
        """
        frames = {}

        # 本益比、殖利率、股價淨值比
        try:
            j1 = http_get_json(TWSE_URLS[0].format(date=date), retries=2)
            if j1.get('stat') == 'OK':
                df1 = pd.DataFrame(j1['data'], columns=j1['fields'])
                df1 = df1[['證券代號', '殖利率(%)', '本益比', '股價淨值比']]
                df1.insert(1, '日期', datetime.strptime(date, '%Y%m%d').strftime('%Y-%m-%d'))
                df1 = df1.rename(columns={'證券代號': '股號', '殖利率(%)': '殖利率', '本益比': '日本益比'})
                frames['pe'] = df1
        except Exception as e:  # noqa: BLE001
            print(f'  {date} 本益比資料失敗：{e}')
        time.sleep(pause)

        # 三大法人買賣超
        try:
            j2 = http_get_json(TWSE_URLS[1].format(date=date), retries=2)
            if j2.get('stat') == 'OK':
                df2 = pd.DataFrame(j2['data'], columns=j2['fields'])
                df2 = df2[['證券代號', '三大法人買賣超股數']]
                df2 = df2.rename(columns={'證券代號': '股號'})
                frames['inst'] = df2
        except Exception as e:  # noqa: BLE001
            print(f'  {date} 法人資料失敗：{e}')
        time.sleep(pause)

        # 融資融券
        try:
            j3 = http_get_json(TWSE_URLS[2].format(date=date), retries=2)
            if j3.get('stat') == 'OK':
                data = pd.DataFrame(j3['tables'][1]['data'])
                df3 = data.iloc[:, [0, 2, 9]]
                df3.columns = ['股號', '融資買入', '融卷賣出']
                frames['margin'] = df3
        except Exception as e:  # noqa: BLE001
            print(f'  {date} 融資融券資料失敗：{e}')
        time.sleep(pause)

        if not frames:
            return pd.DataFrame(columns=['股號', '日期'])

        merged = None
        for df in frames.values():
            merged = df if merged is None else merged.merge(df, on='股號', how='outer')
        return merged if merged is not None else pd.DataFrame(columns=['股號', '日期'])

    def renew_daily(self, twse_pause=5):
        """更新日頻基本資訊。twse_pause 為每個交易日之間的休息秒數（防限流）。"""
        cursor = self.conn.execute('SELECT MAX(日期) FROM 日頻 WHERE 開盤價 IS NOT NULL')
        m_date = cursor.fetchone()[0]
        print('日頻基本資料的最後更新日：', m_date)
        if not m_date:
            start_date = self.db_start_date  # 抓全部
        else:
            next_day = datetime.strptime(m_date, '%Y-%m-%d') + timedelta(days=1)
            today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            if next_day >= today:
                print("不用更新！")
                return
            start_date = next_day.strftime('%Y-%m-%d')

        print("開始日期：", start_date)
        stock_list = (self.stock_name()['股號'] + '.TW').tolist()
        base_df = self.stock_price(stock_list, start_date)

        date_list = base_df['日期'].str.replace('-', '').unique().tolist()
        if date_list:
            date_list.pop()  # 最後一天資料可能不完整，跳過

        print("更新日本益比、融資融卷、三大法人資料")
        if len(date_list) == 0:
            print('不用更新!')
            return

        advance_frames = []
        for date in date_list:
            df = self.stock_advanced(date)
            if len(df) > 0:
                advance_frames.append(df)
            print("完成更新:", date)
            time.sleep(twse_pause)

        if advance_frames:
            advance_df = pd.concat(advance_frames, ignore_index=True)
            final_df = pd.merge(base_df, advance_df, on=['日期', '股號'], how='left')
        else:
            print('進階資料全部抓不到，只寫入股價資料')
            final_df = base_df

        print(final_df)
        final_df.to_sql('日頻', self.conn, if_exists='append', index=False)

    # 顯示所有資料表的結構及索引資訊
    def table_info(self):
        t_list = {}
        cursor = self.conn.execute("SELECT name FROM sqlite_master WHERE type='table';")
        table_names = cursor.fetchall()

        print("●顯示所有資料表的結構及索引資訊")
        print("=" * 40)
        for table in table_names:
            table_name = table[0]
            print(f"資料表：{table_name}\n")

            cursor.execute(f"PRAGMA table_info({table_name});")
            column_names = []
            for column in cursor.fetchall():
                column_names.append(column[1])
                if column[5] == 0:
                    print(f"欄位：{column[1]}, {column[2]}")
                else:
                    print(f"欄位：{column[1]}, {column[2]}, 主键：{column[5]}")

            cursor.execute(f"PRAGMA index_list({table_name});")
            for index in cursor.fetchall():
                is_unique = "唯一" if index[2] else "非唯一"
                print(f"索引：{index[1]}, 類型：{is_unique}")
            t_list[table_name] = column_names
            print("=" * 40)
        return t_list

    # 檢查所有資料表的資料範圍及空值狀況
    def table_check(self, table_list=None):
        table = ('公司', '日頻', '季頻')
        table_msg = ('公司(記錄數, 股號數)',
                     '日頻(記錄數, 股號數, 由, 到)',
                     '季頻(記錄數, 股號數, 由, 到)')
        query = (
            'SELECT COUNT(*), COUNT(DISTINCT 股號) FROM 公司',
            'SELECT COUNT(*), COUNT(DISTINCT 股號), MIN(日期), MAX(日期) FROM 日頻',
            'SELECT COUNT(*), COUNT(DISTINCT 股號), MIN(年份), MAX(年份) FROM 季頻')
        print("●檢查所有資料表的資料筆數、日期範圍、及空值狀況")
        if table_list is None:
            table_list = range(3)
        for i in table_list:
            print("=" * 40)
            cursor = self.conn.execute(query[i])
            print(f"○{table_msg[i]}")
            print(cursor.fetchone())
        print("=" * 40)
