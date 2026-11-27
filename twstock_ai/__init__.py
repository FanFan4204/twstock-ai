"""twstock-ai：台股 AI 輔助投資分析教學套件。

用法（與課本 F3933 的介面一致）：

    from twstock_ai import StockAnalysis, StockInfo, PdfLoader, StockDB

    stock_db = StockDB()                    # 資料庫（含 公司/日頻/季頻 資料表）
    six = StockAnalysis(openai_api_key)     # AI 選股、趨勢報告
    seven = PdfLoader(openai_api_key)       # 年報下載與向量分析
"""
from .analysis import StockAnalysis
from .db import StockDB
from .info import StockInfo
from .report import PdfLoader

__version__ = '0.1.0'
__all__ = ['StockAnalysis', 'StockDB', 'StockInfo', 'PdfLoader']
