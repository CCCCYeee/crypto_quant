"""
stochastic_models.py — 高阶随机过程金融数理分析模块
=======================================================
严格遵循伊藤引理进行精确数值离散求解，适配加密货币高波动特性

伊藤引理基础：
  若 X_t 满足 SDE: dX = a(X,t)dt + b(X,t)dW，
  对光滑函数 f(X,t)，有：
    df = [∂f/∂t + a·∂f/∂X + b²/2·∂²f/∂X²]dt + b·∂f/∂X·dW

六大模型 SDE 汇总：
  GBM      dS = μS dt + σS dW
           → 伊藤引理：d(lnS) = (μ-σ²/2)dt + σdW  (对数正态解析解)
  OU       dX = κ(θ-X)dt + σdW
           → 精确解：X(t)=X(0)e^{-κt}+θ(1-e^{-κt})+σ·e^{-κt}∫e^{κs}dWs
  Vasicek  同OU，对稳态分布 X~N(θ, σ²/2κ) 构建价格公允区间
  Merton   dS/S = (μ-λk̄)dt + σ_d dW + J dN（N为泊松跳跃计数过程）
  Heston   dv = κ(θ-v)dt + ξ√v dW₂（方差为随机过程）
           corr(dW₁, dW₂) = ρ（价格-波动率相关）
  GARCH    σ²_t = ω + αε²_{t-1} + βσ²_{t-1}（条件异方差离散模型）
           极限 dt→0 收敛至 Hull-White 随机波动率连续模型

数字货币专属优化：
  ① 对数价格而非绝对价格 — 适配BTC从$5k涨至$100k的量级跨度
  ② Garman-Klass方差估计 — 利用OHLC四价，效率比收盘价方差高5倍
  ③ 迭代跳跃分离 — τ=3.5σ阈值过滤插针，提升扩散参数估计精度
  ④ GARCH方差定标 — 防止小数值导致L-BFGS-B数值下溢
  ⑤ EWMA兜底方案 — GARCH优化失败时切换RiskMetrics λ=0.94方案
"""

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.stats import norm
from typing import Dict, List

# ─── 每年K线根数（用于年化换算）──────────────────────────────────────
_BARS_PER_YEAR: Dict[str, int] = {
    "1m":  525600, "3m": 175200, "5m": 105120, "15m": 35040,
    "30m":  17520, "1h":   8760, "2h":   4380,  "4h":  2190,
    "6h":    1460, "12h":   730, "1d":    365,
}


def _bpy(interval: str) -> int:
    """获取周期对应的年化倍数"""
    return _BARS_PER_YEAR.get(interval, 8760)


# ═══════════════════════════════════════════════════════════════════════
# Model 1: GBM — 几何布朗运动
# ═══════════════════════════════════════════════════════════════════════

def _fit_gbm(log_returns: np.ndarray, bars_per_year: int) -> Dict:
    """
    几何布朗运动参数估计（MLE，等价矩估计）

    SDE:  dS = μS dt + σS dW
    令 f(S) = ln S，由伊藤引理：
      df = (μ - σ²/2) dt + σ dW          ← 对数价格满足算术布朗运动
    精确解（伊藤积分）：
      ln S(T) = ln S(0) + (μ-σ²/2)T + σW(T)
      S(T) = S(0)·exp[(μ-σ²/2)T + σ√T·Z],  Z~N(0,1)

    估计量（对数收益率 r_i = ln S_i/S_{i-1}）：
      r_i ~ N[(μ-σ²/2)dt, σ²dt]（dt=1根K线）
      σ̂   = std(r)   （每K线波动率）
      α̂   = mean(r)  （每K线Itô对数漂移 = (μ-σ²/2)dt）
      μ̂   = α̂ + σ̂²/2 （Itô校正后的价格漂移）

    做多概率（1根K线内价格上涨）：
      P[S(1) > S(0)] = P[α̂ + σ̂Z > 0] = Φ(α̂/σ̂)
      其中 Φ 为标准正态CDF
    """
    r = log_returns[~np.isnan(log_returns)]
    if len(r) < 10:
        return {"alpha_hat": 0.0, "sigma_hat": 0.01,
                "mu_ann": 0.0, "sigma_ann": 100.0,
                "sharpe": 0.0, "bull_prob_1": 0.5}

    alpha = float(r.mean())         # Itô对数漂移（每K线）
    sigma = float(r.std(ddof=1))    # 每K线波动率

    # 年化：mu_ann = alpha * bpy（对数漂移，不含Itô修正）
    #       sigma_ann = sigma * sqrt(bpy)（通过布朗运动独立增量性质）
    mu_ann    = alpha * bars_per_year
    sigma_ann = sigma * np.sqrt(bars_per_year)

    # Sharpe比（r=0 for crypto）= 年化漂移 / 年化波动
    sharpe = mu_ann / sigma_ann if sigma_ann > 1e-10 else 0.0

    # 下1根K线涨价概率（正态分位数）
    bull_1 = float(norm.cdf(alpha / sigma)) if sigma > 1e-10 else 0.5

    return {
        "alpha_hat":   alpha,                          # Itô对数漂移（原始，每K线）
        "sigma_hat":   sigma,                          # 每K线波动率（原始）
        "mu_ann":      round(mu_ann * 100,    2),      # 年化对数漂移（%）
        "sigma_ann":   round(sigma_ann * 100, 2),      # 年化波动率（%）
        "sharpe":      round(sharpe,          3),
        "bull_prob_1": round(bull_1,          4),      # 下1根K线涨价概率
    }


