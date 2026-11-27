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
            assert row.iloc[0]['殖利率'] == 1.5
            assert row.iloc[0]['三大法人買賣超股數'] == 1000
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


# ── 8. RateLimiter 節流 ─────────────────────────
def test_rate_limiter():
    import time
    from twstock_ai._utils import RateLimiter
    limiter = RateLimiter(0.1)
    t0 = time.monotonic()
    for _ in range(4):
        limiter.wait()
    elapsed = time.monotonic() - t0
    assert elapsed >= 0.27, f'4 次放行應間隔近 3 個間隔（含時脈誤差），實際 {elapsed:.3f}s'


# ── 9. stock_advanced 缺本益比來源仍補日期 ──────
def test_stock_advanced_date_backfill():
    from twstock_ai import StockDB
    import twstock_ai.db as dbmod

    def partial_json(url, **kw):
        if 'BWIBBU' in url:
            raise ValueError('被限流')  # 本益比來源失敗
        if 'T86' in url:
            return {'stat': 'OK', 'fields': ['證券代號', '三大法人買賣超股數'],
                    'data': [['2330', '1000']]}
        return {'stat': 'OK', 'tables': [{}, {'data': [['2330', 'x', '100', 'a', 'b', 'c', 'd', 'e', 'f', '50']]}]}

    orig = dbmod.http_get_json
    dbmod.http_get_json = partial_json
    try:
        with tempfile.TemporaryDirectory() as tmp:
            db = StockDB(os.path.join(tmp, 't.db'))
            df = db.stock_advanced('20251124', pause=0)
            # 本益比失敗時 outer merge 結果原本沒有日期欄，應被補上
            assert '日期' in df.columns, df.columns
            assert df.iloc[0]['日期'] == '2025-11-24'
            assert df.iloc[0]['三大法人買賣超股數'] == 1000
            db.close()
    finally:
        dbmod.http_get_json = orig


# ── 10. 季頻過濾：只留更新的季度 ────────────────
def test_filter_new_quarters():
    from twstock_ai import StockDB
    with tempfile.TemporaryDirectory() as tmp:
        db = StockDB(os.path.join(tmp, 't.db'))
        combined = pd.DataFrame({
            '股號': ['2330'] * 4,
            '年份': ['2025', '2025', '2026', '2026'],
            '季度': ['Q1', 'Q2', 'Q1', 'Q3'],
            '營業收入': [1, 2, 3, 4], '營業費用': [0] * 4,
            '稅後淨利': [0] * 4, '每股盈餘': [0] * 4,
        })
        # threshold = 2025Q1 → 只剩 Q2 之後的 3 列
        out = db._filter_new_quarters(combined, StockDB.quarter_to_int('2025', 'Q1'))
        assert len(out) == 3, out
        assert 'Q1' not in out[out['年份'] == '2025']['季度'].values
        # threshold = 2026Q3 → 全被過濾
        out2 = db._filter_new_quarters(combined, StockDB.quarter_to_int('2026', 'Q3'))
        assert len(out2) == 0
        db.close()


