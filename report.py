"""
report.py — 量化分析报告生成模块
===================================
生成结构化文本报告，可一键复制或导出 .txt 文件
"""

from datetime import datetime
import pandas as pd
from typing import Dict


def _fv(val, fmt: str = ".2f", default: str = "N/A") -> str:
    """安全格式化，处理 None / NaN / Inf"""
    try:
        if val is None:
            return default
        f = float(val)
        if pd.isna(f) or abs(f) == float("inf"):
            return default
        return format(f, fmt)
    except:
        return default


def generate_report(
    symbol:        str,
    interval:      str,
    ticker:        Dict,
    signal_info:   Dict,
    sr_levels:     Dict,
    trading_plan:  Dict,
    fng:           Dict,
    funding:       Dict,
    ls_ratio:      float,
    df:            pd.DataFrame,
    btc_trend:     str  = "N/A",
    stoch_result:  Dict = None,
    regime_result: Dict = None,
    kelly_result:  Dict = None,
) -> str:
    """
    生成完整量化分析报告

    :return: 格式化文本字符串（可直接展示或写入文件）
    """
    last = df.iloc[-1]
    now  = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lp   = trading_plan["long"]
    sp   = trading_plan["short"]

    def fv(col: str, fmt: str = ".2f") -> str:
        return _fv(last.get(col), fmt)

    # ── 信号原因 ──
    long_rsn  = " / ".join(signal_info["long_reasons"])  or "无"
    short_rsn = " / ".join(signal_info["short_reasons"]) or "无"
    dom       = signal_info["dominant"]

    # ── 报告主体 ──
    lines = [
        f"┌{'─'*54}┐",
        f"│  【{symbol}_USDT · 永续合约量化分析报告】",
        f"│  生成时间：{now}  周期：{interval}",
        f"└{'─'*54}┘",
        "",
        "【市场情绪】",
        f"  恐慌贪婪指数  : {fng['value']}  ({fng['classification']})",
        f"  资金费率      : {funding['funding_rate']*100:.4f}%",
        f"  多空比        : {ls_ratio:.2f}",
        f"  BTC 4H 趋势  : {btc_trend}",
        "",
        "【24H 行情】",
        f"  当前价格      : ${ticker['price']:,.4f}",
        f"  24H 最高      : ${ticker['high']:,.4f}",
        f"  24H 最低      : ${ticker['low']:,.4f}",
        f"  24H 成交量    : {ticker['volume']/1e4:.2f} 万 {symbol.replace('USDT','')}",
        f"  24H 成交额    : ${ticker['quote_volume']/1e8:.2f} 亿 USDT",
        f"  价格涨跌幅    : {ticker['price_change_pct']:.2f}%",
        "",
        "【关键价位】",
        f"  支撑位        : ${sr_levels['nearest_support']:,.4f}",
        f"  压力位        : ${sr_levels['nearest_resistance']:,.4f}",
        f"  VWAP          : ${sr_levels['vwap']:,.4f}",
        f"  布林上轨      : ${sr_levels['boll_up']:,.4f}",
        f"  布林下轨      : ${sr_levels['boll_down']:,.4f}",
        f"  ATR           : {sr_levels['atr']:,.4f}",
        "",
        "【技术指标快照】",
        f"  MA5={fv('MA5')}  MA20={fv('MA20')}  MA60={fv('MA60')}",
        f"  EMA12={fv('EMA12')}  EMA26={fv('EMA26')}  EMA50={fv('EMA50')}",
        f"  RSI(14)={fv('RSI')}  CCI={fv('CCI','.0f')}  WR={fv('WR','.1f')}",
        f"  KDJ  K={fv('KDJ_K')}  D={fv('KDJ_D')}  J={fv('KDJ_J')}",
        f"  MACD DIF={fv('MACD_DIF','.4f')}  DEA={fv('MACD_DEA','.4f')}  HIST={fv('MACD_HIST','.4f')}",
        f"  ATR={fv('ATR')}  VWAP={fv('VWAP')}  MFI={fv('MFI')}",
        f"  DMI  +DI={fv('DMI_PDI')}  -DI={fv('DMI_MDI')}  ADX={fv('DMI_ADX')}",
        f"  VR={fv('VR','.0f')}  OBV={fv('OBV','.0f')}  VOL_RATIO={fv('VOL_RATIO')}",
        "",
        "【信号评分】",
        f"  多单得分   : {signal_info['long_score']} 分",
        f"  多头依据   : {long_rsn}",
        f"  空单得分   : {signal_info['short_score']} 分",
        f"  空头依据   : {short_rsn}",
        f"  主导方向   : {dom}",
        "",
        "【多头交易计划（📗）】",
        f"  GTC 挂单   : ${lp['gtc_lo']:,.4f} ~ ${lp['gtc_hi']:,.4f}",
        f"  入场价     : ${lp['entry']:,.4f}",
        f"  止损价     : ${lp['stop_loss']:,.4f}  (-{lp['sl_pct']}%)",
        f"  止盈1(50%) : ${lp['tp1']:,.4f}",
        f"  止盈2(30%) : ${lp['tp2']:,.4f}",
        f"  止盈3(20%) : ${lp['tp3']:,.4f}",
        f"  仓位数量   : {lp['qty']:,.4f}  |  名义价值 ${lp['notional']:,.2f}",
        f"  保证金     : ${lp['margin']:,.2f}  |  实际杠杆 {lp['leverage']}x",
        f"  盈亏比     : 1 : {lp['rr_ratio']}",
        "",
        "【空头交易计划（📕）】",
        f"  GTC 挂单   : ${sp['gtc_lo']:,.4f} ~ ${sp['gtc_hi']:,.4f}",
        f"  入场价     : ${sp['entry']:,.4f}",
        f"  止损价     : ${sp['stop_loss']:,.4f}  (+{sp['sl_pct']}%)",
        f"  止盈1(50%) : ${sp['tp1']:,.4f}",
        f"  止盈2(30%) : ${sp['tp2']:,.4f}",
        f"  止盈3(20%) : ${sp['tp3']:,.4f}",
        f"  仓位数量   : {sp['qty']:,.4f}  |  名义价值 ${sp['notional']:,.2f}",
        f"  保证金     : ${sp['margin']:,.2f}  |  实际杠杆 {sp['leverage']}x",
        f"  盈亏比     : 1 : {sp['rr_ratio']}",
    ]

    # ── 随机过程模型段 ──
    if stoch_result and regime_result and kelly_result:
        gbm    = stoch_result.get("gbm",    {})
        ou     = stoch_result.get("ou",     {})
        merton = stoch_result.get("merton", {})
        garch  = stoch_result.get("garch",  {})
        heston = stoch_result.get("heston", {})
        fc     = stoch_result.get("forecast", {})
        ms     = stoch_result.get("multi_signal", {})
        hurst  = stoch_result.get("hurst", 0.5)

        def _fr(val, fmt=".4f", default="N/A"):
            return _fv(val, fmt, default)

        lines += [
            "",
            "【随机过程模型分析】",
            f"  行情类型      : {regime_result.get('regime','N/A')}",
            f"  Hurst 指数    : {hurst:.3f}  {'(趋势)' if hurst>0.55 else '(震荡)' if hurst<0.48 else '(随机游走)'}",
            f"  ADX           : {regime_result.get('adx',0):.1f}",
            f"  GARCH波动倍率 : {regime_result.get('vol_ratio',1):.2f}x",
            f"  近30根跳跃次数: {regime_result.get('jump_count',0)} 次",
            "",
            "  ─ GBM 几何布朗运动 ─",
            f"  年化漂移率 μ  : {_fr(gbm.get('mu_ann',0),'.2f')}%",
            f"  年化波动率 σ  : {_fr(gbm.get('sigma_ann',0),'.2f')}%",
            f"  Sharpe 比      : {_fr(gbm.get('sharpe',0),'.3f')}",
            f"  下K线涨价概率  : {_fr(gbm.get('bull_prob_1',0.5)*100,'.1f')}%",
        ]

        # GBM价格预测
        fc1  = fc.get(1,   {})
        fc24 = fc.get(24,  {})
        if fc1:
            lines.append(f"  1根K线预测    : 中位${_fr(fc1.get('median',0),'.2f')} | 95%CI[${_fr(fc1.get('ci95_lo',0),'.2f')}, ${_fr(fc1.get('ci95_hi',0),'.2f')}]")
        if fc24:
            lines.append(f"  24根K线预测   : 中位${_fr(fc24.get('median',0),'.2f')} | 95%CI[${_fr(fc24.get('ci95_lo',0),'.2f')}, ${_fr(fc24.get('ci95_hi',0),'.2f')}]")

        lines += [
            "",
            "  ─ OU / Vasicek 均值回归 ─",
            f"  长期均衡价格   : ${_fr(ou.get('fair_value',0),'.4f')}",
            f"  当前偏离 z     : {_fr(ou.get('zscore',0),'+.2f')}σ  ({ms.get('valuation','N/A')})",
            f"  均值回归半衰期 : {_fr(ou.get('half_life',0),'.1f')} 根K线",
            f"  1σ 估值区间    : ${_fr(ou.get('fair_1sigma_lo',0),'.2f')} ~ ${_fr(ou.get('fair_1sigma_hi',0),'.2f')}",
            f"  2σ 估值区间    : ${_fr(ou.get('fair_2sigma_lo',0),'.2f')} ~ ${_fr(ou.get('fair_2sigma_hi',0),'.2f')}",
            "",
            "  ─ Merton 跳跃扩散 ─",
            f"  年化跳跃次数   : {_fr(merton.get('lambda_ann',0),'.1f')} 次",
            f"  跳跃均值/波动  : {_fr(merton.get('mu_J',0),'.3f')}% / {_fr(merton.get('sigma_J',0),'.3f')}%",
            f"  下K线跳跃概率  : {_fr(merton.get('jump_prob_next',0)*100,'.2f')}%",
            f"  扩散波动率σ_d  : {_fr(merton.get('sigma_diff',0),'.4f')}%/bar",
            "",
            "  ─ GARCH(1,1) 波动率聚类 ─",
            f"  当前条件波动   : {_fr(garch.get('vol_ann_current',0),'.2f')}% (年化)",
            f"  长期均衡波动   : {_fr(garch.get('vol_ann_uncond',0),'.2f')}% (年化)",
            f"  α={_fr(garch.get('alpha',0),'.4f')}  β={_fr(garch.get('beta',0),'.4f')}  半衰期={_fr(garch.get('half_life',0),'.1f')}根K线",
            f"  波动率状态     : {ms.get('vol_state','N/A')}",
            "",
            "  ─ Heston 随机波动率 ─",
            f"  均值回归速率 κ : {_fr(heston.get('kappa',0),'.4f')}",
            f"  长期均衡波动   : {_fr(heston.get('vol_lrun_ann',0),'.2f')}%",
            f"  波动率相关 ρ   : {_fr(heston.get('rho',0),'.3f')}",
            f"  Feller条件     : {'满足✅' if heston.get('feller_ok', True) else '不满足⚠️'}",
            "",
            "  ─ 多模型综合信号 ─",
            f"  做多概率       : {_fr(ms.get('p_bull',0.5)*100,'.1f')}%",
            f"  做空概率       : {_fr(ms.get('p_bear',0.5)*100,'.1f')}%",
            f"  偏向方向       : {ms.get('val_bias','中性')}",
            "",
            "【凯利公式仓位建议】",
            f"  GBM Kelly f*   : {_fr(kelly_result.get('f_gbm',0)*100,'.2f')}%",
            f"  信号 Kelly f*  : {_fr(kelly_result.get('f_discrete',0)*100,'.2f')}%",
            f"  半Kelly修正    : {_fr(kelly_result.get('f_half',0)*100,'.2f')}%",
            f"  行情折扣系数   : × {kelly_result.get('regime_factor',1.0):.2f}  ({regime_result.get('regime','N/A')})",
            f"  最终建议风险%  : {kelly_result.get('recommended_risk_pct',2.0):.2f}%",
            f"  最终建议风险额 : ${kelly_result.get('recommended_risk_usd',0):,.2f} USDT",
            f"  提示：{kelly_result.get('note','')}",
        ]

    # ── 警告段 ──
    if signal_info["warnings"]:
        lines += ["", "【⚠️ 风险警告】"]
        for w in signal_info["warnings"]:
            lines.append(f"  • {w}")

    # ── 免责声明 ──
    lines += [
        "",
        "─" * 56,
        "⚠️  本报告仅供技术参考，不构成任何投资建议",
        "⚠️  加密货币市场风险极高，请务必严格执行止损",
        "⚠️  建议单次亏损不超过总资金 2%，保持长期生存能力",
        "─" * 56,
    ]

    return "\n".join(lines)