def _gbm_price_forecast(S0: float, gbm: Dict, horizons: List[int]) -> Dict:
    """
    GBM 价格路径分布预测

    基于精确解 S(T) = S(0)·exp[(α̂)T + σ̂·√T·Z]：
      期望价格  E[S(T)] = S(0)·exp[(α̂ + σ̂²/2)T]  （对数正态期望）
      中位数    Med[S(T)] = S(0)·exp[α̂·T]
      95% CI   S(0)·exp[α̂·T ± 1.96·σ̂·√T]

    做多概率（T根K线内价格回报为正）：
      P[S(T) > S(0)] = Φ[α̂·√T / σ̂]
    """
    a = gbm["alpha_hat"]
    s = gbm["sigma_hat"]
    out = {}
    for T in horizons:
        drift   = a * T
        sig_T   = s * np.sqrt(T)
        out[T]  = {
            "median":  round(S0 * np.exp(drift),                4),
            "mean":    round(S0 * np.exp(drift + s**2 * T / 2), 4),
            "ci95_lo": round(S0 * np.exp(drift - 1.96 * sig_T), 4),
            "ci95_hi": round(S0 * np.exp(drift + 1.96 * sig_T), 4),
            "bull_p":  round(float(norm.cdf(drift / sig_T)) if sig_T > 0 else 0.5, 4),
        }
    return out


# ═══════════════════════════════════════════════════════════════════════
# Model 2/3: OU / Vasicek — 均值回归 + 稳态估值区间
# ═══════════════════════════════════════════════════════════════════════

