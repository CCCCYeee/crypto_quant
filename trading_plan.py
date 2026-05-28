"""
trading_plan.py — 交易计划生成模块
====================================
包含：
  1. 多空信号评分系统（14维度指标共振）
  2. 动态止损止盈计划（ATR 自适应）
  3. 网格挂单参数计算
  4. 仓位风险管理

加密货币专属优化：
  ① ATR 动态止损：止损 = 入场价 ± 1.5x ATR，适应高波动，防插针扫损
  ② 目标盈亏比 ≥ 1.5：加密货币噪音大，低盈亏比难以维持正期望
  ③ 三档止盈：50% / 30% / 20%，分批锁定利润，兼顾安全与利润最大化
"""

import pandas as pd
import numpy as np
from typing import Dict, List


def _safe(row: pd.Series, col: str, default=None):
    """安全取值：缺列或 NaN 时返回 default"""
    try:
        val = row[col]
        return val if pd.notna(val) else default
    except:
        return default


# ═══════════════════════════════════════════════════════════════
# 信号评分系统（最高 14 分）
# ═══════════════════════════════════════════════════════════════

def calc_signal_score(
    df:       pd.DataFrame,
    ls_ratio: float = 1.0,
) -> Dict:
    """
    多空信号评分（0~14 分）

    评分维度：
      EMA 趋势排列    +2  （多头排列 / 空头排列）
      MACD 动量       +2  （金叉/死叉 +2，单方向柱 +1）
      RSI 位置        +1
      KDJ 金叉/死叉   +2  （低位金叉 / 高位死叉）
      CCI 强弱        +1
      DMI 方向        +1  （ADX>20 时有效）
      SAR 趋势        +1
      布林带位置      +1  （触及上下轨）
      MFI 资金流量    +1
      成交量配合      +1  （量价配合）
      多空比          +1

    信号警告触发条件：
      ① 双方得分差 ≤ 2 → 信号模糊，建议观望
      ② RSI > 80 / < 20 → 极端超买/超卖预警
    """
    last = df.iloc[-1]
    prev = df.iloc[-2] if len(df) >= 2 else df.iloc[-1]

    long_score  = 0
    short_score = 0
    long_r:  List[str] = []
    short_r: List[str] = []

    def _v(col, default=None):
        return _safe(last, col, default)

    def _vp(col, default=None):
        return _safe(prev, col, default)

    # ─── 1. EMA 趋势排列 (+2) ───────────────────────────────
    e12, e26, e50 = _v("EMA12"), _v("EMA26"), _v("EMA50")
    if all(v is not None for v in [e12, e26, e50]):
        if e12 > e26 > e50:
            long_score  += 2; long_r.append("EMA多头排列↑")
        elif e12 < e26 < e50:
            short_score += 2; short_r.append("EMA空头排列↓")
        elif e12 > e26:
            long_score  += 1; long_r.append("EMA12>26↑")
        else:
            short_score += 1; short_r.append("EMA12<26↓")

    # ─── 2. MACD 金叉/死叉 (+2) ─────────────────────────────
    dif, dea  = _v("MACD_DIF"), _v("MACD_DEA")
    hist      = _v("MACD_HIST")
    p_dif, p_dea = _vp("MACD_DIF"), _vp("MACD_DEA")
    p_hist    = _vp("MACD_HIST")

    if all(v is not None for v in [dif, dea, p_dif, p_dea]):
        if p_dif <= p_dea and dif > p_dea:    # 金叉
            long_score  += 2; long_r.append("MACD金叉⊕")
        elif p_dif >= p_dea and dif < p_dea:  # 死叉
            short_score += 2; short_r.append("MACD死叉⊖")
        elif hist is not None and p_hist is not None:
            if hist > 0 and hist > p_hist:
                long_score  += 1; long_r.append("MACD柱扩张↑")
            elif hist < 0 and hist < p_hist:
                short_score += 1; short_r.append("MACD柱扩张↓")

    # ─── 3. RSI 位置 (+1) ───────────────────────────────────
    rsi = _v("RSI")
    if rsi is not None:
        if 50 < rsi < 70:
            long_score  += 1; long_r.append(f"RSI强势({rsi:.0f})")
        elif rsi >= 70:
            short_score += 1; short_r.append(f"RSI超买({rsi:.0f})↑空")
        elif 30 < rsi <= 50:
            short_score += 1; short_r.append(f"RSI弱势({rsi:.0f})")
        elif rsi <= 30:
            long_score  += 1; long_r.append(f"RSI超卖({rsi:.0f})↑多")

    # ─── 4. KDJ 金叉/死叉 (+2) ──────────────────────────────
    k, d   = _v("KDJ_K"), _v("KDJ_D")
    pk, pd_ = _vp("KDJ_K"), _vp("KDJ_D")

    if all(v is not None for v in [k, d, pk, pd_]):
        if pk <= pd_ and k > d and k < 50:    # 低位金叉 → 强烈做多
            long_score  += 2; long_r.append("KDJ低位金叉↑")
        elif pk >= pd_ and k < d and k > 50:  # 高位死叉 → 强烈做空
            short_score += 2; short_r.append("KDJ高位死叉↓")
        elif k > d:
            long_score  += 1; long_r.append("KDJ多头↑")
        else:
            short_score += 1; short_r.append("KDJ空头↓")

    # ─── 5. CCI 强弱 (+1) ───────────────────────────────────
    cci = _v("CCI")
    if cci is not None:
        if cci > 100:
            long_score  += 1; long_r.append(f"CCI强势({cci:.0f})")
        elif cci < -100:
            short_score += 1; short_r.append(f"CCI弱势({cci:.0f})")

    # ─── 6. DMI 趋势方向 (+1) ───────────────────────────────
    adx, pdi, mdi = _v("DMI_ADX"), _v("DMI_PDI"), _v("DMI_MDI")
    if all(v is not None for v in [adx, pdi, mdi]) and adx > 20:
        if pdi > mdi:
            long_score  += 1; long_r.append(f"DMI多头(ADX:{adx:.0f})")
        else:
            short_score += 1; short_r.append(f"DMI空头(ADX:{adx:.0f})")

    # ─── 7. SAR 趋势 (+1) ───────────────────────────────────
    sar_t = _v("SAR_TREND")
    if sar_t is not None:
        if int(sar_t) == 1:
            long_score  += 1; long_r.append("SAR多头▲")
        else:
            short_score += 1; short_r.append("SAR空头▼")

    # ─── 8. 布林带位置 (+1) ─────────────────────────────────
    bpct = _v("BOLL_PCT")
    if bpct is not None:
        if bpct < 0.20:
            long_score  += 1; long_r.append("触布林下轨↑")
        elif bpct > 0.80:
            short_score += 1; short_r.append("触布林上轨↓")

    # ─── 9. MFI 资金流 (+1) ─────────────────────────────────
    mfi = _v("MFI")
    if mfi is not None:
        if mfi > 60:
            long_score  += 1; long_r.append(f"MFI资金流入({mfi:.0f})")
        elif mfi < 40:
            short_score += 1; short_r.append(f"MFI资金流出({mfi:.0f})")

    # ─── 10. 成交量配合 (+1) ─────────────────────────────────
    vol_r = _v("VOL_RATIO")
    if vol_r is not None and vol_r > 1.5:
        chg = (float(last["close"]) - float(prev["close"])) / max(float(prev["close"]), 1)
        if chg > 0:
            long_score  += 1; long_r.append(f"量价齐升({vol_r:.1f}x)")
        elif chg < 0:
            short_score += 1; short_r.append(f"量价齐跌({vol_r:.1f}x)")

    # ─── 11. 多空比 (+1) ─────────────────────────────────────
    if ls_ratio > 1.3:
        long_score  += 1; long_r.append(f"多空比{ls_ratio:.2f}偏多")
    elif ls_ratio < 0.8:
        short_score += 1; short_r.append(f"多空比{ls_ratio:.2f}偏空")

    # ─── 综合警告 ────────────────────────────────────────────
    warnings: List[str] = []
    if abs(long_score - short_score) <= 2:
        warnings.append("多空信号模糊，建议观望等待明确共振信号")
    if rsi and rsi > 80:
        warnings.append(f"RSI={rsi:.0f} 极度超买，注意暴力回调风险")
    if rsi and rsi < 20:
        warnings.append(f"RSI={rsi:.0f} 极度超卖，注意继续砸盘风险")
    if cci and cci > 200:
        warnings.append(f"CCI={cci:.0f} 极端强势，谨防趋势不同步")
    if cci and cci < -200:
        warnings.append(f"CCI={cci:.0f} 极端弱势，谨防趋势不同步，CCI直落")

    dominant = (
        "多" if long_score > short_score
        else ("空" if short_score > long_score else "中性")
    )

    return {
        "long_score":    long_score,
        "short_score":   short_score,
        "long_reasons":  long_r,
        "short_reasons": short_r,
        "dominant":      dominant,
        "warnings":      warnings,
    }


