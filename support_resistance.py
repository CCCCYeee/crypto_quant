"""
support_resistance.py — 加密货币专用支撑/压力位识别模块
=========================================================
算法分层：
  Layer 1  摆动高低点（Swing High/Low）
           → 最核心的支撑/压力位来源，基于左右多根K线确认
  Layer 2  成交量聚集区（简化版 Volume Profile）
           → 大成交量聚集的价格区域是强支撑/压力
  Layer 3  VWAP 动态参考线
           → 机构均价基准，多头确认点
  Layer 4  布林带上下轨
           → 统计意义上的超买超卖边界

加密货币专属优化说明：
  ① swing_left=5, swing_right=3：比传统 2/2 更严格，过滤高频插针
  ② ATR 合并阈值 0.3x：加密货币波动大，太窄的价位意义不大
  ③ 价位间距 0.5x ATR：同向价位过近则合并，保留最有意义的位置
"""

import numpy as np
import pandas as pd
from typing import List, Dict, Tuple


# ─── 内部工具函数 ─────────────────────────────────────────────────

def _find_swing_points(
    df:    pd.DataFrame,
    left:  int = 5,
    right: int = 3,
) -> Tuple[List[float], List[float]]:
    """
    寻找摆动高低点（Pivot High / Pivot Low）

    参数说明（加密货币优化版）：
      left=5:  左侧需要连续 5 根 K 线的 high 均低于当前 high 才确认高点
               → 避免连续小阳/小阴的插针被误识别
      right=3: 右侧需 3 根确认（比 left 小，牺牲少量准确性换取及时性）

    注意：插针问题
      加密货币常见 2-3 根 K 线的短暂插针，left=2 会将插针顶部识别为压力位
      left=5 要求插针之后价格必须继续创新高至少 5 根 K 线才算有效高点
    """
    highs = df["high"].values
    lows  = df["low"].values
    n     = len(df)

    pivot_highs: List[float] = []
    pivot_lows:  List[float] = []

    for i in range(left, n - right):
        if (all(highs[i] >= highs[i - j] for j in range(1, left + 1)) and
                all(highs[i] >= highs[i + j] for j in range(1, right + 1))):
            pivot_highs.append(float(highs[i]))

        if (all(lows[i] <= lows[i - j] for j in range(1, left + 1)) and
                all(lows[i] <= lows[i + j] for j in range(1, right + 1))):
            pivot_lows.append(float(lows[i]))

    return pivot_highs, pivot_lows


def _volume_cluster_levels(df: pd.DataFrame, top_n: int = 4) -> List[float]:
    """
    简化版 Volume Profile：找出成交量最密集的价格区域

    将价格区间等分为 30 个桶，计算每个桶的累积成交量
    返回成交量最大的 top_n 个桶的中心价位

    原理：机构大单习惯在高成交量价位建仓/减仓，这些价位后续会形成强支撑/压力
    """
    price_min = float(df["low"].min())
    price_max = float(df["high"].max())
    if price_max <= price_min:
        return []

    n_bins   = 30
    bin_size = (price_max - price_min) / n_bins
    bins     = np.linspace(price_min, price_max, n_bins + 1)
    bin_vol  = np.zeros(n_bins)
    bin_ctr  = (bins[:-1] + bins[1:]) / 2

    lows    = df["low"].values
    highs   = df["high"].values
    volumes = df["volume"].values

    lo_idx = np.clip(((lows  - price_min) / bin_size).astype(int), 0, n_bins - 1)
    hi_idx = np.clip(((highs - price_min) / bin_size).astype(int), 0, n_bins - 1)
    spans  = np.maximum(hi_idx - lo_idx + 1, 1).astype(float)

    for i in range(len(lows)):
        np.add.at(bin_vol, np.arange(lo_idx[i], hi_idx[i] + 1), volumes[i] / spans[i])

    top_idx = np.argsort(bin_vol)[-top_n:]
    return bin_ctr[top_idx].tolist()


def _merge_close_levels(
    levels:       List[float],
    atr:          float,
    min_atr_mult: float = 0.3,
) -> List[float]:
    """
    合并距离过近的价位（ATR 为最小间距尺子）

    两个价位的间距 < min_atr_mult × ATR 时视为同一区域，取均值合并。
    防止相近价位把仓位计算分裂成多个近似入场点，保留最有意义的代表位置。
    """
    if not levels or atr <= 0:
        return list(levels)

    sorted_l = sorted(levels)
    min_dist = atr * min_atr_mult

    merged: List[float] = []
    cluster = [sorted_l[0]]

    for lv in sorted_l[1:]:
        if lv - cluster[-1] <= min_dist:
            cluster.append(lv)
        else:
            merged.append(float(np.mean(cluster)))
            cluster = [lv]
    merged.append(float(np.mean(cluster)))

    return merged


# ─── 主函数 ───────────────────────────────────────────────────────