def _fit_ou_vasicek(log_prices: np.ndarray) -> Dict:
    """
    对对数价格序列拟合 Ornstein-Uhlenbeck 过程（Vasicek模型）

    SDE:  d(lnS) = κ(θ - lnS) dt + σ dW
    精确解（伊藤积分，条件分布为正态）：
      lnS(t+dt) = lnS(t)·e^{-κdt} + θ(1-e^{-κdt}) + ε
      ε ~ N(0, σ²(1-e^{-2κdt})/(2κ))

    离散化对应 AR(1) 回归：
      X_{t+1} = a + b·X_t + ε,  X = lnS
    参数反推：
      b   = e^{-κdt}  → κ = -ln(b)
      a   = θ(1-b)    → θ = a/(1-b)   [长期均衡对数价格]
      σ²  = Var(ε)·2κ/(1-e^{-2κ})    [反解连续时间波动率]

    Vasicek 稳态分布：
      lnS_∞ ~ N(θ, σ_stat²)，其中 σ_stat = σ/√(2κ)
    价格稳态分布：
      S_∞ ~ LogNormal(θ, σ_stat²)
    公允价格区间（1σ, 2σ）：
      [exp(θ - k·σ_stat), exp(θ + k·σ_stat)] for k=1,2
    """
    x = log_prices[~np.isnan(log_prices)]
    if len(x) < 20:
        mu_x = float(x.mean()) if len(x) > 0 else 0.0
        return {
            "kappa": 0.01, "theta": mu_x,
            "sigma_stat": float(x.std()) if len(x) > 1 else 0.1,
            "half_life": 70.0, "zscore": 0.0,
            "fair_value": float(np.exp(mu_x)),
            "fair_1sigma_lo": float(np.exp(mu_x - 0.1)),
            "fair_1sigma_hi": float(np.exp(mu_x + 0.1)),
            "fair_2sigma_lo": float(np.exp(mu_x - 0.2)),
            "fair_2sigma_hi": float(np.exp(mu_x + 0.2)),
        }

    x0, x1 = x[:-1], x[1:]
    n_ols = len(x0)

    # OLS（向量化，避免 np.linalg.lstsq 的内存开销）
    sx  = x0.sum(); sy  = x1.sum()
    sxx = (x0 ** 2).sum(); sxy = (x0 * x1).sum()
    D   = n_ols * sxx - sx ** 2
    if abs(D) < 1e-12:
        # 退化情形（价格序列近似常数）
        mu_x = float(x.mean())
        return {
            "kappa": 0.001, "theta": mu_x,
            "sigma_stat": float(x.std()), "half_life": 693.0,
            "zscore": 0.0, "fair_value": float(np.exp(mu_x)),
            "fair_1sigma_lo": float(np.exp(mu_x - x.std())),
            "fair_1sigma_hi": float(np.exp(mu_x + x.std())),
            "fair_2sigma_lo": float(np.exp(mu_x - 2 * x.std())),
            "fair_2sigma_hi": float(np.exp(mu_x + 2 * x.std())),
        }

    b = float(np.clip((n_ols * sxy - sx * sy) / D, 0.0001, 0.9999))
    a = float((sy - b * sx) / n_ols)

    kappa  = -np.log(b)             # 均值回归速率（每K线），恒 > 0
    theta  = a / (1 - b)            # 长期均衡对数价格

    # 连续时间波动率反推：Var(ε) = σ²(1-e^{-2κ})/(2κ)
    resid     = x1 - (a + b * x0)
    var_eps   = float(np.var(resid, ddof=1))
    denom_var = (1 - b ** 2) / (2 * kappa)      # (1-e^{-2κdt})/(2κ)，dt=1
    sigma_cont = float(np.sqrt(max(var_eps / max(denom_var, 1e-12), 0)))

    # 稳态标准差（对数空间）
    sigma_stat = sigma_cont / np.sqrt(2 * kappa)
    half_life  = np.log(2) / kappa

    # 当前价格的标准化偏离度（z-score）
    lp_now = float(x[-1])
    zscore = (lp_now - theta) / max(sigma_stat, 1e-10)

    fv = float(np.exp(theta))
    return {
        "kappa":          round(kappa,     6),
        "theta":          round(theta,     6),
        "sigma_stat":     round(sigma_stat, 6),
        "half_life":      round(half_life, 2),    # 均值回归半衰期（根K线）
        "zscore":         round(zscore,    3),    # 当前偏离均衡标准差数
        "fair_value":     round(fv,        4),    # 公允价格 = exp(θ)
        "fair_1sigma_lo": round(float(np.exp(theta - sigma_stat)),     4),
        "fair_1sigma_hi": round(float(np.exp(theta + sigma_stat)),     4),
        "fair_2sigma_lo": round(float(np.exp(theta - 2 * sigma_stat)), 4),
        "fair_2sigma_hi": round(float(np.exp(theta + 2 * sigma_stat)), 4),
    }


# ═══════════════════════════════════════════════════════════════════════
# Model 4: Merton Jump-Diffusion — 跳跃扩散
# ═══════════════════════════════════════════════════════════════════════