# ═══════════════════════════════════════════════════════════════
# 交易计划生成
# ═══════════════════════════════════════════════════════════════

def _build_plan(
    entry:        float,
    sl:           float,
    tp_anchor:    float,
    is_long:      bool,
    risk_amt:     float,
    leverage:     float,
    total_funds:  float,
    discount_pct: float,
) -> Dict:
    """
    多/空单边计划通用计算
    is_long=True → 多头；False → 空头
    """
    sl_pct   = max(abs(entry - sl) / entry, 0.005)
    rng      = abs(tp_anchor - entry)
    sign     = 1.0 if is_long else -1.0

    tp1 = round(entry + sign * rng * 0.50, 4)
    tp2 = round(entry + sign * rng * 0.75, 4)
    tp3 = round(tp_anchor, 4)

    notional = risk_amt / sl_pct
    qty      = round(notional / entry, 4)
    margin   = round(notional / leverage, 2)
    real_lv  = round(notional / total_funds, 2)
    rr       = round(abs(tp1 - entry) / max(abs(entry - sl), 1e-10), 2)

    # GTC 挂单区间：多头 lo 用全折扣，空头 hi 用全折扣
    lo_disc = discount_pct        if is_long else discount_pct * 0.5
    hi_disc = discount_pct * 0.5  if is_long else discount_pct

    return {
        "gtc_lo":    round(entry * (1 - lo_disc), 4),
        "gtc_hi":    round(entry * (1 + hi_disc), 4),
        "entry":     round(entry, 4),
        "stop_loss": round(sl, 4),
        "tp1":       tp1,
        "tp2":       tp2,
        "tp3":       tp3,
        "qty":       qty,
        "notional":  round(notional, 2),
        "margin":    margin,
        "leverage":  real_lv,
        "sl_pct":    round(sl_pct * 100, 2),
        "rr_ratio":  rr,
    }


