"""
backtest.py — 策略回测引擎 v1.0
================================
独立模块：基于历史 K 线数据进行策略信号模拟，完全不干预实盘逻辑。

设计原则：
  ① 不修改任何已有模块（data_fetcher / indicators / trading_plan / server）
  ② 复用现有 calc_signal_score 评分体系，零重复实现
  ③ 双边 0.04% 手续费、ATR 动态止损/止盈、仓位风控上限

支持策略：
  signal_resonance — 多指标共振策略（14维信号评分体系）
    • 多头: long_score ≥ long_threshold 且 long_score > short_score
    • 空头: short_score ≥ short_threshold 且 short_score > long_score
    • 止损: 入场价 ± atr_sl_mult × ATR
    • 止盈: 入场价 ± atr_tp_mult × ATR
"""

import logging
import math

import numpy as np
import pandas as pd
from typing import Any, Dict, List

from trading_plan import calc_signal_score

logger = logging.getLogger(__name__)

# ── 可用策略注册表（供前端下拉展示）──────────────────────────────────
STRATEGIES: Dict[str, str] = {
    "signal_resonance": "多指标共振策略（14维信号评分）",
}


# ════════════════════════════════════════════════════════════════
# 内部工具
# ════════════════════════════════════════════════════════════════

def _safe_float(v, default: float = 0.0) -> float:
    """安全转 float，NaN/Inf 返回 default"""
    try:
        f = float(v)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return default


def _row_ts(row: pd.Series) -> int:
    """提取行时间戳（Unix 秒）"""
    ts = row["datetime"]
    if hasattr(ts, "timestamp"):
        return int(ts.timestamp())
    return int(ts)


# ════════════════════════════════════════════════════════════════
# 回测核心引擎
# ════════════════════════════════════════════════════════════════