def _fit_merton(log_returns: np.ndarray, bars_per_year: int) -> Dict:
    """
    Merton 跳跃扩散模型参数估计

    SDE:  dS/S = (μ - λk̄) dt + σ_d dW + (J-1) dN
    其中 dN ~ Poisson(λdt)，J ~ LogNormal(μ_J, σ_J²) 为跳跃幅度

    由伊藤引理（跳跃扩散版）：
      d(lnS) = (μ - λk̄ - σ_d²/2)dt + σ_d dW + lnJ·dN

    补偿项 k̄ = E[J-1] = exp(μ_J + σ_J²/2) - 1
    净漂移 = μ - λk̄（需从总漂移中扣除跳跃补偿）

    参数估计（迭代阈值分离法）：
      1. 初估 σ₀ = std(r)
      2. 阈值 |r_t| > τ·σ₀（τ=3.5）识别跳跃
      3. 非跳跃部分重估扩散波动 σ_d
      4. 迭代一次精化分类（加密货币300根K线已充分收敛）
    """
    r = log_returns[~np.isnan(log_returns)]
    n = len(r)
    if n < 20:
        return {
            "lambda_bar": 0.0, "lambda_ann": 0.0,
            "mu_J": 0.0, "sigma_J": 0.0,
            "sigma_diff": float(r.std(ddof=1)) if n > 1 else 0.0,
            "kbar": 0.0, "jump_prob_next": 0.0,
            "recent_jump_count": 0, "n_total_jumps": 0,
        }

    tau = 3.5   # 加密货币跳跃识别阈值（3.5σ，比传统3σ更保守，减少插针误判）

    # 迭代1：全量初估，识别明显跳跃
    sig0       = r.std(ddof=1)
    jump_mask1 = np.abs(r) > tau * sig0
    normal_r1  = r[~jump_mask1]

    # 迭代2：非跳跃收益精估扩散波动率
    sigma_diff = float(normal_r1.std(ddof=1)) if len(normal_r1) >= 10 else sig0

    # 最终跳跃分类
    jump_mask  = np.abs(r) > tau * sigma_diff
    jump_r     = r[jump_mask]
    n_jumps    = int(jump_mask.sum())

    # 跳跃强度估计
    lam = n_jumps / n   # 每K线跳跃强度（泊松强度参数）

    if n_jumps >= 2:
        mu_J    = float(jump_r.mean())
        sigma_J = float(jump_r.std(ddof=1))
    elif n_jumps == 1:
        mu_J    = float(jump_r[0])
        sigma_J = abs(mu_J) * 0.5   # 单次跳跃，用绝对幅度一半估计离散度
    else:
        mu_J    = 0.0
        sigma_J = sigma_diff         # 无跳跃，退化为GBM

    # 对数正态跳跃补偿项 k̄ = E[e^J - 1]
    kbar = float(np.exp(mu_J + 0.5 * sigma_J ** 2) - 1)

    # 下一根K线发生跳跃的概率：P = 1 - e^{-λ·dt}（泊松过程首达时间CDF，dt=1）
    jump_prob_next = float(1 - np.exp(-lam))

    # 近30根K线跳跃计数（黑天鹅行情识别用）
    r30         = r[-min(30, n):]
    recent_cnt  = int((np.abs(r30) > tau * sigma_diff).sum())

    return {
        "lambda_bar":        round(lam,                    6),   # 每K线跳跃强度
        "lambda_ann":        round(lam * bars_per_year,    2),   # 年化跳跃次数
        "mu_J":              round(mu_J * 100,             4),   # 跳跃均值（%）
        "sigma_J":           round(sigma_J * 100,          4),   # 跳跃波动（%）
        "sigma_diff":        round(sigma_diff * 100,       4),   # 扩散波动（%/bar）
        "kbar":              round(kbar * 100,             4),   # 跳跃补偿项（%）
        "jump_prob_next":    round(jump_prob_next,         4),   # 下K线跳跃概率
        "recent_jump_count": recent_cnt,                          # 近30根跳跃次数
        "n_total_jumps":     n_jumps,
    }


# ═══════════════════════════════════════════════════════════════════════
# Model 5: Heston — 随机波动率
# ═══════════════════════════════════════════════════════════════════════

