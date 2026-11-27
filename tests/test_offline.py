# -*- coding: utf-8 -*-
"""twstock-ai 離線驗證：import、schema、行為（mock 網路）。

執行方式：python tests/test_offline.py
"""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd

FAILURES = []


def check(name, fn):
    try:
        fn()
        print(f'  [PASS] {name}')
    except Exception as e:  # noqa: BLE001
        FAILURES.append((name, e))
        print(f'  [FAIL] {name}: {type(e).__name__}: {e}')


# ── 1. import 測試 ──────────────────────────────
def test_imports():
    import twstock_ai
    from twstock_ai import StockAnalysis, StockInfo, PdfLoader, StockDB
    assert twstock_ai.__version__
    for cls in (StockAnalysis, StockInfo, PdfLoader, StockDB):
        assert isinstance(cls, type)


# ── 2. StockDB schema 與既有 stock.db 相容 ──────
def test_schema_create():
    from twstock_ai import StockDB
    with tempfile.TemporaryDirectory() as tmp:
        db = StockDB(os.path.join(tmp, 'test.db'))
        tables = [r[0] for r in db.conn.execute(
            "select name from sqlite_master where type='table'")]
        assert '公司' in tables and '日頻' in tables and '季頻' in tables, tables
        cols = [c[1] for c in db.conn.execute("pragma table_info(日頻)")]
        expected = ['股號', '日期', '開盤價', '最高價', '最低價', '收盤價', '還原價',
                    '成交量', '日報酬', '殖利率', '日本益比', '股價淨值比',
                    '三大法人買賣超股數', '融資買入', '融卷賣出']
        assert cols == expected, cols
        db.close()


def test_read_existing_db():
    from twstock_ai import StockDB
    real = r'D:\上課\碩二\財經資料科學\StockGPT\stock.db'
    if not os.path.exists(real):
        print('    (skip: 找不到真實 stock.db)')
        return
    db = StockDB(real)
    df_company = db.get("公司")
    df_daily = db.get("日頻", psdate=True)
    df_quarterly = db.get("季頻", psdate=True)
    assert len(df_company) > 900, len(df_company)
    assert len(df_daily) > 1_000_000, len(df_daily)
    assert len(df_quarterly) > 10000, len(df_quarterly)
    assert '股號' in df_company.columns and '市值' in df_company.columns
    assert '日期' in df_daily.columns and '日本益比' in df_daily.columns
    assert '每股盈餘' in df_quarterly.columns and '日期' in df_quarterly.columns
    # psdate 要真的轉成日期型別
    assert pd.api.types.is_datetime64_any_dtype(df_daily['日期'])
    assert pd.api.types.is_datetime64_any_dtype(df_quarterly['日期'])
    db.close()


# ── 3. 初始化不需網路（lazy name_df）────────────
def test_lazy_init():
    from twstock_ai import StockAnalysis, PdfLoader
    six = StockAnalysis('sk-test-fake-key')
    assert six._name_df is None, 'name_df 應該延遲載入'
    seven = PdfLoader('sk-test-fake-key', base_dir=tempfile.gettempdir())
    assert os.environ.get('OPENAI_API_KEY') == 'sk-test-fake-key'
    assert seven.pdf_dir.endswith('PDF')
    assert seven.db_dir.endswith('DB')


# ── 4. yfinance 多股票欄位擷取 ──────────────────
def test_extract_stock_frame():
    from twstock_ai.db import StockDB
    import numpy as np
    # 模擬 group_by='ticker' 的 MultiIndex 欄位
    idx = pd.date_range('2026-01-01', periods=3)
    data = {('2330.TW', 'Close'): [1, 2, 3], ('2330.TW', 'Open'): [1, 2, 3],
            ('2317.TW', 'Close'): [4, 5, 6], ('2317.TW', 'Open'): [4, 5, 6]}
    df = pd.DataFrame(data, index=idx)
    df.columns = pd.MultiIndex.from_tuples(df.columns)
    out = StockDB._extract_stock_frame(df, '2330.TW')
    assert list(out.columns) == ['Close', 'Open'], out.columns
    assert len(out) == 3
    # 平面欄位（單一股票）也應直接回傳
    flat = pd.DataFrame({'Close': [1, 2]}, index=idx[:2])
    out2 = StockDB._extract_stock_frame(flat, 'x.TW')
    assert len(out2) == 2