def calc_sr_levels(
    df:            pd.DataFrame,
    current_price: float,
    n_levels:      int = 4,
    swing_left:    int = 5,
    swing_right:   int = 3,
) -> Dict:
    """
    完整支撑/压力位计算（主入口）

    计算步骤：
      1. 获取 ATR、VWAP（优先复用 calc_all_indicators 已算好的列，避免重复计算）
      2. 寻找摆动高低点 → 最重要的支撑/压力候选
      3. 计算成交量聚集价位 → 最近 100 根 K 线
      4. 加入 VWAP、布林带上下轨 → 动态参考
      5. ATR 合并相邻价位 → 去重
      6. 按当前价格分类：低于 → 支撑，高于 → 压力
      7. 各方向再次合并 + 限制数量

    :param df:             OHLCV DataFrame（建议 ≥ 200 根 K 线以上）
    :param current_price:  当前价格（用于分类支撑/压力）
    :param n_levels:       返回几个支撑位/压力位
    :return: {
        supports:           支撑位列表（从近到远）
        resistances:        压力位列表（从近到远）
        nearest_support:    最近支撑位
        nearest_resistance: 最近压力位
        vwap:               VWAP 当前值
        boll_up:            布林带上轨
        boll_down:          布林带下轨
        atr:                ATR 值（用于止损计算）
    }
    """
    close = df["close"].astype(float)
    high  = df["high"].astype(float)
    low   = df["low"].astype(float)

    # ── Step 1: ATR — 优先复用 calc_all_indicators 的计算结果 ──
    if "ATR" in df.columns and pd.notna(df["ATR"].iloc[-1]):
        atr = float(df["ATR"].iloc[-1])
    else:
        prev_c = close.shift(1)
        tr = pd.concat([
            high - low,
            (high - prev_c).abs(),
            (low  - prev_c).abs()
        ], axis=1).max(axis=1)
        atr = float(tr.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1])

    # ── Step 2: VWAP — 优先复用 calc_all_indicators 的计算结果 ──
    if "VWAP" in df.columns and pd.notna(df["VWAP"].iloc[-1]):
        vwap_curr = float(df["VWAP"].iloc[-1])
    else:
        tp        = (high + low + close) / 3
        vwap_curr = float(
            (tp * df["volume"]).cumsum().iloc[-1] /
            (df["volume"].cumsum().iloc[-1] + 1e-10)
        )

    # ── Step 3: 布林带（20期，2σ）────────────────────────────
    mid       = float(close.rolling(20).mean().iloc[-1])
    std       = float(close.rolling(20).std().iloc[-1])
    boll_up   = mid + 2 * std
    boll_down = mid - 2 * std

    # ── Step 4: 摆动高低点（最近 30 个）──────────────────────
    pivot_h, pivot_l = _find_swing_points(df, swing_left, swing_right)
    recent_ph = pivot_h[-30:] if len(pivot_h) > 30 else pivot_h
    recent_pl = pivot_l[-30:] if len(pivot_l) > 30 else pivot_l

    # ── Step 5: 成交量聚集价位（最近 100 根）────────────────
    recent_df  = df.tail(min(100, len(df))).copy()
    vol_levels = _volume_cluster_levels(recent_df, top_n=4)

    # ── Step 6: 汇总候选价位 ─────────────────────────────────
    candidates = (
        recent_ph + recent_pl
        + vol_levels
        + [vwap_curr, boll_up, boll_down]
    )

    # ── Step 7: ATR 初次合并 ─────────────────────────────────
    candidates = _merge_close_levels(candidates, atr, 0.3)

    # ── Step 8: 分类 ─────────────────────────────────────────
    eps         = current_price * 0.0005     # 0.05% 缓冲，避免当前价误判
    supports    = sorted(
        [l for l in candidates if l < current_price - eps], reverse=True
    )
    resistances = sorted(
        [l for l in candidates if l > current_price + eps]
    )

    # ── Step 9: 同向再合并 + 数量限制 ───────────────────────
    supports    = list(reversed(
        _merge_close_levels(list(reversed(supports)), atr, 0.5)
    ))[:n_levels]
    resistances = _merge_close_levels(resistances, atr, 0.5)[:n_levels]

    # ── Step 10: 兜底（找不到价位时用 ATR 估算）──────────────
    nearest_s = supports[0]    if supports    else round(current_price - atr * 3, 4)
    nearest_r = resistances[0] if resistances else round(current_price + atr * 3, 4)

    return {
        "supports":           [round(l, 4) for l in supports],
        "resistances":        [round(l, 4) for l in resistances],
        "nearest_support":    round(nearest_s,   4),
        "nearest_resistance": round(nearest_r,   4),
        "vwap":               round(vwap_curr,   4),
        "boll_up":            round(boll_up,     4),
        "boll_down":          round(boll_down,   4),
        "atr":                round(atr,         4),
    }
