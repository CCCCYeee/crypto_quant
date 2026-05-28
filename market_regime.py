"""
market_regime.py — 市场行情智能识别 + 凯利公式动态仓位管理
============================================================
行情分类（三档）：
  趋势行情    — 方向性强，可顺势重仓
  震荡整理    — 双向噪音大，轻仓网格交易为主
  黑天鹅跳跃  — 极端非线性行情，严格控仓

识别指标体系：
  Hurst 指数     — H > 0.55 趋势, H < 0.48 震荡（随机微分方程实证分类）
  ADX（已计算）  — > 25 趋势确认, < 18 方向性弱
  GARCH vol_ratio — 条件波动 / 无条件波动 > 2.5 → 异常高波动
  Merton 跳跃    — 近30根K线跳跃 ≥ 3 → 进入黑天鹅模式

凯利公式（Kelly Criterion）：
  最优分数 f* = argmax E[ln(W)] = (p·b - q)/b（离散版，Thorp 1962）
  连续时间 GBM 版本（Merton 1969）：
    f* = (μ - r) / σ²  其中 μ 为价格漂移率，r=0（加密货币无基准利率）
  最终: f_adj = f_combined × 行情系数
    趋势行情    × 1.00（满仓可行）
    震荡整理    × 0.60（降低噪音影响）
    黑天鹅跳跃  × 0.25（极度保守）
    混合行情    × 0.80

实践修正：半Kelly（f_half = f*/2）
  理论最优Kelly假设精确概率，实际概率估计存在误差，
  半Kelly在保持70%增长率的同时大幅降低破产风险（Thorp建议）
"""

import numpy as np
import pandas as pd
from typing import Dict


# ════════════════════════════════════════════════════════════════════
# 行情识别
# ════════════════════════════════════════════════════════════════════

# 行情类型常量（供外部引用）
REGIME_TREND      = "趋势行情"
REGIME_OSCILLATE  = "震荡整理"
REGIME_JUMP       = "黑天鹅跳跃"
REGIME_MIXED      = "混合行情"

# 各行情对应的Kelly折扣系数
_REGIME_KELLY_FACTOR: Dict[str, float] = {
    REGIME_TREND:     1.00,
    REGIME_MIXED:     0.80,
    REGIME_OSCILLATE: 0.60,
    REGIME_JUMP:      0.25,
}

# 各行情对应的最大风险上限（占总资金比例），防止Kelly过度集中
_REGIME_MAX_RISK: Dict[str, float] = {
    REGIME_TREND:     0.05,   # 最多5%
    REGIME_MIXED:     0.04,
    REGIME_OSCILLATE: 0.03,
    REGIME_JUMP:      0.015,  # 黑天鹅期最多1.5%
}


