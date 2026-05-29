"""
data_fetcher.py — 加密货币市场数据获取模块
=============================================
全部使用 Binance 公开 REST API（无需 API Key）
支持所有 USDT 永续合约交易对（BTC/ETH/山寨币）

数据源：
  K线 / 价格 / 资金费率 → Binance Futures 公开接口
  恐慌贪婪指数          → alternative.me 公开接口
  多空比                → Binance Futures 公开接口

v3.3 新增：
  ① 分批次 K线请求（>1000根时自动分批，逐页向历史回溯）
  ② 历史 K线内存缓存（TTL=300s，避免大批量重复拉取）
  ③ 各周期最大/默认根数配置表（供前端动态提示）
"""

import time
import requests
import pandas as pd
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Any, Optional

# ─── API 基础地址 ───────────────────────────────────────────────
FUTURES_BASE = "https://fapi.binance.com"
FNG_URL      = "https://api.alternative.me/fng/?limit=1"
TIMEOUT      = 12   # 请求超时（秒）；12s 适合国内网络环境

# ─── 批量拉取参数 ────────────────────────────────────────────────
# Binance 官方单次最多 1500，保留500缓冲，每批固定 1000 根
BINANCE_KLINE_BATCH_SIZE = 1000

# ─── 各周期 K线根数配置（default=推荐默认，max=支持上限）────────
INTERVAL_LIMIT_CONFIG: Dict[str, Dict[str, int]] = {
    # 日线/周线：单根跨度大，需要更多根覆盖足够历史深度
    "1d":  {"default": 5000, "max": 10000},
    "3d":  {"default": 2000, "max": 5000},
    "1w":  {"default": 1000, "max": 3000},
    # 多小时线
    "12h": {"default": 2000, "max": 5000},
    "6h":  {"default": 2000, "max": 5000},
    "4h":  {"default": 2000, "max": 5000},
    "2h":  {"default": 2000, "max": 5000},
    "1h":  {"default": 2000, "max": 5000},
    # 分钟线：数据量大，默认量相对保守
    "30m": {"default": 1500, "max": 5000},
    "15m": {"default": 1000, "max": 3000},
    "5m":  {"default": 500,  "max": 2000},
    "3m":  {"default": 500,  "max": 2000},
    "1m":  {"default": 300,  "max": 2000},
}
_DEFAULT_INTERVAL_CONFIG = {"default": 300, "max": 5000}

# ─── 历史 K线内存缓存 ────────────────────────────────────────────
# 仅对批量请求（limit > 1000）启用，避免重复多批次 API 调用
# key: "{symbol}:{interval}:{limit}" → (cached_at: float, df: DataFrame)
_KLINE_HIST_CACHE: Dict[str, tuple] = {}
HIST_CACHE_TTL = 300    # 大批量 K线缓存 5 分钟
_MAX_CACHE_ENTRIES = 30  # 最大缓存条目数（防内存无限增长）


def get_interval_limit_config(interval: str) -> Dict[str, int]:
    """
    返回指定周期的 K线获取数量配置，供前端动态提示使用。

    :return: {default: 推荐默认根数, max: 支持上限, batch_size: 单批请求上限}
    """
    cfg = INTERVAL_LIMIT_CONFIG.get(interval, _DEFAULT_INTERVAL_CONFIG)
    return {
        "default":    cfg["default"],
        "max":        cfg["max"],
        "batch_size": BINANCE_KLINE_BATCH_SIZE,
    }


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


def _parse_klines(data: list) -> pd.DataFrame:
    """将 Binance K线 API 原始列表解析为标准 OHLCV DataFrame"""
    if not data:
        return pd.DataFrame(
            columns=["datetime", "open", "high", "low", "close", "volume", "quote_volume"]
        )
    df = pd.DataFrame(data, columns=[
        "timestamp", "open", "high", "low", "close", "volume",
        "close_time", "quote_volume", "trades_count",
        "taker_buy_vol", "taker_buy_quote_vol", "ignore",
    ])
    for col in ["open", "high", "low", "close", "volume", "quote_volume"]:
        df[col] = df[col].astype(float)
    df["datetime"] = pd.to_datetime(df["timestamp"], unit="ms")
    return df[["datetime", "open", "high", "low", "close", "volume", "quote_volume"]]


def _ema_trend(close: pd.Series) -> str:
    """EMA20 vs EMA50 趋势判断（多空共用逻辑）"""
    e20 = close.ewm(span=20, adjust=False).mean().iloc[-1]
    e50 = close.ewm(span=50, adjust=False).mean().iloc[-1]
    return "bull 🐂" if e20 > e50 else "bear 🐻"


def _evict_cache_if_full():
    """超出最大条目数时，驱逐最旧的缓存条目"""
    if len(_KLINE_HIST_CACHE) >= _MAX_CACHE_ENTRIES:
        oldest_key = min(_KLINE_HIST_CACHE, key=lambda k: _KLINE_HIST_CACHE[k][0])
        del _KLINE_HIST_CACHE[oldest_key]