# ── 11. renew_daily 併發 + 分批寫入（mock 網路）──
def test_renew_daily_parallel():
    from twstock_ai import StockDB

    with tempfile.TemporaryDirectory() as tmp:
        db = StockDB(os.path.join(tmp, 't.db'))
        # 假裝 db 已有到 2026-01-05 的資料
        db.conn.execute(
            "INSERT INTO 日頻 (股號, 日期, 開盤價) VALUES ('2330', '2026-01-05', 100)")
        db.conn.commit()

        # mock 股價下載：2 檔 × 4 個交易日（1/6~1/9）
        dates = pd.date_range('2026-01-06', periods=4).strftime('%Y-%m-%d').tolist()
        rows = []
        for sid in ('2330', '2317'):
            for d in dates:
                rows.append({'股號': sid, '日期': d, '開盤價': 1, '最高價': 1,
                             '最低價': 1, '收盤價': 1, '還原價': 1, '成交量': 1})
        base = pd.DataFrame(rows)
        db.stock_price = lambda sl, sd: base
        db.stock_name = lambda: pd.DataFrame(
            {'股號': ['2330', '2317'], '股名': ['a', 'b'], '產業別': ['x', 'x']})

        # mock 進階資料：每天回 2 檔；其中一天回空（模擬失敗）
        def fake_advanced(date, rate_limiter=None):
            if date == '20260107':
                return pd.DataFrame(columns=['股號', '日期'])
            hyphen = f'{date[:4]}-{date[4:6]}-{date[6:8]}'
            return pd.DataFrame({
                '股號': ['2330', '2317'], '日期': [hyphen] * 2,
                '殖利率': [1.0, 2.0], '日本益比': [10, 20], '股價淨值比': [1, 1],
                '三大法人買賣超股數': [5, 6], '融資買入': [7, 8], '融卷賣出': [9, 9]})
        db.stock_advanced = fake_advanced

        db.renew_daily(workers=3, batch_write=1)  # 每天一批，驗證分批寫入

        # date_list.pop() 會去掉最後一天 1/9 → 1/6,1/7,1/8 三天
        out = db.get('日頻', where="股號='2330' AND 日期 > '2026-01-05'")
        assert len(out) == 3, out
        # 1/7 進階資料失敗 → 股價仍在但殖利率為 NaN（left merge 的效果）
        r7 = db.get('日頻', where="股號='2330' AND 日期='2026-01-07'")
        assert len(r7) == 1
        assert pd.isna(r7.iloc[0]['殖利率']), '失敗日應保留股價、進階欄位為空'
        r6 = db.get('日頻', where="股號='2330' AND 日期='2026-01-06'")
        assert r6.iloc[0]['殖利率'] == 1.0
        db.close()


# ── 12. yfinance 季頻轉換（單位/季度對映/NaN 過濾）─
def test_yf_income_stmt_to_rows():
    from twstock_ai import StockDB
    import numpy as np
    cols = pd.to_datetime(['2026-09-30', '2026-06-30', '2025-06-30'])
    inc = pd.DataFrame({
        cols[0]: [1494243284000.0, 116436437000.0, 763340827000.0, 29.43],
        cols[1]: [1270380250000.0, 100000000000.0, 600000000000.0, 27.25],
        cols[2]: [np.nan, np.nan, np.nan, np.nan],  # 整季缺資料應被丟棄
    }, index=['Total Revenue', 'Operating Expense', 'Net Income', 'Basic EPS']).T
    # transpose 後 index 是季尾日期、columns 是科目——轉回 yfinance 的方向
    inc = inc.T

    out = StockDB._yf_income_stmt_to_rows('2330', inc)
    assert len(out) == 2, out  # 全 NaN 季被丟掉
    q3 = out[out['季度'] == 'Q3'].iloc[0]
    assert q3['年份'] == '2026'
    assert q3['營業收入'] == 1494243284.0, q3['營業收入']  # 元 → 千元
    assert q3['營業費用'] == 116436437.0
    assert q3['稅後淨利'] == 763340827.0
    assert q3['每股盈餘'] == 29.43  # EPS 不換算
    q2 = out[out['季度'] == 'Q2'].iloc[0]
    assert q2['每股盈餘'] == 27.25
    # 空表不炸
    empty = StockDB._yf_income_stmt_to_rows('9999', inc.iloc[:, 0:0])
    assert len(empty) == 0


