"""共用工具：環境偵測、HTTP 重試、預設路徑。"""
import os
import threading
import time
import requests

_UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}


class RateLimiter:
    """執行緒安全的全域速率限制器。

    保證任意兩次 wait() 放行之間至少間隔 min_interval 秒，
    供多個 worker 共用，把併發請求壓成穩定的節奏。
    """

    def __init__(self, min_interval=0.6):
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self):
        with self._lock:
            delta = time.monotonic() - self._last
            if delta < self.min_interval:
                time.sleep(self.min_interval - delta)
            self._last = time.monotonic()


def is_colab():
    """是否在 Google Colab 環境中執行。"""
    try:
        import google.colab  # noqa: F401
        return True
    except ImportError:
        return False


def default_data_dir():
    """預設資料目錄：Colab 用雲端硬碟路徑，本機用 ./StockGPT。

    注意：Colab 上需先自行 drive.mount('/content/drive')。
    """
    if is_colab():
        return '/content/drive/MyDrive/StockGPT'
    return os.path.join(os.getcwd(), 'StockGPT')


def http_get(url, retries=3, timeout=30, pause=2, **kwargs):
    """帶重試與 timeout 的 GET。每次失敗間隔遞增。"""
    kwargs.setdefault('headers', _UA)
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, timeout=timeout, **kwargs)
            resp.raise_for_status()
            return resp
        except Exception as e:  # noqa: BLE001 — 教學套件，重試後再決定
            last_err = e
            if attempt < retries:
                time.sleep(pause * attempt)
    raise last_err


def http_get_json(url, retries=3, timeout=30, pause=2, **kwargs):
    """GET 並解析 JSON；回應不是 JSON（被限流/擋爬蟲）時視為失敗重試。"""
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            return http_get(url, retries=1, timeout=timeout, **kwargs).json()
        except Exception as e:  # 包含 requests 的 JSONDecodeError
            last_err = e
            if attempt < retries:
                time.sleep(pause * attempt)
    raise last_err