def detect_market_regime(
    df:           pd.DataFrame,
    stoch_result: Dict,
) -> Dict:
    """
    综合识别当前市场行情类别

    四维联合判定：
      ① Hurst 指数（随机游走偏离方向）
      ② ADX（趋势强度）
      ③ GARCH 波动率比率（异常波动）
      ④ Merton 近期跳跃计数（尾部事件频率）

    :param df:           包含 DMI_ADX 列的技术指标 DataFrame
    :param stoch_result: run_stochastic_analysis() 的返回值
    :return: {
        regime:       行情类型字符串
        hurst:        Hurst指数
        adx:          ADX值
        vol_ratio:    GARCH波动率比
        jump_count:   近30K线跳跃次数
        kelly_factor: 凯利折扣系数
        max_risk:     该行情最大风险比例
        description:  人工智能友好文字描述
        color:        UI颜色代码
        icon:         UI图标
    }
    """
    hurst      = stoch_result.get("hurst", 0.5)
    garch      = stoch_result.get("garch", {})
    merton     = stoch_result.get("merton", {})

    vol_ratio  = float(garch.get("vol_ratio", 1.0))
    jump_cnt   = int(merton.get("recent_jump_count", 0))

    # ADX 从已计算指标列读取
    adx = 20.0   # 默认值
    if "DMI_ADX" in df.columns:
        adx_val = df["DMI_ADX"].dropna()
        if not adx_val.empty:
            adx = float(adx_val.iloc[-1])

    # ── 分类决策树 ─────────────────────────────────────────────
    # 优先级：黑天鹅 > 趋势 > 震荡 > 混合

    if vol_ratio >= 2.5 or jump_cnt >= 3:
        # 极端波动或连续跳跃 → 黑天鹅行情
        regime = REGIME_JUMP

    elif hurst > 0.55 and adx > 22:
        # Hurst高（趋势持续）+ ADX确认强趋势 → 趋势行情
        regime = REGIME_TREND

    elif hurst < 0.48 or adx < 18:
        # Hurst低（均值回归）或方向性弱 → 震荡整理
        regime = REGIME_OSCILLATE

    else:
        # 中间状态，混合行情
        regime = REGIME_MIXED

    # ── 行情描述 ──────────────────────────────────────────────
    descriptions = {
        REGIME_TREND:     (
            f"趋势行情确认（H={hurst:.2f}↑, ADX={adx:.0f}↑）。"
            f"方向性强，顺势交易效率高，可适度重仓。"
        ),
        REGIME_OSCILLATE: (
            f"震荡整理行情（H={hurst:.2f}↓, ADX={adx:.0f}↓）。"
            f"双向噪音大，推荐网格交易、轻仓博弈支撑压力。"
        ),
        REGIME_JUMP:      (
            f"⚠️ 黑天鹅跳跃行情（GARCH波动倍率={vol_ratio:.1f}x, "
            f"近30根K线跳跃{jump_cnt}次）。"
            f"非线性风险极高，建议极度保守，可空仓观望。"
        ),
        REGIME_MIXED:     (
            f"混合行情（H={hurst:.2f}, ADX={adx:.0f}）。"
            f"趋势信号模糊，建议半仓待确认，等候明确共振。"
        ),
    }

    colors = {
        REGIME_TREND:     "#4caf50",
        REGIME_OSCILLATE: "#2196f3",
        REGIME_JUMP:      "#ef5350",
        REGIME_MIXED:     "#ff9800",
    }

    icons = {
        REGIME_TREND:     "🟢",
        REGIME_OSCILLATE: "🔵",
        REGIME_JUMP:      "🔴",
        REGIME_MIXED:     "🟡",
    }

    return {
        "regime":       regime,
        "hurst":        round(hurst,     3),
        "adx":          round(adx,       1),
        "vol_ratio":    round(vol_ratio, 3),
        "jump_count":   jump_cnt,
        "kelly_factor": _REGIME_KELLY_FACTOR[regime],
        "max_risk":     _REGIME_MAX_RISK[regime],
        "description":  descriptions[regime],
        "color":        colors[regime],
        "icon":         icons[regime],
    }


# ════════════════════════════════════════════════════════════════════
# 凯利公式仓位计算
# ════════════════════════════════════════════════════════════════════