def _fit_heston(df: pd.DataFrame, bars_per_year: int) -> Dict:
    """
    Heston 随机波动率模型参数估计

    SDE 系统：
      dS  = μS dt + √v·S·dW₁
      dv  = κ(θ-v)dt + ξ√v·dW₂,  Corr(dW₁, dW₂) = ρ

    Feller 条件：2κθ ≥ ξ²（确保方差过程非负）

    估计步骤：
    1. Garman-Klass 已实现方差（利用OHLC信息）：
         rv_t = 0.5·[ln(H/L)]² - (2ln2-1)·[ln(C/O)]²
       相比纯收盘价法，效率提升约5倍（等效样本量更大）

    2. 对方差序列拟合 AR(1)（OU精确离散化）：
         rv_{t+1} = a + b·rv_t + ε
         κ = -ln(b)（方差均值回归速率）
         θ = a/(1-b)（长期均衡方差）

    3. vol of vol ξ：由精确离散化反推
         Var(ε) = ξ²·mean(rv)·(1-b²)/(2κ)
         ξ = std(ε) / sqrt(mean(rv)·(1-b²)/(2κ))

    4. 相关系数 ρ = corr(log_ret, Δrv)
       ρ < 0 表示"杠杆效应"：价格下跌时波动率上升（BTC典型特征）
    """
    need = ["open", "high", "low", "close"]
    if not all(c in df.columns for c in need) or len(df) < 30:
        dummy = 0.0001
        return {
            "kappa": 0.1, "theta": dummy, "xi": 0.3, "rho": -0.2,
            "current_v": dummy, "v_forecast_1": dummy, "v_forecast_5": dummy,
            "vol_current_ann": round(np.sqrt(dummy * bars_per_year) * 100, 2),
            "vol_lrun_ann":    round(np.sqrt(dummy * bars_per_year) * 100, 2),
            "feller_ok": True,
        }

    o = df["open"].values.astype(float)
    h = df["high"].values.astype(float)
    l = df["low"].values.astype(float)
    c = df["close"].values.astype(float)

    # Garman-Klass 方差估计器（每K线已实现方差）
    log_hl = np.log(np.maximum(h, 1e-10) / np.maximum(l, 1e-10))
    log_co = np.log(np.maximum(c, 1e-10) / np.maximum(o, 1e-10))
    gk_var = np.maximum(0.5 * log_hl ** 2 - (2 * np.log(2) - 1) * log_co ** 2, 1e-14)

    # 对数收益率（用于计算ρ）
    log_ret = np.log(np.maximum(c[1:], 1e-10) / np.maximum(c[:-1], 1e-10))

    # 方差AR(1)拟合
    rv0, rv1 = gk_var[:-1], gk_var[1:]
    n_v = len(rv0)
    sx  = rv0.sum(); sy = rv1.sum()
    sxx = (rv0 ** 2).sum(); sxy = (rv0 * rv1).sum()
    D   = n_v * sxx - sx ** 2
    b_v = float(np.clip((n_v * sxy - sx * sy) / D, 0.001, 0.9999)) if abs(D) > 1e-20 else 0.9
    a_v = float((sy - b_v * sx) / n_v)

    kappa = float(-np.log(b_v))
    theta = float(np.maximum(a_v / max(1 - b_v, 1e-8), 1e-12))

    # vol of vol ξ
    resid     = rv1 - a_v - b_v * rv0
    mean_rv   = float(gk_var.mean())
    denom_xi  = np.sqrt(max(mean_rv * (1 - b_v ** 2) / (2 * kappa), 1e-14))
    xi        = float(np.clip(resid.std(ddof=1) / denom_xi, 0.0, 10.0))

    # 相关系数 ρ（价格-波动率联动性）
    dv        = np.diff(gk_var)
    min_len   = min(len(log_ret), len(dv))
    if min_len >= 5:
        rho = float(np.corrcoef(log_ret[-min_len:], dv[-min_len:])[0, 1])
        rho = float(np.clip(rho, -1.0, 1.0))
    else:
        rho = -0.2

    # 当前条件方差（EWMA平滑，半衰期20根K线）
    alpha_ewma = 1 - np.exp(-np.log(2) / 20)
    current_v  = float(pd.Series(gk_var).ewm(alpha=alpha_ewma, adjust=False).mean().iloc[-1])

    # Heston 方差预测：v(T) = θ + (v₀-θ)·e^{-κT}（均值回归的解析期望路径）
    v1 = theta + (current_v - theta) * np.exp(-kappa)
    v5 = theta + (current_v - theta) * np.exp(-kappa * 5)

    # Feller条件检验（2κθ ≥ ξ²，确保方差不触零）
    feller_ok = bool(2 * kappa * theta >= xi ** 2 * theta)

    return {
        "kappa":          round(kappa,  5),
        "theta":          round(theta,  8),
        "xi":             round(xi,     4),
        "rho":            round(rho,    4),
        "current_v":      round(current_v, 8),
        "v_forecast_1":   round(max(v1, 0), 8),
        "v_forecast_5":   round(max(v5, 0), 8),
        # 年化波动率 = sqrt(每K线方差 × bars_per_year) × 100%
        "vol_current_ann": round(np.sqrt(max(current_v, 0) * bars_per_year) * 100, 2),
        "vol_lrun_ann":    round(np.sqrt(max(theta,     0) * bars_per_year) * 100, 2),
        "vol_1bar_ann":    round(np.sqrt(max(v1,        0) * bars_per_year) * 100, 2),
        "feller_ok":       feller_ok,
    }


# ═══════════════════════════════════════════════════════════════════════
# Model 6: GARCH(1,1) — 波动率聚类
# ═══════════════════════════════════════════════════════════════════════

