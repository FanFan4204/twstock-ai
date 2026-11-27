"""上市股票基本資料查詢（股號、股名、產業別）。"""
import os

import pandas as pd
from bs4 import BeautifulSoup

from ._utils import http_get


class StockInfo:
    """股號/股名對照。支援快取檔，避免每次重新跟證交所要。"""

    def stock_name(self, cache_path=None):
        """取得全部上市股票的股號、股名、產業別。

        cache_path 指定 CSV 快取位置；存在時直接讀取，不存在則線上抓取後寫入。
        """
        if cache_path and os.path.exists(cache_path):
            print('讀取快取的股號對照表')
            return pd.read_csv(cache_path, dtype={'股號': str})

        print('線上讀取股號、股名、產業別（第一次比較慢）...')
        response = http_get('https://isin.twse.com.tw/isin/C_public.jsp?strMode=2')
        url_data = BeautifulSoup(response.text, 'html.parser')
        stock_company = url_data.find_all('tr')

        data = [
            (row.find_all('td')[0].text.split('　')[0].strip(),
             row.find_all('td')[0].text.split('　')[1],
             row.find_all('td')[4].text.strip())
            for row in stock_company[2:]
            if len(row.find_all('td')[0].text.split('　')[0].strip()) == 4
        ]
        df = pd.DataFrame(data, columns=['股號', '股名', '產業別'])

        if cache_path:
            df.to_csv(cache_path, index=False, encoding='utf-8-sig')
            print(f'已快取 {len(df)} 檔股票 → {cache_path}')
        return df

    def get_stock_name(self, stock_id, name_df):
        """由股號查股名。"""
        return name_df.set_index('股號').loc[stock_id, '股名']
