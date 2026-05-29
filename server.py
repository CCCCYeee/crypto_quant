"""
server.py — 加密货币量化分析系统 FastAPI 后端
=============================================
完全保留所有原有业务逻辑模块，仅替换 Streamlit 展示层为 FastAPI + 前端分离架构

运行方式：
  python server.py
  或: uvicorn server:app --host 0.0.0.0 --port 8080 --reload

访问地址：http://localhost:8080
"""

import asyncio
import json
import math
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# ── 导入全部原有业务逻辑模块（零修改）────────────────────────────
from data_fetcher          import (
    get_all_market_data, fetch_ticker_24h, fetch_klines,
    get_interval_limit_config, INTERVAL_LIMIT_CONFIG,
)
from indicators.indicators import calc_all_indicators
from support_resistance    import calc_sr_levels
from trading_plan          import calc_signal_score, generate_trading_plan, generate_grid_orders
from stochastic_models     import run_stochastic_analysis
from market_regime         import detect_market_regime, calc_kelly_position
from report                import generate_report

# ── 回测引擎（新增，解耦独立模块）────────────────────────────────
from backtest              import run_backtest, STRATEGIES as BT_STRATEGIES


# ════════════════════════════════════════════════════════════════
# 应用初始化
# ════════════════════════════════════════════════════════════════

app = FastAPI(title="加密货币量化分析系统", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# 计算密集型任务线程池（最多4个并发分析）
_executor = ThreadPoolExecutor(max_workers=4)

# 简单内存缓存：key → (timestamp, (raw, df))
_cache: Dict[str, tuple] = {}
CACHE_TTL = 30  # 秒

SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT",
    "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT",
    "LINKUSDT", "DOTUSDT", "MATICUSDT", "UNIUSDT",
]


# ════════════════════════════════════════════════════════════════
# 数据序列化工具
# ════════════════════════════════════════════════════════════════

def _clean(obj: Any) -> Any:
    """
    递归清洗数据，确保完全 JSON 安全：
      float NaN / Inf → None
      numpy 标量     → Python 原生类型
      pd.Timestamp   → ISO 字符串
    """
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        v = float(obj)
        return None if (math.isnan(v) or math.isinf(v)) else v
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        return _clean(obj.tolist())
    if isinstance(obj, pd.Timestamp):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    return obj


def _row_ts(row) -> int:
    """提取行时间戳（Unix秒）"""
    ts = row["datetime"]
    if hasattr(ts, "timestamp"):
        return int(ts.timestamp())
    return int(ts)


def _series_to_lwc(df: pd.DataFrame, col: str) -> List[Dict]:
    """
    将 DataFrame 列转为 lightweight-charts 折线格式
    [{time: unix_sec, value: float}, ...]，自动过滤 NaN/Inf
    """
    result = []
    for _, row in df.iterrows():
        val = row.get(col)
        if val is None or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
            continue
        try:
            v = float(val)
            if not (math.isnan(v) or math.isinf(v)):
                result.append({"time": _row_ts(row), "value": v})
        except (TypeError, ValueError):
            pass
    return result


def _build_chart_payload(df: pd.DataFrame) -> Dict:
    """
    构建前端图表所需的全量数据载荷：
      klines  — 蜡烛数据（OHLCV）
      volume  — 带颜色的成交量
      ma5/20/60, ema12/26/50 — 均线
      boll_up/mid/down       — 布林带
      vwap                   — VWAP
      macd_dif/dea/hist      — MACD
      rsi                    — RSI
      kdj_k/d                — KDJ
    """
    klines, volume = [], []
    close_arr = df["close"].values
    open_arr  = df["open"].values

    for i, (_, row) in enumerate(df.iterrows()):
        t = _row_ts(row)
        klines.append({
            "time":   t,
            "open":   float(row["open"]),
            "high":   float(row["high"]),
            "low":    float(row["low"]),
            "close":  float(row["close"]),
        })
        is_up = close_arr[i] >= open_arr[i]
        volume.append({
            "time":  t,
            "value": float(row["volume"]),
            "color": "rgba(38,166,154,0.55)" if is_up else "rgba(239,83,80,0.55)",
        })

    # MACD HIST 需要颜色
    macd_hist = []
    for _, row in df.iterrows():
        h = row.get("MACD_HIST")
        if h is None or (isinstance(h, float) and (math.isnan(h) or math.isinf(h))):
            continue
        h = float(h)
        if not (math.isnan(h) or math.isinf(h)):
            macd_hist.append({
                "time":  _row_ts(row),
                "value": h,
                "color": "#26a69a" if h >= 0 else "#ef5350",
            })

    return {
        "klines":    klines,
        "volume":    volume,
        "ma5":       _series_to_lwc(df, "MA5"),
        "ma20":      _series_to_lwc(df, "MA20"),
        "ma60":      _series_to_lwc(df, "MA60"),
        "ema12":     _series_to_lwc(df, "EMA12"),
        "ema26":     _series_to_lwc(df, "EMA26"),
        "ema50":     _series_to_lwc(df, "EMA50"),
        "boll_up":   _series_to_lwc(df, "BOLL_UP"),
        "boll_mid":  _series_to_lwc(df, "BOLL_MID"),
        "boll_down": _series_to_lwc(df, "BOLL_DOWN"),
        "vwap":      _series_to_lwc(df, "VWAP"),
        "macd_dif":  _series_to_lwc(df, "MACD_DIF"),
        "macd_dea":  _series_to_lwc(df, "MACD_DEA"),
        "macd_hist": macd_hist,
        "rsi":       _series_to_lwc(df, "RSI"),
        "kdj_k":     _series_to_lwc(df, "KDJ_K"),
        "kdj_d":     _series_to_lwc(df, "KDJ_D"),
    }


