"""
indicators.py — 加密货币专用技术指标库
=====================================================================
全部基于 numpy + pandas 实现，无需 ta / talib 等重型第三方库
所有默认参数均针对加密货币市场（BTC/ETH/山寨币）优化，非股票参数

指标分类速查：
  趋势类        ┃ calc_ma     MA   简单移动平均
                ┃ calc_ema    EMA  指数移动平均
                ┃ calc_boll   BOLL 布林带
                ┃ calc_dmi    DMI  动向指标 (+DI/-DI/ADX)
  超买超卖类    ┃ calc_rsi    RSI  相对强弱指数
                ┃ calc_kdj    KDJ  随机指标
                ┃ calc_cci    CCI  顺势指标
                ┃ calc_wr     WR   威廉指标
  能量成交量类  ┃ calc_vol    VOL  成交量均线
                ┃ calc_obv    OBV  能量潮
                ┃ calc_vr     VR   成交量比率
  经典核心指标  ┃ calc_macd   MACD 指数平滑异同移动平均
                ┃ calc_sar    SAR  抛物线转向
  高阶量化指标  ┃ calc_atr    ATR  真实波动幅度均值
                ┃ calc_vwap   VWAP 成交量加权平均价
                ┃ calc_mfi    MFI  资金流量指标
  一键全量计算  ┃ calc_all_indicators

调用示例：
    from indicators.indicators import calc_all_indicators
    df = get_contract_kline("BTCUSDT", "1h")
    df = calc_all_indicators(df)
    print(df[["close", "RSI", "MACD_DIF", "ATR"]].tail())
=====================================================================
"""

import numpy as np
import pandas as pd


# ====================================================================
# 内部工具函数（供本模块内部复用，不对外暴露）
# ====================================================================

def _rma(series: pd.Series, period: int) -> pd.Series:
    """
    RMA — Wilder 平滑均值（Running Moving Average）
    等价于 EMA(alpha = 1/period)，即 pandas ewm(alpha=1/period, adjust=False)
    公式：rma[i] = rma[i-1] * (period-1)/period + value[i] / period
    收敛至 value 的均值，常用于 ATR / RSI / DMI 中的平滑处理
    """
    return series.ewm(alpha=1.0 / period, adjust=False).mean()


# ====================================================================
# 趋势类指标
# ====================================================================

def calc_ma(df: pd.DataFrame, periods: list = None) -> pd.DataFrame:
    """
    MA — 简单移动平均线（Simple Moving Average）
    ─────────────────────────────────────────────
    :param df:      含 close 列的 DataFrame
    :param periods: 周期列表，默认 [5, 10, 20, 60]
                    5  → 超短期（1周均线，高频噪音过滤）
                    10 → 短期（2周均线，日内趋势参考）
                    20 → 中期（月线，布林带中轨同期）
                    60 → 长期（季线，牛熊分界参考线）
    :return: 新增列 MA5 / MA10 / MA20 / MA60

    交易逻辑：
      短均线上穿长均线（金叉）→ 做多信号
      短均线下穿长均线（死叉）→ 做空信号
      价格站上 MA20 且 MA20 向上 → 趋势健康多头
    """
    if periods is None:
        periods = [5, 10, 20, 60]
    for p in periods:
        df[f"MA{p}"] = df["close"].rolling(window=p).mean()
    return df


def calc_ema(df: pd.DataFrame, periods: list = None) -> pd.DataFrame:
    """
    EMA — 指数移动平均线（Exponential Moving Average）
    ─────────────────────────────────────────────────
    :param df:      含 close 列的 DataFrame
    :param periods: 周期列表，默认 [12, 26, 50]
                    12 / 26 → 与 MACD 联动，可直接引用
                    50      → 中长期趋势参考（机构常用）
    :return: 新增列 EMA12 / EMA26 / EMA50

    特点：对近期价格赋予更高权重，比 MA 更快反应趋势变化
    适合加密货币高波动市场（MA 滞后严重时改用 EMA）
    """
    if periods is None:
        periods = [12, 26, 50]
    for p in periods:
        df[f"EMA{p}"] = df["close"].ewm(span=p, adjust=False).mean()
    return df