def run_backtest(
    df:               pd.DataFrame,
    initial_capital:  float = 10_000.0,
    leverage:         float = 5.0,
    risk_pct:         float = 0.02,
    long_threshold:   int   = 6,
    short_threshold:  int   = 6,
    atr_sl_mult:      float = 1.5,
    atr_tp_mult:      float = 2.5,
    warmup:           int   = 60,
    strategy:         str   = "signal_resonance",
) -> Dict[str, Any]:
    """
    历史回测主函数

    Parameters
    ----------
    df              : 含全量技术指标的 DataFrame（由 calc_all_indicators 处理）
    initial_capital : 初始本金（USDT）
    leverage        : 杠杆倍数（用于仓位上限控制）
    risk_pct        : 单次交易最大风险比例（占当前净值）
    long_threshold  : 触发多头信号的最低评分（0~14 分）
    short_threshold : 触发空头信号的最低评分（0~14 分）
    atr_sl_mult     : 止损距离 = ATR × 此倍数
    atr_tp_mult     : 止盈距离 = ATR × 此倍数
    warmup          : 前 N 根K线仅作指标预热，不开仓
    strategy        : 策略名称（当前仅支持 signal_resonance）

    Returns
    -------
    {
      "equity_curve"  : [{time, value}, ...]                资金曲线（每根K线一点）
      "trade_markers" : [{time, position, color, shape, text}, ...]  买卖标记
      "trades"        : [trade_record, ...]                 完整交易记录
      "metrics"       : { ... }                             统计指标
      "log"           : [str, ...]                          逐步日志
    }
    """
    df = df.reset_index(drop=True)
    n  = len(df)

    equity      = initial_capital
    peak_equity = initial_capital
    max_dd      = 0.0

    equity_curve:  List[Dict] = []
    trade_markers: List[Dict] = []
    trades:        List[Dict] = []
    log:           List[str]  = []
    pnl_list:      List[float] = []

    position: Dict = {}   # 空字典 = 无持仓

    # ── 信号过滤状态（防频繁反向扫单）────────────────────────────────────
    # 以下三个变量在每次成功开仓后更新，用于后续四条过滤规则的判断
    last_signal_bar  = -999   # 上次成功开仓时的K线索引（时间间隔过滤）
    last_entry_price = 0.0    # 上次开仓成交价格（反向价差过滤）
    last_entry_dir   = ""     # 上次开仓方向："long"/"short"（反向过滤）

    def _log(msg: str):
        logger.debug(msg)
        log.append(msg)

    _log(f"[回测开始] 策略={strategy}  初始资金={initial_capital:.0f}U  杠杆={leverage}x  风险比={risk_pct*100:.1f}%")
    _log(f"[参数]   多头阈值={long_threshold}分  空头阈值={short_threshold}分  SL={atr_sl_mult}xATR  TP={atr_tp_mult}xATR")
    _log(f"[过滤]   时间间隔≥3根K线  反向价差≥1×ATR14  同K线双信号屏蔽  持仓方向锁定")
    _log(f"[数据]   K线总量={n}根  预热期={warmup}根  有效回测范围={n - warmup}根")

    for i in range(n):
        row   = df.iloc[i]
        ts    = _row_ts(row)
        close = _safe_float(row["close"])
        high  = _safe_float(row["high"])
        low   = _safe_float(row["low"])

        # ATR 取值：优先用已计算列，保底为价格的 1%
        atr_raw = _safe_float(row.get("ATR") if hasattr(row, "get") else row["ATR"], 0.0)
        atr = atr_raw if atr_raw >= close * 0.001 else close * 0.01

        # ── 检查持仓的止盈/止损 ──────────────────────────────
        if position:
            exit_reason = None
            exit_price  = None
            dir_        = position["direction"]

            if dir_ == "long":
                if high >= position["tp"]:
                    exit_reason, exit_price = "TP", position["tp"]
                elif low <= position["sl"]:
                    exit_reason, exit_price = "SL", position["sl"]
            else:  # short
                if low <= position["tp"]:
                    exit_reason, exit_price = "TP", position["tp"]
                elif high >= position["sl"]:
                    exit_reason, exit_price = "SL", position["sl"]

            if exit_reason:
                ep    = position["entry_price"]
                qty   = position["qty"]
                sign  = 1.0 if dir_ == "long" else -1.0
                gross = sign * (exit_price - ep) * qty
                fee   = abs(exit_price * qty) * 0.0004 * 2   # 开+平双边 0.04%
                net   = gross - fee
                equity += net

                peak_equity = max(peak_equity, equity)
                dd = (peak_equity - equity) / peak_equity * 100
                max_dd = max(max_dd, dd)

                rtn_pct = net / initial_capital * 100
                pnl_list.append(rtn_pct)

                trades.append({
                    "direction":   dir_,
                    "entry_bar":   position["entry_bar"],
                    "entry_time":  position["entry_time"],
                    "entry_price": round(ep, 4),
                    "exit_bar":    i,
                    "exit_time":   ts,
                    "exit_price":  round(exit_price, 4),
                    "qty":         round(qty, 6),
                    "gross_pnl":   round(gross, 4),
                    "fee":         round(fee, 4),
                    "net_pnl":     round(net, 4),
                    "return_pct":  round(rtn_pct, 4),
                    "exit_reason": exit_reason,
                    "equity":      round(equity, 2),
                })

                flag = "✅ 盈" if net > 0 else "❌ 亏"
                _log(
                    f"[平仓]  #{i:3d}  {dir_.upper():<5}  @{exit_price:>10.2f}  "
                    f"原因={exit_reason}  净盈亏={net:+.2f}U({rtn_pct:+.2f}%)  "
                    f"{flag}  |  权益={equity:.2f}U"
                )

                trade_markers.append({
                    "time":     ts,
                    "position": "aboveBar" if dir_ == "long" else "belowBar",
                    "color":    "#3fb950" if net > 0 else "#f85149",
                    "shape":    "arrowDown" if dir_ == "long" else "arrowUp",
                    "text":     f"{exit_reason} {rtn_pct:+.1f}%",
                })
                position = {}

        # ── 预热期不开仓 ────────────────────────────────────
        if i < warmup:
            equity_curve.append({"time": ts, "value": round(equity, 2)})
            continue

        # ── 无仓时检查开仓信号 ───────────────────────────────
        # [过滤规则③] 持仓状态锁定：position 非空时整个 if 块不执行，
        # 多仓持有中不触发空信号，空仓持有中不触发多信号（已由 not position 保证）
        if not position and i >= 1:

            # ── [过滤规则②] 时间间隔过滤 ──────────────────────────────────
            # 两次入场信号之间必须间隔 ≥ 3 根K线，防止SL被扫后立即反向扫单。
            # 同一K线内平仓后 last_signal_bar=i-n(n≥1)，差值 < 3 时自动跳过。
            if i - last_signal_bar < 3:
                equity_curve.append({"time": ts, "value": round(equity, 2)})
                continue

            mini_df = df.iloc[max(0, i - 1):i + 1]
            try:
                sig = calc_signal_score(mini_df, ls_ratio=1.0)
            except Exception as exc:
                _log(f"[WARN]  #{i} 信号计算失败: {exc}")
                equity_curve.append({"time": ts, "value": round(equity, 2)})
                continue

            ls = sig["long_score"]
            ss = sig["short_score"]

            # ── [过滤规则④] 同K线多空双向信号屏蔽 ───────────────────────
            # 多空评分在同一K线内同时超过各自阈值 → 指标相互矛盾，市场方向不明确，
            # 不入场任何方向，避免随机方向下的无效交易。
            if ls >= long_threshold and ss >= short_threshold:
                _log(f"[过滤④] #{i:3d} 多空双信号同时触发(多{ls}|空{ss})，本K线跳过")
                equity_curve.append({"time": ts, "value": round(equity, 2)})
                continue

            sl_dist = atr * atr_sl_mult
            tp_dist = atr * atr_tp_mult

            direction = None
            if ls >= long_threshold and ls > ss:
                direction = "long"
            elif ss >= short_threshold and ss > ls:
                direction = "short"

            # ── [过滤规则①] 反向信号价格距离过滤 ─────────────────────────
            # 新信号方向与上次开仓方向相反时，当前价格与上次入场价的距离
            # 必须 ≥ 1×ATR（ATR周期=14，由 calc_all_indicators 预计算）。
            # 价差不足说明价格未有效移动，反向开仓手续费成本将超出预期盈利。
            if direction and last_entry_dir and direction != last_entry_dir:
                price_gap = abs(close - last_entry_price)
                if price_gap < atr:
                    _log(
                        f"[过滤①] #{i:3d} 反向{direction}信号 "
                        f"价差{price_gap:.2f} < 1×ATR({atr:.2f})，已过滤"
                    )
                    direction = None

            if direction:
                risk_amt = equity * risk_pct
                sl_pct   = sl_dist / max(close, 1e-10)
                notional = risk_amt / max(sl_pct, 0.001)
                # 安全上限：不超过当前净值 × 杠杆 × 50%
                max_notional = equity * leverage * 0.5
                notional = min(notional, max_notional)
                qty = notional / max(close, 1e-10)

                if direction == "long":
                    sl, tp = close - sl_dist, close + tp_dist
                else:
                    sl, tp = close + sl_dist, close - tp_dist

                position = {
                    "direction":   direction,
                    "entry_bar":   i,
                    "entry_time":  ts,
                    "entry_price": close,
                    "sl": sl, "tp": tp, "qty": qty,
                }

                # ── 更新信号跟踪状态（供下次过滤规则①②使用）───────────────
                last_signal_bar  = i
                last_entry_price = close
                last_entry_dir   = direction

                dname = "多头" if direction == "long" else "空头"
                _log(
                    f"[开仓]  #{i:3d}  {dname}  @{close:>10.2f}  "
                    f"SL={sl:.2f}  TP={tp:.2f}  数量={qty:.4f}  "
                    f"名义={notional:.0f}U  (多{ls}|空{ss})"
                )

                trade_markers.append({
                    "time":     ts,
                    "position": "belowBar" if direction == "long" else "aboveBar",
                    "color":    "#3fb950" if direction == "long" else "#f85149",
                    "shape":    "arrowUp"   if direction == "long" else "arrowDown",
                    "text":     ("L" if direction == "long" else "S") + f"@{close:.0f}",
                })

        equity_curve.append({"time": ts, "value": round(equity, 2)})

    # ── 回测结束：强平未平仓位 ────────────────────────────────
    if position:
        last_row   = df.iloc[-1]
        last_ts    = _row_ts(last_row)
        last_close = _safe_float(last_row["close"])
        ep   = position["entry_price"]
        qty  = position["qty"]
        sign = 1.0 if position["direction"] == "long" else -1.0
        gross = sign * (last_close - ep) * qty
        fee   = abs(last_close * qty) * 0.0004 * 2
        net   = gross - fee
        equity += net
        rtn_pct = net / initial_capital * 100
        pnl_list.append(rtn_pct)
        trades.append({
            "direction":   position["direction"],
            "entry_bar":   position["entry_bar"],
            "entry_time":  position["entry_time"],
            "entry_price": round(ep, 4),
            "exit_bar":    n - 1,
            "exit_time":   last_ts,
            "exit_price":  round(last_close, 4),
            "qty":         round(qty, 6),
            "gross_pnl":   round(gross, 4),
            "fee":         round(fee, 4),
            "net_pnl":     round(net, 4),
            "return_pct":  round(rtn_pct, 4),
            "exit_reason": "收盘强平",
            "equity":      round(equity, 2),
        })
        _log(f"[强平]  末根K线  {position['direction'].upper()}  @{last_close:.2f}  净盈亏={net:+.2f}U")

    # ── 统计指标计算 ─────────────────────────────────────────
    total_trades = len(trades)
    wins   = [t for t in trades if t["net_pnl"] > 0]
    losses = [t for t in trades if t["net_pnl"] <= 0]

    gross_win  = sum(t["net_pnl"] for t in wins)
    gross_loss = abs(sum(t["net_pnl"] for t in losses))

    win_rate  = len(wins) / total_trades * 100 if total_trades else 0.0
    pf_raw    = gross_win / gross_loss if gross_loss > 1e-10 else float("inf")
    pf        = min(float(pf_raw), 999.0)

    total_ret  = (equity - initial_capital) / initial_capital * 100
    avg_win    = sum(t["return_pct"] for t in wins)   / max(len(wins),   1)
    avg_loss   = sum(t["return_pct"] for t in losses) / max(len(losses), 1)

    if len(pnl_list) >= 2:
        arr    = np.array(pnl_list, dtype=float)
        sharpe = float(arr.mean() / (arr.std() + 1e-10) * math.sqrt(len(arr)))
    else:
        sharpe = 0.0

    metrics = {
        "total_return_pct":  round(total_ret,  2),
        "win_rate":          round(win_rate,   2),
        "profit_factor":     round(pf,         3),
        "max_drawdown_pct":  round(max_dd,     2),
        "total_trades":      total_trades,
        "win_count":         len(wins),
        "loss_count":        len(losses),
        "sharpe_ratio":      round(sharpe,     3),
        "avg_win_pct":       round(avg_win,    2),
        "avg_loss_pct":      round(avg_loss,   2),
        "final_equity":      round(equity,     2),
        "initial_capital":   initial_capital,
    }

    _log(
        f"[回测结束]  共{total_trades}笔  胜率={win_rate:.1f}%  "
        f"盈亏比={pf:.2f}  最大回撤={max_dd:.1f}%  "
        f"总收益={total_ret:+.2f}%  末权益={equity:.0f}U"
    )

    return {
        "equity_curve":  equity_curve,
        "trade_markers": trade_markers,
        "trades":        trades,
        "metrics":       metrics,
        "log":           log,
    }