# ── 5. stock_advanced 防護（mock TWSE）──────────
def test_stock_advanced_guard():
    from twstock_ai import StockDB
    import twstock_ai.db as dbmod

    # 模擬 TWSE 回傳非 JSON（被限流）
    def fake_json(url, **kw):
        raise ValueError('Expecting value')
    orig = dbmod.http_get_json
    dbmod.http_get_json = fake_json
    try:
        with tempfile.TemporaryDirectory() as tmp:
            db = StockDB(os.path.join(tmp, 't.db'))
            df = db.stock_advanced('20251124', pause=0)
            assert list(df.columns) == ['股號', '日期'], df.columns
            assert len(df) == 0
            db.close()
    finally:
        dbmod.http_get_json = orig

    # 模擬 TWSE 正常回應
    def ok_json(url, **kw):
        if 'BWIBBU' in url:
            return {'stat': 'OK', 'fields': ['證券代號', '殖利率(%)', '本益比', '股價淨值比'],
                    'data': [['2330', '1.5', '20', '3']]}
        if 'T86' in url:
            return {'stat': 'OK', 'fields': ['證券代號', '三大法人買賣超股數'],
                    'data': [['2330', '1000']]}
        return {'stat': 'OK', 'tables': [{}, {'data': [['2330', 'x', '100', 'a', 'b', 'c', 'd', 'e', 'f', '50']]}]}
    dbmod.http_get_json = ok_json
    try:
        with tempfile.TemporaryDirectory() as tmp:
            db = StockDB(os.path.join(tmp, 't.db'))
            df = db.stock_advanced('20251124', pause=0)
            row = df[df['股號'] == '2330']
            assert len(row) == 1, df
            assert row.iloc[0]['殖利率'] == '1.5'
            assert row.iloc[0]['三大法人買賣超股數'] == '1000'
            assert row.iloc[0]['日期'] == '2025-11-24'
            db.close()
    finally:
        dbmod.http_get_json = orig


# ── 6. embeddings 可插拔 ────────────────────────
def test_embeddings_injectable():
    from twstock_ai import PdfLoader

    class FakeEmb:
        pass

    fake = FakeEmb()
    seven = PdfLoader('sk-test', base_dir=tempfile.gettempdir(), embeddings=fake)
    assert seven._make_embeddings() is fake


# ── 7. AI prompt 組裝（不連線）───────────────────
def test_ai_debug_structure():
    from twstock_ai import StockAnalysis
    six = StockAnalysis('sk-test')
    # get_reply 失敗時要回字串而非例外（mock client 不連線直接看 ai_debug 流程）
    class FakeCompletions:
        def create(self, model, messages):
            class R:
                class C:
                    class M:
                        content = '```python\ndef calculate(a,b,c):\n    pass\n```'
                    message = M()
                choices = [C()]
            return R()
    six.client = type('C', (), {'chat': type('X', (), {'completions': FakeCompletions()})()})()
    code = six.ai_debug([{'role': 'user', 'content': 'x'}], 'broken', 'err msg')
    assert 'def calculate' in code
    assert '```' not in code


if __name__ == '__main__':
    tests = [
        ('import 測試', test_imports),
        ('schema 建立', test_schema_create),
        ('讀取既有 stock.db', test_read_existing_db),
        ('初始化 lazy/不需網路', test_lazy_init),
        ('yfinance 欄位擷取', test_extract_stock_frame),
        ('stock_advanced 防護', test_stock_advanced_guard),
        ('embeddings 可插拔', test_embeddings_injectable),
        ('ai_debug 流程', test_ai_debug_structure),
    ]
    print('=== twstock-ai 離線驗證 ===')
    for name, fn in tests:
        check(name, fn)
    print()
    if FAILURES:
        print(f'{len(FAILURES)} 項失敗')
        sys.exit(1)
    print('全部通過')