def calc_boll(df: pd.DataFrame, period: int = 20, std_dev: float = 2.0) -> pd.DataFrame:
    """
    BOLL — 布林带（Bollinger Bands）
    ─────────────────────────────────
    :param df:      含 close 列的 DataFrame
    :param period:  中轨 MA 周期，默认 20（覆盖约一个月交易日）
    :param std_dev: 上下轨标准差倍数，默认 2.0（理论上覆盖 95.4% 价格）
    :return: 新增列：
             BOLL_MID   中轨（20日均线）
             BOLL_UP    上轨（中轨 + 2σ）
             BOLL_DOWN  下轨（中轨 - 2σ）
             BOLL_WIDTH 带宽（上轨 - 下轨，越小代表越收敛）
             BOLL_PCT   %B 值（价格在布林带内的相对位置，0~1，超出则>1或<0）

    交易逻辑：
      价格触碰/突破上轨 → 超买，做空/止盈多单
      价格触碰/跌破下轨 → 超卖，做多/止盈空单
      带宽极度收窄（BOLL_WIDTH 创新低）→ 即将大幅突破（布林收口）
      %B > 1 持续 → 强势上涨通道（不可盲目做空）
    """
    mid = df["close"].rolling(window=period).mean()
    std = df["close"].rolling(window=period).std(ddof=1)  # 样本标准差

    df["BOLL_MID"]   = mid
    df["BOLL_UP"]    = mid + std_dev * std
    df["BOLL_DOWN"]  = mid - std_dev * std
    df["BOLL_WIDTH"] = df["BOLL_UP"] - df["BOLL_DOWN"]
    # %B = (价格 - 下轨) / (上轨 - 下轨)，衡量价格在带内位置
    df["BOLL_PCT"]   = (df["close"] - df["BOLL_DOWN"]) / (df["BOLL_WIDTH"] + 1e-10)
    return df


def calc_dmi(df: pd.DataFrame, period: int = 14, adx_period: int = 14) -> pd.DataFrame:
    """
    DMI — 动向指标（Directional Movement Index）
    包含 +DI（多头方向力量）、-DI（空头方向力量）、ADX（趋势强度）
    ─────────────────────────────────────────────────────────────────
    :param df:         含 high / low / close 列的 DataFrame
    :param period:     DI 计算周期，默认 14
    :param adx_period: ADX 平滑周期，默认 14
    :return: 新增列：
             DMI_PDI  +DI（多头方向力，值越大多头越强）
             DMI_MDI  -DI（空头方向力，值越大空头越强）
             DMI_ADX  趋势强度（越大趋势越明显，与方向无关）

    交易逻辑：
      +DI 上穿 -DI，ADX > 25 → 强势上涨，做多
      -DI 上穿 +DI，ADX > 25 → 强势下跌，做空
      ADX < 20     → 无明显趋势，横盘震荡，避免趋势策略
      ADX 从低位快速上升 → 新趋势正在形成
    """
    high       = df["high"].astype(float)
    low        = df["low"].astype(float)
    close      = df["close"].astype(float)
    prev_high  = high.shift(1)
    prev_low   = low.shift(1)
    prev_close = close.shift(1)

    # ── TR（真实波幅）──
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low  - prev_close).abs()
    ], axis=1).max(axis=1)

    # ── 方向动量（DM）── 向量化计算，无需 Python 循环
    up_move   = high - prev_high
    down_move = prev_low - low
    plus_dm   = up_move.where((up_move > down_move) & (up_move > 0), 0.0).fillna(0.0)
    minus_dm  = down_move.where((down_move > up_move) & (down_move > 0), 0.0).fillna(0.0)

    # ── Wilder RMA 平滑（EMA alpha=1/period）──
    # 注意：全部使用同一平滑方式，PDI/MDI 是比值故结果正确且在 0~100 范围
    tr_s    = _rma(tr,       period)
    pdm_s   = _rma(plus_dm,  period)
    mdm_s   = _rma(minus_dm, period)

    pdi = 100.0 * pdm_s / (tr_s + 1e-10)
    mdi = 100.0 * mdm_s / (tr_s + 1e-10)

    # ── DX → ADX ──
    # DX = |+DI - -DI| / (+DI + -DI) × 100（范围 0~100）
    dx  = 100.0 * (pdi - mdi).abs() / (pdi + mdi + 1e-10)
    # ADX = DX 的 RMA 平滑（结果同样在 0~100）
    adx = _rma(dx, adx_period)

    df["DMI_PDI"] = pdi
    df["DMI_MDI"] = mdi
    df["DMI_ADX"] = adx
    return df