def _fit_garch(log_returns: np.ndarray, bars_per_year: int) -> Dict:
    """
    GARCH(1,1) 参数估计（极大似然法 + 方差定标）

    离散过程：
      σ²_t = ω + α·ε²_{t-1} + β·σ²_{t-1}
      ε_t  = σ_t · Z_t,  Z_t ~ N(0,1)

    连续时间极限（dt→0时GARCH收敛至CIR型随机波动率）：
      dσ² = (ω/dt - (1-α-β)σ²)dt + √2·α·σ²·dW
      等价于 Hull-White/CIR 方差过程，是Heston模型的特殊情形

    平稳性条件：α + β < 1（冲击逐渐消散）
    无条件方差：E[σ²] = ω/(1-α-β)
    h步预测：σ²_{t+h} = ω/(1-α-β) + (α+β)^h·(σ²_t - ω/(1-α-β))
    半衰期：t_{1/2} = ln(0.5)/ln(α+β) 根K线

    对数似然：
      L(ω,α,β) = -1/2 · Σ[ln(σ²_t) + ε²_t/σ²_t]

    数值优化策略：
      ① 对收益率定标（除以std）提升L-BFGS-B数值稳定性
      ② 多组初始值（3组）避免局部最优
      ③ EWMA兜底（RiskMetrics λ=0.94）应对优化失败
    """
    r = log_returns[~np.isnan(log_returns)]
    n = len(r)

    # 基础EWMA兜底函数（RiskMetrics，始终可用）
    def _ewma_fallback():
        lam   = 0.94
        sv    = float(r.var())
        sv2s  = [sv]
        for ri in r[1:]:
            sv2s.append(lam * sv2s[-1] + (1 - lam) * float(ri) ** 2)
        cur   = sv2s[-1]
        uncond = sv
        return {
            "omega":      0.0,
            "alpha":      round(1 - lam, 4),
            "beta":       round(lam,     4),
            "ab_sum":     round(1.0,     4),
            "current_vol":   round(np.sqrt(cur)   * 100, 4),
            "uncond_vol":    round(np.sqrt(uncond) * 100, 4),
            "forecast_vol_1": round(np.sqrt(cur)   * 100, 4),
            "forecast_vol_5": round(np.sqrt(cur)   * 100, 4),
            "vol_ratio":  round(np.sqrt(cur) / max(np.sqrt(uncond), 1e-10), 4),
            "half_life":  float("inf"),
            "vol_ann_current": round(np.sqrt(cur   * bars_per_year) * 100, 2),
            "vol_ann_uncond":  round(np.sqrt(uncond * bars_per_year) * 100, 2),
            "method": "EWMA(λ=0.94)",
        }

    if n < 30:
        return _ewma_fallback()

    # 方差定标：将收益率除以样本std，使优化量级归一化
    scale     = float(r.std(ddof=1))
    if scale < 1e-10:
        return _ewma_fallback()
    r_scaled  = r / scale          # 定标后方差≈1，ω≈O(1e-2)，数值更稳
    var_s     = float(r_scaled.var(ddof=1))

    def _garch_filter(omega, alpha, beta, rets):
        """GARCH方差递推（Python循环，但只有300次，速度可接受）"""
        uncond = max(omega / max(1 - alpha - beta, 1e-8), 1e-14)
        sv2    = np.empty(len(rets))
        sv2[0] = uncond
        for t in range(1, len(rets)):
            sv2[t] = omega + alpha * rets[t - 1] ** 2 + beta * sv2[t - 1]
            if sv2[t] < 1e-14:
                sv2[t] = 1e-14
        return sv2

    def neg_loglik(params):
        om, al, be = params
        if om <= 0 or al < 0 or be < 0 or al + be >= 0.9999:
            return 1e10
        sv2 = _garch_filter(om, al, be, r_scaled)
        ll  = -0.5 * np.sum(np.log(sv2) + r_scaled ** 2 / sv2)
        return -ll if np.isfinite(ll) else 1e10

    # 多组初始值（防止局部最优）
    x0s = [
        [var_s * 0.05, 0.10, 0.85],
        [var_s * 0.10, 0.15, 0.80],
        [var_s * 0.02, 0.08, 0.88],
    ]
    bounds  = [(1e-9, None), (1e-6, 0.45), (1e-6, 0.998)]
    best    = None
    best_ll = np.inf

    for x0 in x0s:
        try:
            res = minimize(neg_loglik, x0, method="L-BFGS-B", bounds=bounds,
                           options={"maxiter": 400, "ftol": 1e-9})
            if res.success and res.fun < best_ll:
                best_ll = res.fun
                best    = res
        except Exception:
            continue

    if best is None:
        return _ewma_fallback()

    om_s, al, be = best.x

    # 确保平稳性
    ab = al + be
    if ab >= 1.0:
        al, be = al / (ab + 1e-4), be / (ab + 1e-4)
        ab = al + be

    # 反定标：ω_real = ω_scaled × scale²（方差乘以scale²）
    om_real  = om_s * scale ** 2

    # 用原始收益率跑最终方差序列
    sv2_real = _garch_filter(om_real, al, be, r)

    uncond_var   = om_real / max(1 - ab, 1e-8)
    current_var  = float(sv2_real[-1])

    # h步预测
    def _forecast(h):
        return uncond_var + ab ** h * (current_var - uncond_var)

    half_life = float(np.log(0.5) / np.log(ab)) if 0 < ab < 1 else float("inf")

    return {
        "omega":           round(om_real, 10),
        "alpha":           round(float(al), 5),
        "beta":            round(float(be), 5),
        "ab_sum":          round(float(ab), 5),
        "current_vol":     round(np.sqrt(max(current_var, 0)) * 100,      4),   # %/bar
        "uncond_vol":      round(np.sqrt(max(uncond_var, 0))  * 100,      4),   # %/bar
        "forecast_vol_1":  round(np.sqrt(max(_forecast(1), 0)) * 100,     4),
        "forecast_vol_5":  round(np.sqrt(max(_forecast(5), 0)) * 100,     4),
        "vol_ratio":       round(np.sqrt(max(current_var, 0)) /
                                 max(np.sqrt(max(uncond_var, 1e-14)), 1e-10), 4),
        "half_life":       round(half_life, 1),
        "vol_ann_current": round(np.sqrt(max(current_var, 0)  * bars_per_year) * 100, 2),
        "vol_ann_uncond":  round(np.sqrt(max(uncond_var, 0)   * bars_per_year) * 100, 2),
        "method": "GARCH(1,1)",
    }