def generate_trading_plan(
    current_price: float,
    sr_levels:     Dict,
    total_funds:   float = 10000.0,
    leverage:      float = 5.0,
    risk_pct:      float = 0.02,       # 每次交易最大风险占总资金比例
    discount_pct:  float = 0.0015,     # GTC 挂单偏移量（限价折扣）
) -> Dict:
    """
    生成多/空交易计划

    止损逻辑（加密货币专属）：
      止损 = 入场价 ± 1.5x ATR
      ATR 随市场波动自动调整，高波动期止损宽松，低波动期止损收紧
      优势：不被插针轻易扫掉止损（固定百分比止损在高波动期容易被扫）

    仓位计算（风险优先）：
      风险金额   = total_funds × risk_pct （如 $200 = $10000 × 2%）
      名义价值   = 风险金额 / 止损比例    （如 $200 / 1% = $20000）
      实际杠杆   = 名义价值 / total_funds  （如 $20000 / $10000 = 2x）
      注：实际杠杆往往远小于设置杠杆，这是专业风控的正确做法

    :param discount_pct: GTC 挂单优化偏移（0.15% = 比市价更优的限价）
    """
    support    = sr_levels["nearest_support"]
    resistance = sr_levels["nearest_resistance"]
    atr        = max(sr_levels.get("atr", current_price * 0.01), current_price * 0.003)
    risk_amt   = total_funds * risk_pct

    # 多头入场：支撑位上方 0.2%（确认支撑有效，避免在支撑正好入场被击穿）
    long_entry  = min(support * 1.002, current_price * 0.999)
    short_entry = max(resistance * 0.998, current_price * 1.001)

    return {
        "long":  _build_plan(long_entry,  long_entry  - atr * 1.5, resistance,
                             True,  risk_amt, leverage, total_funds, discount_pct),
        "short": _build_plan(short_entry, short_entry + atr * 1.5, support,
                             False, risk_amt, leverage, total_funds, discount_pct),
    }