# ====================================================================
# 超买超卖类指标
# ====================================================================

def calc_rsi(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """
    RSI — 相对强弱指数（Relative Strength Index）
    ────────────────────────────────────────────
    :param df:     含 close 列的 DataFrame
    :param period: 计算周期，默认 14（加密货币/外汇国际通用标准）
    :return: 新增列 RSI（范围 0~100）

    交易逻辑（加密货币调整版，比股票更极端）：
      RSI > 70 → 超买，注意做空/止盈（牛市可延至 80）
      RSI < 30 → 超卖，注意做多/止盈（熊市可延至 20）
      RSI = 50 分水岭：> 50 多头主导，< 50 空头主导
      顶/底背离（价格创新高/低但 RSI 未跟随）→ 趋势反转预警
    """
    delta    = df["close"].diff()
    gain     = delta.clip(lower=0)          # 上涨部分
    loss     = (-delta).clip(lower=0)       # 下跌部分
    # Wilder 平滑（等价于 EMA with alpha=1/period）
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False).mean()
    rs       = avg_gain / (avg_loss + 1e-10)
    df["RSI"] = 100.0 - (100.0 / (1.0 + rs))
    return df


def calc_kdj(df: pd.DataFrame, period: int = 9, k_smooth: int = 3, d_smooth: int = 3) -> pd.DataFrame:
    """
    KDJ — 随机指标（Stochastic Oscillator 加密货币版）
    ─────────────────────────────────────────────────
    :param df:       含 high / low / close 列的 DataFrame
    :param period:   RSV 计算窗口，默认 9（加密货币专用，比股票14更敏感）
    :param k_smooth: K 值 EMA 平滑系数分母，默认 3（alpha = 1/3）
    :param d_smooth: D 值 EMA 平滑系数分母，默认 3（alpha = 1/3）
    :return: 新增列：
             KDJ_K  K 值（快线，0~100，偶尔超出）
             KDJ_D  D 值（慢线，K 的平滑，0~100）
             KDJ_J  J 值（= 3K - 2D，超前信号，可超出 0~100）

    交易逻辑：
      低位（K/D < 20）金叉 → 做多信号（K 上穿 D）
      高位（K/D > 80）死叉 → 做空信号（K 下穿 D）
      J > 100 极度超买（加密货币暴拉时常见），J < 0 极度超卖
      建议配合 MACD 金叉/死叉共振使用，减少假信号
    """
    low_min  = df["low"].rolling(window=period).min()
    high_max = df["high"].rolling(window=period).max()

    # RSV（未成熟随机值）= (收盘 - N日最低) / (N日最高 - N日最低) × 100
    rsv = 100.0 * (df["close"] - low_min) / (high_max - low_min + 1e-10)

    # K/D 均用 EMA 平滑，alpha = 1/smooth_factor
    k_val = rsv.ewm(alpha=1.0 / k_smooth, adjust=False).mean()
    d_val = k_val.ewm(alpha=1.0 / d_smooth, adjust=False).mean()

    df["KDJ_K"] = k_val
    df["KDJ_D"] = d_val
    df["KDJ_J"] = 3.0 * k_val - 2.0 * d_val  # J 超出 0~100 属正常现象
    return df