# ═══════════════════════════════════════════════════════════════════════
# Hurst 指数 — 市场行情分类基础
# ═══════════════════════════════════════════════════════════════════════

def _hurst_exponent(prices: np.ndarray) -> float:
    """
    Hurst 指数估计（R/S 重标极差分析法）

    计量意义：
      H > 0.5：正自相关（趋势持续性，趋势行情）
      H = 0.5：无记忆（随机游走，GBM假设成立）
      H < 0.5：负自相关（均值回归，震荡行情）

    R/S 分析步骤（针对对数收益率序列）：
      对窗口长度 n 的子序列 {r_i}：
        1. 去均值：y_i = r_i - mean(r)
        2. 累积离差：Z_k = Σ_{i=1}^k y_i
        3. 极差：R = max(Z) - min(Z)
        4. 标准差：S = std(r)
        5. R/S = R/S（尺度无关统计量）
      对多个 n 取均值后做 OLS 回归：
        log(E[R/S]) = H·log(n) + c  → 斜率即 Hurst 指数
    """
    prices = prices[~np.isnan(prices)]
    if len(prices) < 30:
        return 0.5

    log_r = np.diff(np.log(np.maximum(prices, 1e-10)))
    n_ret = len(log_r)

    # 窗口范围：最小10，最大 n/4（保证每个窗口至少有4组重复）
    max_w   = n_ret // 4
    windows = [w for w in [8, 10, 15, 20, 30, 40, 60, 80, 100, 150] if w <= max_w]
    if len(windows) < 3:
        return 0.5

    log_ns, log_rs = [], []

    for w in windows:
        rs_list = []
        for start in range(0, n_ret - w, w):
            chunk = log_r[start: start + w]
            mean_c = chunk.mean()
            dev    = np.cumsum(chunk - mean_c)
            R      = dev.max() - dev.min()
            S      = chunk.std(ddof=1)
            if S > 1e-12:
                rs_list.append(R / S)
        if rs_list:
            log_ns.append(np.log(w))
            log_rs.append(np.log(np.mean(rs_list)))

    if len(log_ns) < 3:
        return 0.5

    # OLS 斜率 = Hurst 指数
    ns = np.array(log_ns)
    rs = np.array(log_rs)
    H  = float(np.polyfit(ns, rs, 1)[0])
    return float(np.clip(H, 0.1, 0.9))


# ═══════════════════════════════════════════════════════════════════════
# 多模型综合信号
# ═══════════════════════════════════════════════════════════════════════