def calc_kelly_position(
    regime:      Dict,
    signals:     Dict,
    trading_plan: Dict,
    total_funds:  float,
    stoch_result: Dict,
    max_risk_pct: float = 0.05,   # 用户设定的风控上限
) -> Dict:
    """
    凯利公式动态仓位建议

    两套Kelly并行计算，取加权均值：

    A. GBM连续时间Kelly（Merton 1969）：
       f_GBM = α / σ²
       其中 α = 每K线Itô漂移, σ = 每K线波动率
       理论依据：最大化对数财富期望值 E[ln W(T)]

    B. 离散Kelly（Thorp 1962）：
       f_disc = (p·b - (1-p)) / b
       其中 p = 信号方向的胜率估计（从信号评分归一化），
            b = 交易计划的盈亏比（rr_ratio）

    胜率估计：
      dominant 方向的信号分比例作为先验胜率
      再根据OU偏离度调整（价格低估 → 多头胜率+）

    最终仓位：
      f_raw = (0.5×f_GBM + 0.5×f_disc)    # 均衡两模型
      f_half = f_raw / 2                    # 半Kelly保守修正
      f_adj  = f_half × regime_factor       # 行情系数调整
      f_final = min(f_adj, max_risk_pct)    # 风控上限截断

    输出：
      recommended_risk_pct   建议风险比例（%）
      recommended_risk_usd   建议风险金额（USDT）
      kelly_raw              原始Kelly分数（参考）
    """
    gbm       = stoch_result.get("gbm", {})
    ou        = stoch_result.get("ou", {})

    alpha     = gbm.get("alpha_hat", 0.0)
    sigma     = gbm.get("sigma_hat", 0.01)

    # ── A. GBM Kelly ─────────────────────────────────────────
    # f* = α/σ² （连续时间最优风险暴露）
    # 截断至[-0.5, 0.5]防止极端值
    f_gbm = float(np.clip(alpha / max(sigma ** 2, 1e-10), -0.5, 0.5))
    f_gbm = max(f_gbm, 0.0)  # 仅考虑正方向（与信号对齐）

    # ── B. 离散Kelly ─────────────────────────────────────────
    long_score  = signals.get("long_score",  0)
    short_score = signals.get("short_score", 0)
    dominant    = signals.get("dominant", "中性")
    total_sig   = long_score + short_score

    if total_sig <= 0:
        f_disc = 0.0
    else:
        if dominant == "多":
            p_win = long_score / total_sig
            rr    = float(trading_plan.get("long", {}).get("rr_ratio", 1.5))
        elif dominant == "空":
            p_win = short_score / total_sig
            rr    = float(trading_plan.get("short", {}).get("rr_ratio", 1.5))
        else:
            p_win = 0.5
            rr    = 1.5

        # OU偏离度修正（低估 → 多头胜率上调，高估 → 空头胜率上调）
        zscore = ou.get("zscore", 0.0)
        if dominant == "多":
            # 低估区域多头胜率微调（最多±5%）
            p_adj = float(np.clip(p_win - zscore * 0.02, 0.35, 0.75))
        elif dominant == "空":
            p_adj = float(np.clip(p_win + zscore * 0.02, 0.35, 0.75))
        else:
            p_adj = p_win

        # 离散Kelly: f = (p*b - (1-p)) / b
        f_disc = max(0.0, (p_adj * rr - (1 - p_adj)) / rr)

    # ── 合并 + 半Kelly修正 ───────────────────────────────────
    f_combined = 0.5 * f_gbm + 0.5 * f_disc
    f_half     = f_combined / 2.0   # 半Kelly（Thorp建议）

    # 行情系数调整
    k_factor   = regime.get("kelly_factor", 0.8)
    f_adj      = f_half * k_factor

    # 风控上限：取用户设定与行情最大限额的较小值
    regime_max = regime.get("max_risk", max_risk_pct)
    f_final    = float(np.clip(f_adj, 0.001, min(max_risk_pct, regime_max)))

    # 金额换算
    risk_usd   = round(total_funds * f_final, 2)

    # 中文分析描述
    parts = []
    parts.append(f"GBM Kelly: {f_gbm*100:.1f}% (α={alpha*100:.4f}%/bar ÷ σ²)")
    parts.append(f"信号 Kelly: {f_disc*100:.1f}% (胜率{p_win*100:.0f}% × RR{rr:.1f})" if total_sig > 0 else "信号Kelly: 信号不足")
    parts.append(f"合并→半Kelly: {f_half*100:.1f}%")
    parts.append(f"× 行情系数({regime['regime']}) {k_factor:.2f} → {f_adj*100:.1f}%")
    parts.append(f"风控截断 → 最终建议 {f_final*100:.1f}%")

    return {
        "f_gbm":              round(f_gbm,     4),
        "f_discrete":         round(f_disc,    4),
        "f_combined":         round(f_combined,4),
        "f_half":             round(f_half,    4),
        "f_final":            round(f_final,   4),
        "regime_factor":      k_factor,
        "recommended_risk_pct": round(f_final * 100, 2),    # %
        "recommended_risk_usd": risk_usd,                    # USDT
        "kelly_steps":        parts,
        "note": "建议将此值替换「⑤ 风险%」滑块，实现动态仓位管理",
    }