def _grid_to_records(gdf: pd.DataFrame) -> List[Dict]:
    """网格 DataFrame → 前端可用的 records，重命名中文键"""
    if gdf is None or gdf.empty:
        return []
    rename = {
        "#": "idx", "入场价": "entry", "止损价": "sl",
        "数量": "qty", "保证金": "margin", "盈亏平衡": "breakeven",
        "止损%": "sl_pct", "止盈目标": "tp", "风险提示": "warn",
    }
    return gdf.rename(columns=rename).to_dict("records")


# ════════════════════════════════════════════════════════════════
# 核心分析流水线（同步，在线程池运行，不阻塞事件循环）
# ════════════════════════════════════════════════════════════════

def _run_analysis_sync(
    symbol:      str,
    interval:    str,
    total_funds: float,
    leverage:    float,
    risk_pct:    float,
    limit:       int,
) -> Dict:
    """
    完整分析流水线（与原 app.py run_full_analysis 逻辑一致）：
    获取数据 → 计算指标 → 支撑压力 → 信号评分 →
    交易计划 → 网格 → 随机模型 → 行情识别 → Kelly仓位 → 报告
    """
    # ── 带TTL缓存的数据获取 ────────────────────────────────────
    cache_key = f"{symbol.upper()}:{interval}:{limit}"
    now = time.time()

    if cache_key in _cache:
        cached_ts, (raw, df) = _cache[cache_key]
        if now - cached_ts >= CACHE_TTL:
            raw = get_all_market_data(symbol.upper(), interval, limit)
            df  = calc_all_indicators(raw["klines"].copy())
            _cache[cache_key] = (now, (raw, df))
    else:
        raw = get_all_market_data(symbol.upper(), interval, limit)
        df  = calc_all_indicators(raw["klines"].copy())
        _cache[cache_key] = (now, (raw, df))

    last_price = float(df["close"].iloc[-1])

    # ── 业务逻辑（全部原模块，零修改）────────────────────────
    sr         = calc_sr_levels(df, last_price, n_levels=4)
    signals    = calc_signal_score(df, ls_ratio=raw["ls_ratio"])
    plan       = generate_trading_plan(
        current_price=last_price, sr_levels=sr,
        total_funds=total_funds, leverage=leverage, risk_pct=risk_pct,
    )
    atr        = sr["atr"]
    grid_long  = generate_grid_orders(plan, "long",  3, total_funds * 0.3, leverage, atr)
    grid_short = generate_grid_orders(plan, "short", 3, total_funds * 0.3, leverage, atr)

    stoch  = run_stochastic_analysis(df, interval)
    regime = detect_market_regime(df, stoch)
    kelly  = calc_kelly_position(
        regime, signals, plan, total_funds, stoch, max_risk_pct=risk_pct
    )

    report_txt = generate_report(
        symbol=symbol, interval=interval,
        ticker=raw["ticker"], signal_info=signals,
        sr_levels=sr, trading_plan=plan,
        fng=raw["fng"], funding=raw["funding"],
        ls_ratio=raw["ls_ratio"], df=df,
        btc_trend=raw.get("btc_trend", "N/A"),
        stoch_result=stoch, regime_result=regime, kelly_result=kelly,
    )

    # ── 构建响应载荷 ──────────────────────────────────────────
    return _clean({
        "chart":      _build_chart_payload(df),
        "ticker":     raw["ticker"],
        "fng":        raw["fng"],
        "funding":    raw["funding"],
        "ls_ratio":   raw["ls_ratio"],
        "oi_usd":     raw.get("oi_usd", 0),
        "btc_trend":  raw.get("btc_trend", "N/A"),
        "sr":         sr,
        "signals":    signals,
        "plan":       plan,
        "grid_long":  _grid_to_records(grid_long),
        "grid_short": _grid_to_records(grid_short),
        "stoch":      stoch,
        "regime":     regime,
        "kelly":      kelly,
        "report":     report_txt,
        "symbol":     symbol.upper(),
        "interval":   interval,
        "last_price": last_price,
        "timestamp":  datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })


# ════════════════════════════════════════════════════════════════
# REST 路由
# ════════════════════════════════════════════════════════════════

@app.get("/")
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


class AnalyzeRequest(BaseModel):
    symbol:      str   = Field("BTCUSDT", description="交易对，如 BTCUSDT")
    interval:    str   = Field("1h",      description="K线周期")
    total_funds: float = Field(10000.0,   description="总资金 USDT")
    leverage:    float = Field(5.0,       description="杠杆倍数")
    risk_pct:    float = Field(0.02,      description="单次风险比例（小数）")
    limit:       int   = Field(300,       description="K线根数")


@app.post("/api/analyze")
async def api_analyze(req: AnalyzeRequest):
    """
    执行完整量化分析并返回前端所需全量数据
    计算在线程池中异步执行，不阻塞事件循环
    """
    loop = asyncio.get_event_loop()
    try:
        data = await loop.run_in_executor(
            _executor,
            _run_analysis_sync,
            req.symbol, req.interval, req.total_funds,
            req.leverage, req.risk_pct, req.limit,
        )
        return JSONResponse(content={"ok": True, "data": data})
    except ConnectionError as e:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "error": f"网络连接失败：{e}"},
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": str(e), "trace": traceback.format_exc()},
        )


@app.get("/api/price/{symbol}")
async def api_price(symbol: str):
    """获取单品种当前价格（供 WebSocket 降级轮询使用）"""
    loop = asyncio.get_event_loop()
    try:
        ticker = await loop.run_in_executor(
            _executor, fetch_ticker_24h, symbol.upper()
        )
        return {"ok": True, "price": ticker["price"], "change_pct": ticker["price_change_pct"]}
    except Exception as e:
        return JSONResponse(status_code=500, content={"ok": False, "error": str(e)})


@app.get("/api/symbols")
async def api_symbols():
    return {"symbols": SYMBOLS}


@app.get("/api/klines/config")
async def api_klines_config(interval: str = "1h"):
    """
    获取指定周期的 K线数量配置：
      default    — 推荐默认根数（可作为前端初始值）
      max        — 该周期支持的最大根数（服务端会自动截断超出值）
      batch_size — 单次 API 请求上限（1000）
    前端可在周期切换时调用此接口，动态调整输入框的上限提示。
    """
    return get_interval_limit_config(interval)


# ════════════════════════════════════════════════════════════════
# 回测 API（新增，不影响任何现有路由）
# ════════════════════════════════════════════════════════════════

@app.get("/api/backtest/strategies")
async def api_backtest_strategies():
    """获取可用回测策略列表（供前端下拉）"""
    return {"strategies": BT_STRATEGIES}


class BacktestRequest(BaseModel):
    symbol:          str   = Field("BTCUSDT",          description="交易对")
    interval:        str   = Field("1h",               description="K线周期")
    limit:           int   = Field(300,                description="回测K线根数")
    initial_capital: float = Field(10_000.0,           description="初始本金 USDT")
    leverage:        float = Field(5.0,                description="杠杆倍数")
    risk_pct:        float = Field(0.02,               description="单次风险比例（小数）")
    long_threshold:  int   = Field(6,                  description="多头触发评分阈值（1~14）")
    short_threshold: int   = Field(6,                  description="空头触发评分阈值（1~14）")
    atr_sl_mult:     float = Field(1.5,                description="止损 ATR 倍数")
    atr_tp_mult:     float = Field(2.5,                description="止盈 ATR 倍数")
    warmup:          int   = Field(60,                 description="指标预热根数")
    strategy:        str   = Field("signal_resonance", description="策略名称")


def _run_backtest_sync(req: BacktestRequest) -> Dict:
    """
    在线程池中同步执行回测，不阻塞事件循环。
    步骤：① 拉取历史K线（支持分批大批量）→ ② 计算全量指标 → ③ 运行回测引擎 → ④ 清洗结果
    """
    # 自动截断超出当前周期上限的 limit（fetch_klines 内部也会截断，此处仅做日志提示）
    from data_fetcher import INTERVAL_LIMIT_CONFIG
    cfg        = INTERVAL_LIMIT_CONFIG.get(req.interval, {"max": 5000})
    actual_lim = min(req.limit, cfg["max"])
    if actual_lim < req.limit:
        import logging
        logging.getLogger(__name__).warning(
            f"[回测] 请求limit={req.limit}超过{req.interval}周期上限{cfg['max']}，已自动截断"
        )

    raw_df = fetch_klines(req.symbol.upper(), req.interval, actual_lim)
    df     = calc_all_indicators(raw_df.copy())

    result = run_backtest(
        df               = df,
        initial_capital  = req.initial_capital,
        leverage         = req.leverage,
        risk_pct         = req.risk_pct,
        long_threshold   = req.long_threshold,
        short_threshold  = req.short_threshold,
        atr_sl_mult      = req.atr_sl_mult,
        atr_tp_mult      = req.atr_tp_mult,
        warmup           = req.warmup,
        strategy         = req.strategy,
    )
    return _clean(result)


