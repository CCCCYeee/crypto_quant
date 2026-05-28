# indicators/__init__.py
# ─────────────────────────────────────────────────────────────────
# 统一指标模块入口：所有指标均从 indicators.py 主文件导出
# 使用方式：
#   from indicators import calc_rsi, calc_macd, calc_all_indicators
#   from indicators.indicators import calc_atr   # 也可直接引用子模块
# ─────────────────────────────────────────────────────────────────

from .indicators import (
    # 趋势类
    calc_ma,
    calc_ema,
    calc_boll,
    calc_dmi,

    # 超买超卖类
    calc_rsi,
    calc_kdj,
    calc_cci,
    calc_wr,

    # 成交量类
    calc_vol,
    calc_obv,
    calc_vr,

    # 经典核心
    calc_macd,
    calc_sar,

    # 高阶量化
    calc_atr,
    calc_vwap,
    calc_mfi,

    # 一键全量
    calc_all_indicators,
)

__all__ = [
    "calc_ma", "calc_ema", "calc_boll", "calc_dmi",
    "calc_rsi", "calc_kdj", "calc_cci", "calc_wr",
    "calc_vol", "calc_obv", "calc_vr",
    "calc_macd", "calc_sar",
    "calc_atr", "calc_vwap", "calc_mfi",
    "calc_all_indicators",
]