# ═══════════════════════════════════════════════════════════════
# 网格挂单计划
# ═══════════════════════════════════════════════════════════════

def generate_grid_orders(
    plan:         Dict,
    direction:    str,           # "long" 或 "short"
    grid_count:   int   = 3,
    total_margin: float = 3000.0,
    leverage:     float = 5.0,
    atr:          float = None,
) -> pd.DataFrame:
    """
    生成网格挂单计划（分层挂单）

    网格逻辑：
      做多：在 GTC 低→高区间内，从低到高均匀分布 grid_count 个挂单
            （价格越低越优先成交，符合"跌了更应该加仓"的网格思路）
      做空：在 GTC 区间内，从高到低均匀分布

    每层独立止损：比主计划止损略紧（1.2x ATR），避免单层暴损
    保证金：均匀分配，total_margin / grid_count

    :param atr: ATR 值（用于每层止损距离，None 时使用主计划止损）
    """
    p    = plan[direction]
    lo   = p["gtc_lo"]
    hi   = p["gtc_hi"]
    rng  = hi - lo

    is_long      = direction == "long"
    sign         = 1.0 if is_long else -1.0
    margin_each  = round(total_margin / grid_count, 2)
    tp_delta     = abs(p["tp1"] - p["entry"])
    fee_mult     = 1 + sign * 0.0004   # 手续费盈亏平衡调整

    rows = []
    for i in range(1, grid_count + 1):
        frac = i / grid_count

        if is_long:
            # 从 hi 向下分布，额外偏移让层间价差更均匀
            price = round(hi - rng * (1 - frac) - rng * 0.1 * i, 4)
        else:
            price = round(lo + rng * frac, 4)

        notional  = margin_each * leverage
        qty       = round(notional / max(price, 1e-10), 4)
        sl        = round(price - sign * atr * 1.2, 4) if atr else p["stop_loss"]
        sl_pct    = round(abs(price - sl) / max(price, 1e-10) * 100, 2)
        breakeven = round(price * fee_mult, 4)
        tp_target = round(price + sign * tp_delta, 4)

        if sl_pct > 3.5:
            warn = "⚠️ 止损偏大"
        elif sl_pct < 0.3:
            warn = "⚠️ 止损过紧"
        elif notional > total_margin * 2:
            warn = "⚠️ 仓位过重"
        else:
            warn = ""

        rows.append({
            "#":       i,
            "入场价":  price,
            "止损价":  sl,
            "数量":    qty,
            "保证金":  margin_each,
            "盈亏平衡": breakeven,
            "止损%":   sl_pct,
            "止盈目标": tp_target,
            "风险提示": warn,
        })

    return pd.DataFrame(rows)