@app.post("/api/backtest")
async def api_backtest(req: BacktestRequest):
    """
    执行历史回测，返回：资金曲线、交易标记、统计指标、逐步日志。
    计算在线程池中异步执行，不阻塞主事件循环。
    """
    loop = asyncio.get_event_loop()
    try:
        data = await loop.run_in_executor(_executor, _run_backtest_sync, req)
        return JSONResponse(content={"ok": True, "data": data})
    except ConnectionError as e:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "error": f"网络连接失败：{e}"},
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": str(e), "trace": traceback.format_exc()},
        )


# ════════════════════════════════════════════════════════════════
# WebSocket — 实时价格流与入场点位监控
# ════════════════════════════════════════════════════════════════

class _WsSession:
    """单个 WebSocket 客户端会话状态"""
    def __init__(self, ws: WebSocket):
        self.ws     = ws
        self.symbol = "BTCUSDT"
        self.active = True
        # 注册的价格提醒：[{direction, lo, hi, label, triggered}]
        self.alerts: List[Dict] = []


async def _price_broadcast(session: _WsSession):
    """
    后台协程：每5秒获取一次当前价格，推送给客户端。
    同时检测价格是否进入已注册的入场区间，触发提醒。
    """
    loop = asyncio.get_event_loop()
    while session.active:
        try:
            ticker = await loop.run_in_executor(
                _executor, fetch_ticker_24h, session.symbol
            )
            price = ticker["price"]
            chg   = ticker["price_change_pct"]

            # 检查入场提醒
            triggered = []
            for alert in session.alerts:
                if not alert["triggered"] and alert["lo"] <= price <= alert["hi"]:
                    alert["triggered"] = True
                    triggered.append({
                        "direction": alert["direction"],
                        "label":     alert["label"],
                        "lo":        alert["lo"],
                        "hi":        alert["hi"],
                        "price":     price,
                    })

            await session.ws.send_json({
                "type":       "price",
                "symbol":     session.symbol,
                "price":      price,
                "change_pct": chg,
                "triggered":  triggered,
            })
        except Exception:
            pass
        await asyncio.sleep(5)


@app.websocket("/ws/monitor")
async def ws_monitor(websocket: WebSocket):
    """
    WebSocket 端点：
      客户端消息协议：
        {"cmd":"set_symbol", "symbol":"ETHUSDT"}
        {"cmd":"add_alert",  "direction":"long", "lo":99000, "hi":100500, "label":"多头入场区"}
        {"cmd":"clear_alerts"}
      服务端推送：
        {"type":"price", "symbol":"...", "price":..., "change_pct":..., "triggered":[...]}
    """
    await websocket.accept()
    session = _WsSession(websocket)

    # 启动后台价格推送协程
    price_task = asyncio.create_task(_price_broadcast(session))

    try:
        while True:
            raw_msg = await websocket.receive_text()
            msg = json.loads(raw_msg)
            cmd = msg.get("cmd", "")

            if cmd == "set_symbol":
                session.symbol = msg.get("symbol", "BTCUSDT").upper()
                # 切换品种后重置触发状态（价格区间未必适用于新品种）
                for a in session.alerts:
                    a["triggered"] = False

            elif cmd == "add_alert":
                session.alerts.append({
                    "direction": msg.get("direction", "long"),
                    "lo":        float(msg.get("lo", 0)),
                    "hi":        float(msg.get("hi", 1e15)),
                    "label":     msg.get("label", "入场区间提醒"),
                    "triggered": False,
                })

            elif cmd == "clear_alerts":
                session.alerts.clear()

    except WebSocketDisconnect:
        pass
    finally:
        session.active = False
        price_task.cancel()


# ════════════════════════════════════════════════════════════════
# 直接运行入口
# ════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import sys, io
    # 强制 stdout/stderr 使用 UTF-8，避免 Windows GBK 控制台 emoji 编码报错
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    sep = "=" * 55
    print(sep)
    print("  [QS] Crypto Quant System v2.0")
    print("  FastAPI + lightweight-charts")
    print(sep)
    print("  URL  : http://localhost:8080")
    print("  Docs : http://localhost:8080/docs")
    print(sep)
    uvicorn.run("server:app", host="0.0.0.0", port=8080, reload=False, log_level="info")