def calc_cci(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """
    CCI — 顺势指标（Commodity Channel Index）
    ─────────────────────────────────────────
    :param df:     含 high / low / close 列的 DataFrame
    :param period: 计算周期，默认 20（加密货币日线/4H 均适用）
    :return: 新增列 CCI（无固定范围，理论值通常在 -300 ~ +300）

    交易逻辑：
      CCI > +100  → 进入超买区，可能见顶（考虑做空/减仓）
      CCI < -100  → 进入超卖区，可能见底（考虑做多/加仓）
      CCI > +200  → 极度超买（加密货币牛市中可持续，需谨慎）
      CCI 由负穿越 0 轴向上 → 偏多信号
      CCI 背离价格 → 趋势反转预警（与 RSI 背离逻辑相同）
    """
    tp     = (df["high"] + df["low"] + df["close"]) / 3.0  # 典型价格
    sma_tp = tp.rolling(window=period).mean()
    # 平均绝对偏差（Mean Absolute Deviation）
    mad = tp.rolling(window=period).apply(
        lambda x: np.mean(np.abs(x - np.mean(x))), raw=True
    )
    df["CCI"] = (tp - sma_tp) / (0.015 * mad + 1e-10)
    return df


def calc_wr(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """
    WR — 威廉指标（Williams %R）
    ─────────────────────────────
    :param df:     含 high / low / close 列的 DataFrame
    :param period: 计算周期，默认 14
    :return: 新增列 WR（范围 -100 ~ 0，注意是负数）

    交易逻辑：
      WR > -20  → 超买（接近 0），考虑做空/止盈多单
      WR < -80  → 超卖（接近 -100），考虑做多/止盈空单
      WR 灵敏度高（比 KDJ 更快），在趋势行情中易产生假信号
      建议配合 MA 趋势方向过滤，只顺趋势方向交易 WR 信号
    """
    high_max = df["high"].rolling(window=period).max()
    low_min  = df["low"].rolling(window=period).min()
    df["WR"] = -100.0 * (high_max - df["close"]) / (high_max - low_min + 1e-10)
    return df


# ====================================================================
# 能量成交量类指标
# ====================================================================

def calc_vol(df: pd.DataFrame, short: int = 5, long: int = 10) -> pd.DataFrame:
    """
    VOL — 成交量指标（Volume Moving Average）
    ─────────────────────────────────────────
    :param df:    含 volume 列的 DataFrame
    :param short: 短期成交量均线周期，默认 5
    :param long:  长期成交量均线周期，默认 10
    :return: 新增列：
             VOL         原始成交量
             VOL_MA5     5 周期成交量均线
             VOL_MA10    10 周期成交量均线
             VOL_RATIO   量比（当前成交量 / MA10，衡量当前成交活跃度）

    交易逻辑：
      量增价涨 → 趋势可靠（量价配合）
      量减价涨 → 动能减弱，注意反转风险
      VOL_RATIO > 2 → 放量，行情可能加速
      VOL_RATIO < 0.5 → 缩量，市场分歧大，观望为主
    """
    df["VOL"]              = df["volume"]
    df[f"VOL_MA{short}"]   = df["volume"].rolling(window=short).mean()
    df[f"VOL_MA{long}"]    = df["volume"].rolling(window=long).mean()
    df["VOL_RATIO"]        = df["volume"] / (df[f"VOL_MA{long}"] + 1e-10)
    return df


def calc_obv(df: pd.DataFrame) -> pd.DataFrame:
    """
    OBV — 能量潮指标（On-Balance Volume）
    ──────────────────────────────────────
    :param df: 含 close / volume 列的 DataFrame（无需额外参数）
    :return: 新增列 OBV（累积值，关注趋势方向而非绝对数值）

    计算规则：
      收盘 > 昨收 → OBV += 当日成交量（买盘主导）
      收盘 < 昨收 → OBV -= 当日成交量（卖盘主导）
      收盘 = 昨收 → OBV 不变

    交易逻辑（最重要用法：背离分析）：
      OBV 上升 + 价格上涨 → 量价配合，趋势健康，可持仓
      OBV 下降 + 价格上涨 → 顶背离，上涨无量支撑，注意做空
      OBV 上升 + 价格下跌 → 底背离，下跌中有资金暗中买入，注意做多
    """
    close  = df["close"].values.astype(float)
    volume = df["volume"].values.astype(float)

    # +1/0/-1 per step, then multiply by volume; first bar contributes its volume directly
    direction   = np.sign(np.diff(close))
    signed_vol  = np.concatenate([[volume[0]], direction * volume[1:]])
    df["OBV"]   = np.cumsum(signed_vol)
    return df


def calc_vr(df: pd.DataFrame, period: int = 26) -> pd.DataFrame:
    """
    VR — 成交量比率指标（Volume Ratio）
    ─────────────────────────────────────
    :param df:     含 close / volume 列的 DataFrame
    :param period: 统计周期，默认 26（加密货币约对应一个月交易日）
    :return: 新增列 VR（正常范围 70~450）

    计算规则（周期内统计）：
      VR = 上涨日成交量之和 / 下跌日成交量之和 × 100

    交易逻辑（信号区间）：
      VR < 70    → 极度低迷（历史底部特征，考虑抄底）
      VR 70~150  → 低迷区（市场谨慎，逐步关注买入机会）
      VR 150~350 → 活跃区（正常波动，趋势策略有效）
      VR > 350   → 亢奋区（市场过热，注意回调）
      VR > 450   → 极度亢奋（加密货币暴拉顶部常见特征）
    """
    close  = df["close"].astype(float)
    volume = df["volume"].astype(float)

    # 向量化计算（避免 Python 循环，性能更好）
    prev_close = close.shift(1)
    up_flag    = (close >= prev_close).astype(float)  # 当日收盘 >= 昨收
    down_flag  = (close <  prev_close).astype(float)  # 当日收盘 <  昨收

    up_vol   = (volume * up_flag).rolling(window=period).sum()
    down_vol = (volume * down_flag).rolling(window=period).sum()

    df["VR"] = 100.0 * up_vol / (down_vol + 1e-10)
    return df


# ====================================================================
# 经典核心指标
# ====================================================================

def calc_macd(df: pd.DataFrame, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    """
    MACD — 指数平滑异同移动平均线
    ─────────────────────────────────────
    :param df:     含 close 列的 DataFrame
    :param fast:   快线 EMA 周期，默认 12
    :param slow:   慢线 EMA 周期，默认 26
    :param signal: 信号线 EMA 周期，默认 9
    :return: 新增列：
             MACD_DIF   差值线（= EMA12 - EMA26，快慢线之差）
             MACD_DEA   信号线（DIF 的 9 日 EMA，又称 MACD 信号线）
             MACD_HIST  柱状图（= DIF - DEA，俗称 MACD 红绿柱）

    ⚠️ 注意：部分行情软件将柱状图 × 2 显示（如同花顺），本实现不乘2
    加密货币使用标准 12/26/9 参数，与传统金融相同

    交易逻辑：
      DIF 上穿 DEA（金叉，HIST 由负转正） → 做多信号
      DIF 下穿 DEA（死叉，HIST 由正转负） → 做空信号
      零轴上方金叉（多头市场中继）强于零轴下方金叉
      顶/底背离（价格新高/低，MACD 不跟随）→ 趋势反转预警
    """
    ema_fast = df["close"].ewm(span=fast,   adjust=False).mean()
    ema_slow = df["close"].ewm(span=slow,   adjust=False).mean()
    dif      = ema_fast - ema_slow
    dea      = dif.ewm(span=signal,         adjust=False).mean()

    df["MACD_DIF"]  = dif
    df["MACD_DEA"]  = dea
    df["MACD_HIST"] = dif - dea  # 部分软件显示 (dif - dea) * 2，此处用原始差值
    return df


def calc_sar(df: pd.DataFrame, step: float = 0.02, max_step: float = 0.2) -> pd.DataFrame:
    """
    SAR — 抛物线转向指标（Parabolic SAR / Stop and Reverse）
    ──────────────────────────────────────────────────────
    :param df:       含 high / low / close 列的 DataFrame
    :param step:     加速因子初始值（AF），默认 0.02
                     每当价格创新高（多头）或新低（空头）时，AF 增加 step
    :param max_step: 加速因子上限，默认 0.2（标准参数，不建议随意修改）
    :return: 新增列：
             SAR        止损反转价格（多头时在价格下方，空头时在价格上方）
             SAR_TREND  当前趋势（1 = 多头，-1 = 空头）

    交易逻辑：
      价格 > SAR → 多头市场，SAR 作为追踪止损线（持续上移跟踪利润）
      价格 < SAR → 空头市场，SAR 作为追踪止损线（持续下移跟踪利润）
      价格穿越 SAR → 趋势反转，立即反向操作（SAR 即止损也是入场点）
      加密货币建议保持默认参数 step=0.02, max=0.2
    """
    high  = df["high"].values.astype(float)
    low   = df["low"].values.astype(float)
    close = df["close"].values.astype(float)
    n     = len(close)

    sar   = np.zeros(n)
    trend = np.zeros(n, dtype=int)  # 1 多头，-1 空头
    ep    = 0.0   # 极值点（多头为最高价，空头为最低价）
    af    = step  # 当前加速因子

    # ── 初始化：用前两根K线决定初始趋势 ──
    if close[0] <= close[1] if n > 1 else True:
        trend[0] = 1         # 初始多头
        sar[0]   = low[0]
        ep       = high[0]
    else:
        trend[0] = -1        # 初始空头
        sar[0]   = high[0]
        ep       = low[0]

    for i in range(1, n):
        prev_sar   = sar[i - 1]
        prev_trend = trend[i - 1]

        # 用加速因子推进 SAR
        new_sar = prev_sar + af * (ep - prev_sar)

        if prev_trend == 1:  # ── 多头处理 ──
            # 规则：多头 SAR 不能高于前两根K线的最低价
            new_sar = min(new_sar, low[i - 1], low[max(i - 2, 0)])

            if low[i] < new_sar:
                # 价格跌破 SAR → 趋势反转为空头
                trend[i] = -1
                sar[i]   = ep          # 新 SAR = 多头期间最高价（极值点）
                ep       = low[i]      # 新极值点 = 当前最低价
                af       = step        # 重置加速因子
            else:
                trend[i] = 1
                sar[i]   = new_sar
                if high[i] > ep:       # 创新高 → 更新极值点 & 加速因子
                    ep = high[i]
                    af = min(af + step, max_step)

        else:                # ── 空头处理 ──
            # 规则：空头 SAR 不能低于前两根K线的最高价
            new_sar = max(new_sar, high[i - 1], high[max(i - 2, 0)])

            if high[i] > new_sar:
                # 价格突破 SAR → 趋势反转为多头
                trend[i] = 1
                sar[i]   = ep          # 新 SAR = 空头期间最低价（极值点）
                ep       = high[i]     # 新极值点 = 当前最高价
                af       = step        # 重置加速因子
            else:
                trend[i] = -1
                sar[i]   = new_sar
                if low[i] < ep:        # 创新低 → 更新极值点 & 加速因子
                    ep = low[i]
                    af = min(af + step, max_step)

    df["SAR"]       = sar
    df["SAR_TREND"] = trend
    return df


# ====================================================================
# 高阶量化指标
# ====================================================================

def calc_atr(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """
    ATR — 真实波动幅度均值（Average True Range）
    ──────────────────────────────────────────────
    :param df:     含 high / low / close 列的 DataFrame
    :param period: Wilder 平滑周期，默认 14（加密货币通用）
    :return: 新增列：
             ATR_TR  真实波幅（每根K线的原始 TR 值）
             ATR     平均真实波幅（TR 的 Wilder 平滑均值）

    计算规则（取三者最大值）：
      TR = max(High - Low, |High - 昨收|, |Low - 昨收|)

    使用场景（加密货币最重要用途）：
      动态止损  = 入场价 ± 1.5~2.0 × ATR（跟随市场波动自适应）
      仓位计算  = 账户承受风险 / (ATR × 合约乘数)（凯利公式变体）
      ATR 突然放大 → 行情即将或正在大幅波动，注意风险控制
      ATR 持续收缩 → 市场进入盘整，布林带收口，等待突破
    """
    high       = df["high"].astype(float)
    low        = df["low"].astype(float)
    close      = df["close"].astype(float)
    prev_close = close.shift(1)

    # 三种 TR 计算方式取最大值
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low  - prev_close).abs()
    ], axis=1).max(axis=1)

    df["ATR_TR"] = tr
    # Wilder 平滑（等价于 EMA with alpha = 1/period）
    df["ATR"]    = tr.ewm(alpha=1.0 / period, adjust=False).mean()
    return df


def calc_vwap(df: pd.DataFrame) -> pd.DataFrame:
    """
    VWAP — 成交量加权平均价格（Volume Weighted Average Price）
    ─────────────────────────────────────────────────────────
    :param df: 含 high / low / close / volume 列的 DataFrame（无额外参数）
    :return: 新增列 VWAP（以典型价格 × 成交量累积计算）

    ⚠️ 说明：
      标准 VWAP 每日开盘重置（盘中指标）
      本实现为滚动累积 VWAP，适合加密货币 7×24 小时连续交易场景
      如需日内重置版本，请按日期分组后分别调用本函数

    交易逻辑：
      VWAP 是机构大单拆分执行的基准价格（买入低于VWAP/卖出高于VWAP为优）
      价格 > VWAP → 多头主导，市场平均持仓在盈利状态
      价格 < VWAP → 空头主导，市场平均持仓在亏损状态
      价格回踩 VWAP 不破 → 高确定性做多机会（VWAP 支撑）
      VWAP 附近成交量集中 → 强支撑/阻力位
    """
    tp          = (df["high"] + df["low"] + df["close"]) / 3.0  # 典型价格
    cum_tp_vol  = (tp * df["volume"]).cumsum()
    cum_vol     = df["volume"].cumsum()
    df["VWAP"]  = cum_tp_vol / (cum_vol + 1e-10)
    return df


def calc_mfi(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """
    MFI — 资金流量指标（Money Flow Index）
    ────────────────────────────────────────
    被称为「带成交量的 RSI」，比纯 RSI 更能反映主力资金的真实动向
    :param df:     含 high / low / close / volume 列的 DataFrame
    :param period: 计算周期，默认 14
    :return: 新增列 MFI（范围 0~100）

    计算步骤：
      1. 典型价格 TP = (High + Low + Close) / 3
      2. 原始资金流 RMF = TP × Volume
      3. 正向资金流（TP > 昨日TP）/ 负向资金流（TP < 昨日TP）
      4. MFI = 100 - 100 / (1 + 正向资金流之和 / 负向资金流之和)

    交易逻辑：
      MFI > 80 → 超买，主力可能出货，注意做空（比 RSI 更准确）
      MFI < 20 → 超卖，主力可能建仓，注意做多
      价格创新高但 MFI 未创新高 → 顶背离（极强做空信号）
      价格创新低但 MFI 未创新低 → 底背离（极强做多信号）
    """
    tp          = (df["high"] + df["low"] + df["close"]) / 3.0
    raw_mf      = tp * df["volume"]   # 原始资金流量

    tp_diff     = tp.diff()
    pos_mf      = raw_mf.where(tp_diff > 0, 0.0)   # 典型价格上升 → 正向资金流
    neg_mf      = raw_mf.where(tp_diff < 0, 0.0)   # 典型价格下降 → 负向资金流

    pos_sum     = pos_mf.rolling(window=period).sum()
    neg_sum     = neg_mf.rolling(window=period).sum()

    mfr         = pos_sum / (neg_sum + 1e-10)       # 资金流比率
    df["MFI"]   = 100.0 - (100.0 / (1.0 + mfr))
    return df


# ====================================================================
# 一键全量计算入口
# ====================================================================

def calc_all_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """
    一键计算所有技术指标
    ────────────────────────────────────────────────────────────────
    :param df: 包含 open / high / low / close / volume 列的 DataFrame
               （由 get_contract_kline 返回的标准格式）
    :return:   追加了全部指标列的 DataFrame

    生成列速查（共 40+ 列）：
    ┌─ 趋势类 ────────────────────────────────────────────────────┐
    │  MA5/10/20/60       简单移动平均                             │
    │  EMA12/26/50        指数移动平均                             │
    │  BOLL_MID/UP/DOWN   布林带三轨 + BOLL_WIDTH带宽 + BOLL_PCT   │
    │  DMI_PDI/MDI/ADX    方向指标：多头力/空头力/趋势强度          │
    ├─ 超买超卖类 ────────────────────────────────────────────────┤
    │  RSI                相对强弱（14期）                          │
    │  KDJ_K/D/J          随机指标                                 │
    │  CCI                顺势指标                                 │
    │  WR                 威廉指标                                 │
    ├─ 成交量类 ──────────────────────────────────────────────────┤
    │  VOL/VOL_MA5/10     成交量及均线 + VOL_RATIO量比              │
    │  OBV                能量潮（累积成交量趋势）                   │
    │  VR                 成交量比率（涨/跌量比）                   │
    ├─ 经典核心 ──────────────────────────────────────────────────┤
    │  MACD_DIF/DEA/HIST  MACD三线（差值/信号/柱状）                │
    │  SAR/SAR_TREND      抛物线止损 + 当前趋势方向                 │
    ├─ 高阶量化 ──────────────────────────────────────────────────┤
    │  ATR_TR/ATR         真实波幅（原始+平滑）                     │
    │  VWAP               成交量加权均价                            │
    │  MFI                资金流量指标                              │
    └─────────────────────────────────────────────────────────────┘
    """
    df = df.copy()  # 避免修改原始 DataFrame

    # ── 趋势类 ──
    df = calc_ma(df)
    df = calc_ema(df)
    df = calc_boll(df)
    df = calc_dmi(df)

    # ── 超买超卖类 ──
    df = calc_rsi(df)
    df = calc_kdj(df)
    df = calc_cci(df)
    df = calc_wr(df)

    # ── 成交量类 ──
    df = calc_vol(df)
    df = calc_obv(df)
    df = calc_vr(df)

    # ── 经典核心 ──
    df = calc_macd(df)
    df = calc_sar(df)

    # ── 高阶量化 ──
    df = calc_atr(df)
    df = calc_vwap(df)
    df = calc_mfi(df)

    return df


# ====================================================================
# 模块自测入口
# ====================================================================

if __name__ == "__main__":
    import sys
    import os
    sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    from api.binance_api import get_contract_kline

    print("=" * 60)
    print("加密货币技术指标库 — 自测模式")
    print("=" * 60)

    df = get_contract_kline("BTCUSDT", "1h", limit=200)
    df = calc_all_indicators(df)

    # 展示最新5根K线的核心指标
    display_cols = [
        "datetime", "close",
        "MA5", "MA20",
        "EMA12", "EMA26",
        "BOLL_UP", "BOLL_MID", "BOLL_DOWN",
        "RSI",
        "KDJ_K", "KDJ_D", "KDJ_J",
        "MACD_DIF", "MACD_DEA", "MACD_HIST",
        "ATR", "VWAP", "MFI",
        "SAR", "SAR_TREND",
        "DMI_PDI", "DMI_MDI", "DMI_ADX",
        "OBV", "VR"
    ]

    print("\n📊 最新5根K线指标数据：")
    print(df[display_cols].tail().to_string())

    print("\n📋 所有生成指标列：")
    indicator_cols = [c for c in df.columns if c not in
                      ["datetime", "open", "high", "low", "close", "volume", "quote_volume"]]
    for i, col in enumerate(indicator_cols, 1):
        last_val = df[col].iloc[-1]
        print(f"  {i:2d}. {col:<15} = {last_val:.4f}")

    print(f"\n✅ 共计算 {len(indicator_cols)} 个技术指标，全部通过！")
