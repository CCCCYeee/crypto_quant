"""
data_fetcher.py — 加密货币市场数据获取模块
=============================================
全部使用 Binance 公开 REST API（无需 API Key）
支持所有 USDT 永续合约交易对（BTC/ETH/山寨币）

数据源：
  K线 / 价格 / 资金费率 → Binance Futures 公开接口
  恐慌贪婪指数          → alternative.me 公开接口
  多空比                → Binance Futures 公开接口
"""

import requests
import pandas as pd
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Any

# ─── API 基础地址 ───────────────────────────────────────────────
FUTURES_BASE = "https://fapi.binance.com"
FNG_URL      = "https://api.alternative.me/fng/?limit=1"
TIMEOUT      = 12   # 请求超时（秒）；12s 适合国内网络环境


# ─── 内部工具 ────────────────────────────────────────────────────

def _get(url: str, params: dict = None, timeout: int = TIMEOUT) -> Any:
    """
    统一 GET 请求封装（含错误处理）
    加密货币行情接口应对低延迟、高频调用，需严格设置超时
    """
    try:
        resp = requests.get(url, params=params, timeout=timeout)
        resp.raise_for_status()
        return resp.json()
    except requests.exceptions.Timeout:
        raise ConnectionError(f"请求超时（>{timeout}s），请检查网络或代理：{url}")
    except requests.exceptions.ConnectionError:
        raise ConnectionError(f"网络连接失败，请检查网络状态：{url}")
    except requests.exceptions.HTTPError as e:
        raise ConnectionError(f"HTTP {e.response.status_code} 错误：{url}")
    except Exception as e:
        raise ConnectionError(f"数据请求异常：{e}")


def _ema_trend(close: pd.Series) -> str:
    """EMA20 vs EMA50 趋势判断（多空共用逻辑）"""
    e20 = close.ewm(span=20, adjust=False).mean().iloc[-1]
    e50 = close.ewm(span=50, adjust=False).mean().iloc[-1]
    return "bull 🐂" if e20 > e50 else "bear 🐻"


# ─── 核心数据获取函数 ─────────────────────────────────────────────

def fetch_klines(
    symbol:   str,
    interval: str = "1h",
    limit:    int = 300,
) -> pd.DataFrame:
    """
    获取 Binance 永续合约 K线数据（OHLCV）

    :param symbol:   交易对，全大写，如 BTCUSDT / ETHUSDT
    :param interval: K线周期：1m/3m/5m/15m/30m/1h/2h/4h/6h/12h/1d
    :param limit:    K线根数，最大 1500（建议 200~500 覆盖足够历史）
    :return:         标准 OHLCV DataFrame，包含 datetime/open/high/low/close/volume/quote_volume
    """
    url  = f"{FUTURES_BASE}/fapi/v1/klines"
    data = _get(url, {
        "symbol":   symbol.upper(),
        "interval": interval,
        "limit":    limit,
    })

    df = pd.DataFrame(data, columns=[
        "timestamp", "open", "high", "low", "close", "volume",
        "close_time", "quote_volume", "trades_count",
        "taker_buy_vol", "taker_buy_quote_vol", "ignore",
    ])

    for col in ["open", "high", "low", "close", "volume", "quote_volume"]:
        df[col] = df[col].astype(float)

    df["datetime"] = pd.to_datetime(df["timestamp"], unit="ms")
    return df[["datetime", "open", "high", "low", "close", "volume", "quote_volume"]]


def fetch_ticker_24h(symbol: str) -> Dict:
    """
    获取 24h 行情统计数据
    :return: price/high/low/volume(base)/quote_volume(USDT)/price_change_pct
    """
    url  = f"{FUTURES_BASE}/fapi/v1/ticker/24hr"
    data = _get(url, {"symbol": symbol.upper()})

    return {
        "price":            float(data["lastPrice"]),
        "high":             float(data["highPrice"]),
        "low":              float(data["lowPrice"]),
        "volume":           float(data["volume"]),          # base asset 成交量
        "quote_volume":     float(data["quoteVolume"]),     # USDT 成交额
        "price_change_pct": float(data["priceChangePercent"]),
        "count":            int(data["count"]),             # 成交笔数
    }


def fetch_funding_rate(symbol: str) -> Dict:
    """
    获取当前资金费率与标记价格
    资金费率决定多空持仓成本，正费率多头付费给空头，负费率反之
    """
    try:
        url  = f"{FUTURES_BASE}/fapi/v1/premiumIndex"
        data = _get(url, {"symbol": symbol.upper()})
        return {
            "funding_rate": float(data.get("lastFundingRate", 0)),
            "mark_price":   float(data.get("markPrice",  0)),
            "index_price":  float(data.get("indexPrice", 0)),
        }
    except:
        return {"funding_rate": 0.0, "mark_price": 0.0, "index_price": 0.0}