# ── 13. 逗號字串清理 + ETF 日期補齊 ─────────────
def test_numeric_cleaning_and_etf_date():
    from twstock_ai import StockDB
    import twstock_ai.db as dbmod

    def comma_json(url, **kw):
        if 'BWIBBU' in url:
            return {'stat': 'OK', 'fields': ['證券代號', '殖利率(%)', '本益比', '股價淨值比'],
                    'data': [['2330', '1.5', '20', '3']]}  # ETF 0050 不在本益比資料
        if 'T86' in url:
            return {'stat': 'OK', 'fields': ['證券代號', '三大法人買賣超股數'],
                    'data': [['2330', '-2,191,726'], ['0050', '231,175']]}
        return {'stat': 'OK', 'tables': [{}, {'data': [['2330', 'x', '1,100', 'a', 'b', 'c', 'd', 'e', 'f', '50']]}]}

    orig = dbmod.http_get_json
    dbmod.http_get_json = comma_json
    try:
        with tempfile.TemporaryDirectory() as tmp:
            db = StockDB(os.path.join(tmp, 't.db'))
            df = db.stock_advanced('20251124', pause=0)
            r = df[df['股號'] == '2330'].iloc[0]
            # 逗號字串要轉成數值
            assert r['三大法人買賣超股數'] == -2191726, r['三大法人買賣超股數']
            assert r['融資買入'] == 1100, r['融資買入']
            import numpy as np
            assert isinstance(r['三大法人買賣超股數'], (int, float, np.integer, np.floating))
            # ETF 不在本益比資料，但日期要補齊不能是 NaN
            etf = df[df['股號'] == '0050'].iloc[0]
            assert etf['日期'] == '2025-11-24', f"ETF 日期變成 {etf['日期']}"
            assert etf['三大法人買賣超股數'] == 231175
            assert pd.isna(etf['殖利率'])  # ETF 本來就沒有本益比，結構性 NULL
            db.close()
    finally:
        dbmod.http_get_json = orig


# ── 14. repair_daily_advanced 回填 ───────────────
def test_repair_daily_advanced():
    from twstock_ai import StockDB

    with tempfile.TemporaryDirectory() as tmp:
        db = StockDB(os.path.join(tmp, 't.db'))
        # 既有列：股價有、進階欄位 NULL（死區）
        for sid in ('2330', '2317'):
            db.conn.execute(
                "INSERT INTO 日頻 (股號, 日期, 開盤價, 收盤價) VALUES (?, '2025-09-15', 100, 101)",
                (sid,))
        # 對照組：進階資料完整的日子（NULL 率低，不該被回填）
        db.conn.execute(
            "INSERT INTO 日頻 VALUES ('2330', '2025-09-16', 1, 1, 1, 1, 1, 1, "
            "NULL, 2.0, 10, 1, 5, 6, 7)")
        db.conn.commit()

        def fake_advanced(date, rate_limiter=None):
            return pd.DataFrame({
                '股號': ['2330', '2317'], '日期': ['2025-09-15'] * 2,
                '殖利率': [1.5, 2.5], '日本益比': [10.0, 20.0], '股價淨值比': [1.0, 1.0],
                '三大法人買賣超股數': [100, 200], '融資買入': [30, 40], '融卷賣出': [50, 60]})
        db.stock_advanced = fake_advanced

        db.repair_daily_advanced('2025-09-01', '2025-09-30', req_interval=0)

        r = db.get('日頻', where="股號='2330' AND 日期='2025-09-15'").iloc[0]
        assert r['殖利率'] == 1.5, dict(r)
        assert r['開盤價'] == 100, '股價欄位不應被更動'
        assert r['融卷賣出'] == 50
        # 對照組不該被碰到
        r2 = db.get('日頻', where="股號='2330' AND 日期='2025-09-16'").iloc[0]
        assert r2['殖利率'] == 2.0, '完整的日子不應被回填覆寫'
        db.close()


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
        ('RateLimiter 節流', test_rate_limiter),
        ('stock_advanced 日期補救', test_stock_advanced_date_backfill),
        ('季頻新季度過濾', test_filter_new_quarters),
        ('renew_daily 併發分批寫入', test_renew_daily_parallel),
        ('yfinance 季頻轉換', test_yf_income_stmt_to_rows),
        ('逗號清理+ETF日期', test_numeric_cleaning_and_etf_date),
        ('repair 回填', test_repair_daily_advanced),
    ]
    print('=== twstock-ai 離線驗證 ===')
    for name, fn in tests:
        check(name, fn)
    print()
    if FAILURES:
        print(f'{len(FAILURES)} 項失敗')
        for name, e in FAILURES:
            print(f'  - {name}: {type(e).__name__}: {e}')
        sys.exit(1)
    print('全部通過')