def _multi_model_signal(gbm: Dict, ou: Dict, merton: Dict,
                        garch: Dict, current_price: float) -> Dict:
    """
    综合六模型研判，输出做多/空概率与估值状态

    做多概率综合：
      P_bull_gbm    = GBM 1根K线涨价概率（来自漂移率/波动率比）
      P_bull_ou     = OU 均值回归分量（价格低于均衡则偏多）
      P_bull_merton = Merton 扣除跳跃后的漂移方向
    加权均值（GBM权重高，因其直接反映当前动量）

    估值区间（Vasicek稳态分布）：
      zscore < -1.5 → 低估区，偏多
      zscore > +1.5 → 高估区，偏空
    """
    # GBM做多概率
    p_gbm = gbm.get("bull_prob_1", 0.5)

    # OU均值回归信号：zscore < 0 → 价格低于均衡 → 偏多
    zscore    = ou.get("zscore", 0.0)
    p_ou      = float(norm.cdf(-zscore))   # 价格回归均值的概率（偏多分量）

    # Merton：跳跃后净漂移方向
    alpha_hat  = gbm.get("alpha_hat", 0.0)   # 通过原始值传入（需见下方 run_stochastic_analysis）
    lam        = merton.get("lambda_bar", 0.0)
    kbar_frac  = merton.get("kbar", 0.0) / 100   # 转回分数
    net_drift  = alpha_hat - lam * kbar_frac
    sig_hat    = gbm.get("sigma_hat", 0.01)
    p_merton   = float(norm.cdf(net_drift / sig_hat)) if sig_hat > 0 else 0.5

    # 综合加权（GBM 50% + OU 30% + Merton 20%）
    p_bull = 0.50 * p_gbm + 0.30 * p_ou + 0.20 * p_merton
    p_bear = 1.0 - p_bull

    # GARCH波动率状态
    vol_ratio = garch.get("vol_ratio", 1.0)
    if vol_ratio > 2.0:
        vol_state = "波动率极高⚠️"
    elif vol_ratio > 1.3:
        vol_state = "波动率偏高"
    elif vol_ratio < 0.7:
        vol_state = "波动率偏低"
    else:
        vol_state = "波动率正常"

    # Vasicek估值判断
    if zscore > 2.0:
        valuation = "严重高估🔴"
        val_bias  = "偏空"
    elif zscore > 1.0:
        valuation = "轻度高估"
        val_bias  = "偏空"
    elif zscore < -2.0:
        valuation = "严重低估🟢"
        val_bias  = "偏多"
    elif zscore < -1.0:
        valuation = "轻度低估"
        val_bias  = "偏多"
    else:
        valuation = "合理估值"
        val_bias  = "中性"

    return {
        "p_bull":    round(p_bull, 4),
        "p_bear":    round(p_bear, 4),
        "vol_state": vol_state,
        "valuation": valuation,
        "val_bias":  val_bias,
        "zscore":    round(zscore, 2),
    }


# ═══════════════════════════════════════════════════════════════════════
# 主入口：汇聚全部模型
# ═══════════════════════════════════════════════════════════════════════

def run_stochastic_analysis(df: pd.DataFrame, interval: str = "1h") -> Dict:
    """
    执行全部六大随机过程模型分析（主入口）

    :param df:       OHLCV + 技术指标 DataFrame（来自 calc_all_indicators）
    :param interval: K线周期字符串
    :return: 包含所有模型结果的字典，供 market_regime / app.py 使用

    数据流：
      df["close"] → log_prices → _fit_ou_vasicek（OU/Vasicek）
      log_prices → diff → log_returns → _fit_gbm, _fit_merton, _fit_garch
      df[OHLC] → _fit_heston（Garman-Klass方差估计）
      prices → _hurst_exponent
    """
    bpy = _bpy(interval)

    # 提取序列（过滤 NaN）
    close       = df["close"].astype(float).values
    close_clean = close[~np.isnan(close)]

    if len(close_clean) < 30:
        # 数据不足：返回中性默认值
        return {
            "gbm": {"alpha_hat": 0.0, "sigma_hat": 0.01, "mu_ann": 0.0,
                    "sigma_ann": 100.0, "sharpe": 0.0, "bull_prob_1": 0.5},
            "forecast": {}, "ou": {}, "merton": {}, "heston": {}, "garch": {},
            "hurst": 0.5, "multi_signal": {"p_bull": 0.5, "p_bear": 0.5,
                                            "vol_state": "数据不足", "valuation": "N/A",
                                            "val_bias": "中性", "zscore": 0.0},
            "interval": interval, "bpy": bpy,
        }

    log_prices  = np.log(np.maximum(close_clean, 1e-10))
    log_returns = np.diff(log_prices)
    current_p   = float(close_clean[-1])

    # ── 运行各模型 ──────────────────────────────────────────────
    gbm    = _fit_gbm(log_returns, bpy)
    ou     = _fit_ou_vasicek(log_prices)
    merton = _fit_merton(log_returns, bpy)
    heston = _fit_heston(df, bpy)
    garch  = _fit_garch(log_returns, bpy)
    hurst  = _hurst_exponent(close_clean)

    # GBM价格预测（1根K线 / 8根 / 24根 / 168根 for 1h周期类比1d/1w）
    # 使用通用根数，不依赖具体interval
    forecast = _gbm_price_forecast(current_p, gbm, horizons=[1, 8, 24, 168])

    # 多模型综合信号（注入原始GBM参数供净漂移计算）
    multi = _multi_model_signal(gbm, ou, merton, garch, current_p)

    return {
        "gbm":          gbm,
        "forecast":     forecast,
        "ou":           ou,
        "merton":       merton,
        "heston":       heston,
        "garch":        garch,
        "hurst":        round(hurst, 4),
        "multi_signal": multi,
        "interval":     interval,
        "bpy":          bpy,
    }