# ─── 核心 K线获取函数 ──────────────────────────────────────────────

def _fetch_klines_single(
    symbol:   str,
    interval: str,
    limit:    int,
    end_time: Optional[int] = None,
) -> pd.DataFrame:
    """
    单次 Binance K线请求（最多 BINANCE_KLINE_BATCH_SIZE 根）

    :param end_time: Unix 毫秒时间戳；传入则返回此时间之前的数据（用于分批翻页）
    """
    url    = f"{FUTURES_BASE}/fapi/v1/klines"
    params = {
        "symbol":   symbol.upper(),
        "interval": interval,
        "limit":    min(limit, BINANCE_KLINE_BATCH_SIZE),
    }
    if end_time is not None:
        params["endTime"] = end_time
    return _parse_klines(_get(url, params))


def _fetch_klines_batch(symbol: str, interval: str, limit: int) -> pd.DataFrame:
    """
    分批次向 Binance 获取 K线（支持超过 1000 根）

    翻页策略（向历史方向回溯）：
      ① 第一批：不带 endTime，获取最新 1000 根（按时间升序）
      ② 取第一批最早时间戳 - 1ms 作为下一批的 endTime
      ③ 循环直到累计数量 ≥ limit，或 API 返回为空（已到数据源头）
      ④ 拼接去重 → 升序排列 → 取尾部 limit 根

    :param limit: 目标根数（允许超过 1000）
    """
    all_batches: list[pd.DataFrame] = []
    end_time:    Optional[int]       = None
    remaining    = limit

    while remaining > 0:
        fetch_n  = min(remaining, BINANCE_KLINE_BATCH_SIZE)
        try:
            batch = _fetch_klines_single(symbol, interval, fetch_n, end_time)
        except Exception as exc:
            if all_batches:
                # 已有部分数据时，静默终止而不报错
                break
            raise exc

        if batch.empty:
            break

        all_batches.append(batch)
        remaining -= len(batch)

        # 以本批最旧时间戳 -1ms 作为下一批翻页终止时间
        end_time = int(batch["datetime"].iloc[0].timestamp() * 1000) - 1

        # 若 API 返回数不足请求量，说明已到历史尽头
        if len(batch) < fetch_n:
            break

    if not all_batches:
        return pd.DataFrame(
            columns=["datetime", "open", "high", "low", "close", "volume", "quote_volume"]
        )

    # 拼接 → 去重（datetime 为唯一键）→ 升序 → 取最新 limit 根
    df = (
        pd.concat(all_batches, ignore_index=True)
        .drop_duplicates(subset=["datetime"])
        .sort_values("datetime")
        .reset_index(drop=True)
    )
    return df.tail(limit).reset_index(drop=True)


def fetch_klines(
    symbol:   str,
    interval: str = "1h",
    limit:    int = 300,
) -> pd.DataFrame:
    """
    获取 Binance 永续合约 K线数据（OHLCV）

    :param symbol:   交易对，全大写，如 BTCUSDT / ETHUSDT
    :param interval: K线周期：1m/3m/5m/15m/30m/1h/2h/4h/6h/12h/1d
    :param limit:    K线根数；≤1000 单次请求，>1000 自动分批；超过当前周期上限时自动截断
    :return:         标准 OHLCV DataFrame，含 datetime/open/high/low/close/volume/quote_volume
    """
    # ── 自动截断到当前周期支持上限 ─────────────────────────────────
    cfg   = INTERVAL_LIMIT_CONFIG.get(interval, _DEFAULT_INTERVAL_CONFIG)
    limit = max(1, min(limit, cfg["max"]))

    if limit <= BINANCE_KLINE_BATCH_SIZE:
        # ── 小批量：单次请求，不使用历史缓存（由 server.py 层缓存全结果）
        return _fetch_klines_single(symbol.upper(), interval, limit)

    # ── 大批量：先检查历史缓存 ──────────────────────────────────────
    cache_key = f"{symbol.upper()}:{interval}:{limit}"
    now = time.time()
    if cache_key in _KLINE_HIST_CACHE:
        cached_at, df_cached = _KLINE_HIST_CACHE[cache_key]
        if now - cached_at < HIST_CACHE_TTL:
            return df_cached.copy()

    # ── 缓存未命中：分批拉取 ────────────────────────────────────────
    df = _fetch_klines_batch(symbol.upper(), interval, limit)

    # 写入缓存（先检查容量）
    _evict_cache_if_full()
    _KLINE_HIST_CACHE[cache_key] = (now, df.copy())

    return df


# ─── 其余行情数据函数（保持不变）────────────────────────────────────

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
        "volume":           float(data["volume"]),
        "quote_volume":     float(data["quoteVolume"]),
        "price_change_pct": float(data["priceChangePercent"]),
        "count":            int(data["count"]),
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

    K线数据支持超大批量（>1000根自动分批），详见 fetch_klines()。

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