def fetch_open_interest_usd(symbol: str, price: float = 0.0) -> float:
    """
    获取未平仓合约量（USD 计价）
    OI 越大代表市场参与度越高；OI 快速下降可能预示趋势结束

    :param price: 已知的当前价格；传入则省去额外 HTTP 请求
    """
    try:
        url    = f"{FUTURES_BASE}/fapi/v1/openInterest"
        data   = _get(url, {"symbol": symbol.upper()})
        oi_qty = float(data.get("openInterest", 0))
        if price <= 0:
            price = float(_get(f"{FUTURES_BASE}/fapi/v1/ticker/price",
                               {"symbol": symbol.upper()})["price"])
        return oi_qty * price
    except:
        return 0.0


def fetch_ls_ratio(symbol: str, period: str = "1h") -> float:
    """
    获取全局多空账户比（Long/Short Ratio）
    > 1.5 → 市场偏多，注意过热风险
    < 0.7 → 市场偏空，注意恐慌踩踏
    :param period: 5m/15m/30m/1h/2h/4h/6h/12h/1d
    """
    try:
        url  = f"{FUTURES_BASE}/futures/data/globalLongShortAccountRatio"
        data = _get(url, {"symbol": symbol.upper(), "period": period, "limit": 1})
        if data:
            return float(data[0].get("longShortRatio", 1.0))
    except:
        pass
    return 1.0


def fetch_fear_greed() -> Dict:
    """
    获取加密货币恐慌贪婪指数（来自 alternative.me，每天更新）
    0=极度恐慌，25=恐慌，50=中性，75=贪婪，100=极度贪婪
    极度恐慌 → 历史上常是底部买点
    极度贪婪 → 历史上常是顶部卖点
    """
    try:
        data = _get(FNG_URL, timeout=8)
        if data and data.get("data"):
            item = data["data"][0]
            return {
                "value":          int(item["value"]),
                "classification": item["value_classification"],
            }
    except:
        pass
    return {"value": 50, "classification": "Neutral"}


def fetch_btc_trend(interval: str = "4h") -> str:
    """
    判断 BTC 当前趋势（基于 EMA20 vs EMA50）
    用于辅助判断山寨币方向——BTC 是整体市场的风向标
    """
    try:
        df = fetch_klines("BTCUSDT", interval, limit=60)
        return _ema_trend(df["close"])
    except:
        return "N/A"


# ─── 主入口：并发获取所有市场数据 ────────────────────────────────

def get_all_market_data(
    symbol:   str,
    interval: str = "1h",
    limit:    int = 300,
) -> Dict:
    """
    并发获取全量市场数据（主入口函数）
    所有独立 HTTP 请求通过 ThreadPoolExecutor 并行执行，
    总耗时约等于单次最慢请求，而非各请求之和。

    :return: {
        klines:    OHLCV DataFrame
        ticker:    24h 行情统计
        funding:   资金费率
        oi_usd:    OI（USD）
        ls_ratio:  多空比
        fng:       恐慌贪婪指数
        btc_trend: BTC 4H趋势
    }
    """
    sym    = symbol.upper()
    is_btc = sym.startswith("BTC")
    result: Dict = {}

    # 并发执行所有独立请求
    def _safe(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception:
            return None

    tasks = {
        "klines":   lambda: fetch_klines(sym, interval, limit),
        "ticker":   lambda: fetch_ticker_24h(sym),
        "funding":  lambda: fetch_funding_rate(sym),
        "ls_ratio": lambda: fetch_ls_ratio(sym),
        "fng":      lambda: fetch_fear_greed(),
    }
    if not is_btc:
        tasks["btc_trend"] = lambda: fetch_btc_trend()

    with ThreadPoolExecutor(max_workers=len(tasks)) as ex:
        futures = {key: ex.submit(_safe, fn) for key, fn in tasks.items()}
        for key, fut in futures.items():
            result[key] = fut.result()

    # K线为核心数据，失败则整体失败（上层已有 spinner 错误处理）
    if result["klines"] is None:
        raise ConnectionError(f"无法获取 {sym} K线数据，请检查网络")

    # ticker 兜底
    if result["ticker"] is None:
        last_close = float(result["klines"]["close"].iloc[-1])
        result["ticker"] = {
            "price": last_close, "high": last_close, "low": last_close,
            "volume": 0.0, "quote_volume": 0.0, "price_change_pct": 0.0, "count": 0,
        }

    # funding / ls_ratio 兜底
    if result["funding"] is None:
        result["funding"] = {"funding_rate": 0.0, "mark_price": 0.0, "index_price": 0.0}
    if result["ls_ratio"] is None:
        result["ls_ratio"] = 1.0
    if result["fng"] is None:
        result["fng"] = {"value": 50, "classification": "Neutral"}

    # OI 依赖 ticker 价格（避免额外 HTTP 请求）
    try:
        result["oi_usd"] = fetch_open_interest_usd(sym, price=result["ticker"]["price"])
    except:
        result["oi_usd"] = 0.0

    # BTC 趋势：BTC 本身直接用已有 K 线计算，无需再次请求
    if is_btc:
        result["btc_trend"] = _ema_trend(result["klines"]["close"])
    elif result.get("btc_trend") is None:
        result["btc_trend"] = "N/A"

    return result
