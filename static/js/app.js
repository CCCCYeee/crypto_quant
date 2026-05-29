/**
 * app.js — 应用主控制器
 * =====================================================
 * 职责：
 *   ① 参数收集与 API 调用（/api/analyze）
 *   ② 图表数据驱动（调用 Chart 模块）
 *   ③ 顶部状态栏实时更新
 *   ④ 六大底部面板渲染（情绪/信号/计划/随机/网格/报告）
 *   ⑤ WebSocket 价格流与入场区间监控
 *   ⑥ 弹窗提醒 + Web Audio 音效
 *   ⑦ 叠加层切换按钮联动
 */

const App = (() => {

  // ── 应用状态 ──────────────────────────────────────────
  let _result    = null;  // 最新分析结果
  let _ws        = null;  // WebSocket 实例
  let _wsActive  = false;
  let _alertQueue = [];   // 待展示的入场提醒队列

  // ── v3.3 K线数量配置（与 data_fetcher.py INTERVAL_LIMIT_CONFIG 保持一致）
  // 前端直接使用本地配置表，避免每次周期切换都发起 HTTP 请求
  const _INTERVAL_LIMIT_CFG = {
    '1d':  { default: 5000, max: 10000 },
    '3d':  { default: 2000, max: 5000  },
    '1w':  { default: 1000, max: 3000  },
    '12h': { default: 2000, max: 5000  },
    '6h':  { default: 2000, max: 5000  },
    '4h':  { default: 2000, max: 5000  },
    '2h':  { default: 2000, max: 5000  },
    '1h':  { default: 2000, max: 5000  },
    '30m': { default: 1500, max: 5000  },
    '15m': { default: 1000, max: 3000  },
    '5m':  { default: 500,  max: 2000  },
    '3m':  { default: 500,  max: 2000  },
    '1m':  { default: 300,  max: 2000  },
  };
  const _DEFAULT_LIMIT_CFG = { default: 300, max: 10000 };

  // ── v2.1 告警开关 & 防抖控制 ───────────────────────────
  // localStorage 持久化 key（刷新后保留用户设置）
  const _ALERT_STORAGE_KEY = 'qs_alert_enabled';
  // 同方向报警冷却期：5 分钟内不重复弹窗
  const _ALERT_COOLDOWN_MS = 5 * 60 * 1000;
  // 默认开启（首次访问或未写入 storage 时）
  let _alertEnabled  = localStorage.getItem(_ALERT_STORAGE_KEY) !== 'false';
  // 记录各方向上次实际触发的时间戳，用于冷却判断
  let _lastAlertAt   = { long: 0, short: 0 };
  // 上次向服务端注册告警的计划特征串，价位未变则跳过重注册
  // 避免重置服务端 triggered 标志，从根本上消除重复触发
  let _lastPlanKey   = '';

  // Web Audio 上下文（懒初始化，需要用户手势后才能创建）
  let _audioCtx  = null;

  // ── 读取 UI 参数 ────────────────────────────────────
  function _params() {
    const symbol   = document.getElementById('symbol-select').value;
    const interval = document.querySelector('.int-btn.active')?.dataset.interval || '1h';
    const funds    = parseFloat(document.getElementById('total-funds').value) || 10000;
    const lev      = parseFloat(document.getElementById('leverage').value) || 5;
    const riskPct  = parseFloat(document.getElementById('risk-pct').value) / 100 || 0.02;
    // v3.3：支持自定义 limit（选 "0" 时读取自定义输入框）
    // v3.4：client-side 校验：最小 100，最大受当前周期上限约束
    const limitSel = document.getElementById('limit-select').value;
    const _lCfg   = _INTERVAL_LIMIT_CFG[interval] || _DEFAULT_LIMIT_CFG;
    const _rawLim = limitSel === '0'
      ? (parseInt(document.getElementById('limit-custom-input')?.value) || 300)
      : (parseInt(limitSel) || 300);
    const limit   = Math.max(100, Math.min(_rawLim, _lCfg.max));
    return { symbol, interval, total_funds: funds, leverage: lev, risk_pct: riskPct, limit };
  }

  // ── v3.3 根据周期更新 K线根数提示与默认值 ─────────────────
  function _updateLimitDefaults(interval) {
    const cfg     = _INTERVAL_LIMIT_CFG[interval] || _DEFAULT_LIMIT_CFG;
    const hintEl  = document.getElementById('limit-max-hint');
    const selEl   = document.getElementById('limit-select');
    const customEl = document.getElementById('limit-custom-input');

    // 更新提示文字
    if (hintEl) {
      hintEl.textContent = `（最大 ${cfg.max.toLocaleString()} 根）`;
    }

    // 更新自定义输入框的 max 属性
    if (customEl) {
      customEl.max = cfg.max;
      if (parseInt(customEl.value) > cfg.max) {
        customEl.value = cfg.max;
        const hint2 = document.getElementById('limit-custom-hint');
        if (hint2) hint2.textContent = `⚠️ 已自动调整为当前周期上限 ${cfg.max}`;
      }
    }

    // 若当前选中的预设值超出该周期上限，切换到该周期默认值
    if (selEl && selEl.value !== '0') {
      const cur = parseInt(selEl.value);
      if (cur > cfg.max) {
        // 找到最近不超过 max 的选项
        const opts = Array.from(selEl.options).filter(o => o.value !== '0');
        const best = opts.filter(o => parseInt(o.value) <= cfg.max).pop();
        if (best) selEl.value = best.value;
      }
    }
  }

  // ── 辅助：格式化价格 ─────────────────────────────────
  function _fmtPrice(v, dec = 4) {
    if (v == null || isNaN(v)) return '--';
    return '$' + parseFloat(v).toLocaleString('en-US', {
      minimumFractionDigits: dec,
      maximumFractionDigits: dec,
    });
  }
  function _fmtNum(v, dec = 2) {
    if (v == null || isNaN(v)) return '--';
    return parseFloat(v).toFixed(dec);
  }
  function _fmtPct(v, dec = 2) {
    if (v == null || isNaN(v)) return '--';
    return (v >= 0 ? '+' : '') + parseFloat(v).toFixed(dec) + '%';
  }
  function _clr(v, pos = true) {
    if (v == null) return '';
    const up = pos ? v > 0 : v < 0;
    return up ? 'color:var(--green)' : v === 0 ? '' : 'color:var(--red)';
  }
  function _badge(text, type) {
    return `<span class="badge badge-${type}">${text}</span>`;
  }

  // ══════════════════════════════════════════════════════
  // CORE: 执行全量分析
  // ══════════════════════════════════════════════════════

  async function analyze(isRefresh = false) {
    const p = _params();
    _showLoading(isRefresh ? '正在刷新行情数据…' : `正在获取 ${p.symbol} ${p.interval} 行情并计算指标…`);

    // 更新顶部品种标签
    document.getElementById('tb-symbol').textContent = p.symbol;

    try {
      const resp = await fetch('/api/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(p),
      });
      const json = await resp.json();

      if (!json.ok) {
        _hideLoading();
        _showError(json.error || '分析失败，请检查网络');
        return;
      }

      _result = json.data;
      _render(_result);

      // 同步 WebSocket 监控品种
      if (_ws && _ws.readyState === WebSocket.OPEN) {
        _ws.send(JSON.stringify({ cmd: 'set_symbol', symbol: p.symbol }));
        // 注册入场区间提醒
        _registerPlanAlerts(_result.plan);
      }

    } catch (err) {
      _hideLoading();
      _showError('网络请求失败：' + err.message);
    }
  }

  // ══════════════════════════════════════════════════════
  // RENDER: 驱动所有 UI 区域
  // ══════════════════════════════════════════════════════

  function _render(d) {
    _hideLoading();

    // 图表数据
    const ovl = Chart.overlays;
    Chart.setData(d.chart, ovl);
    Chart.setPriceLines(d.sr, d.plan, ovl.sr);

    // 各区域
    _renderTopBar(d);
    _renderSentiment(d);
    _renderSignal(d);
    _renderPlan(d);
    _renderStoch(d);
    _renderGrid(d);
    _renderReport(d);

    // 更新时间
    document.getElementById('update-ts').textContent = d.timestamp || '';
    document.getElementById('last-update').textContent = '更新：' + (d.timestamp || '');
  }

  // ── 顶部状态栏 ───────────────────────────────────────
  function _renderTopBar(d) {
    const tk    = d.ticker   || {};
    const fng   = d.fng      || {};
    const fund  = d.funding  || {};
    const price = tk.price   ?? d.last_price;
    const chg   = tk.price_change_pct ?? 0;
    const fr    = (fund.funding_rate ?? 0) * 100;
    const lsr   = d.ls_ratio ?? 1;
    const oiM   = (d.oi_usd  ?? 0) / 1e6;
    const btct  = d.btc_trend ?? 'N/A';

    // 价格
    const priceEl = document.getElementById('tb-price');
    priceEl.textContent  = price ? '$' + parseFloat(price).toLocaleString('en-US', {minimumFractionDigits: 2}) : '--';
    priceEl.style.color  = chg >= 0 ? 'var(--green)' : 'var(--red)';

    const chgEl = document.getElementById('tb-change');
    chgEl.textContent = _fmtPct(chg);
    chgEl.style.color = chg >= 0 ? 'var(--green)' : 'var(--red)';

    // 指标芯片
    const metricsEl = document.getElementById('tb-metrics');
    const fngClr  = fng.value < 30 ? 'var(--red)' : fng.value < 50 ? 'var(--orange)' : fng.value < 70 ? 'var(--green)' : 'var(--red)';
    const frClr   = fr > 0.05 ? 'var(--red)' : fr < -0.01 ? 'var(--green)' : 'var(--text)';
    const lsrClr  = lsr > 1.2 ? 'var(--green)' : lsr < 0.85 ? 'var(--red)' : 'var(--text)';
    const btcClr  = btct.includes('bull') ? 'var(--green)' : btct.includes('bear') ? 'var(--red)' : 'var(--text)';

    const chip = (lbl, val, clr, sub = '') => `
      <div class="tb-metric">
        <span class="tb-metric-label">${lbl}</span>
        <span class="tb-metric-value" style="color:${clr};">${val}</span>
        ${sub ? `<span style="font-size:9px;color:var(--sub);">${sub}</span>` : ''}
      </div>`;

    metricsEl.innerHTML =
      chip('恐慌贪婪', fng.value ?? '--', fngClr, fng.classification ?? '') +
      '<div class="tb-divider"></div>' +
      chip('资金费率', fr.toFixed(4)+'%', frClr) +
      chip('多空比', lsr.toFixed(2), lsrClr) +
      chip('OI(M)', oiM.toFixed(1), 'var(--text)') +
      chip('24H 高', tk.high ? '$'+parseFloat(tk.high).toLocaleString('en-US',{minimumFractionDigits:1}) : '--', 'var(--green)') +
      chip('24H 低', tk.low  ? '$'+parseFloat(tk.low).toLocaleString('en-US',{minimumFractionDigits:1})  : '--', 'var(--red)') +
      chip('BTC 4H', btct, btcClr);
  }

  // ── ① 市场情绪 Tab ───────────────────────────────────
  function _renderSentiment(d) {
    const tk   = d.ticker  || {};
    const fng  = d.fng     || {};
    const fund = d.funding || {};
    const fr   = (fund.funding_rate ?? 0) * 100;
    const lsr  = d.ls_ratio ?? 1;
    const sym  = (d.symbol || '').replace('USDT', '');

    const card = (lbl, val, sub = '', clr = 'var(--text)') => `
      <div class="metric-card">
        <div class="mc-label">${lbl}</div>
        <div class="mc-value" style="color:${clr};">${val}</div>
        ${sub ? `<div class="mc-sub">${sub}</div>` : ''}
      </div>`;

    const fngClr = fng.value < 30 ? 'var(--red)' : fng.value < 50 ? 'var(--orange)' : fng.value < 70 ? 'var(--green)' : 'var(--red)';
    const frClr  = fr > 0.05 ? 'var(--red)' : fr < -0.01 ? 'var(--green)' : 'var(--text)';
    const lsClr  = lsr > 1.2 ? 'var(--green)' : lsr < 0.85 ? 'var(--red)' : 'var(--text)';

    document.getElementById('sentiment-content').innerHTML =
      card('恐慌贪婪指数',  fng.value ?? '--',          fng.classification || '',         fngClr) +
      card('资金费率',       fr.toFixed(4) + '%',       '正→多头付费 负→空头付费',         frClr) +
      card('多空比',         lsr.toFixed(2),            'Long / Short',                    lsClr) +
      card('OI 未平仓(M)',   ((d.oi_usd??0)/1e6).toFixed(1)+'M', 'USDT',                  'var(--text)') +
      card('24H 量（万'+sym+'）', ((tk.volume??0)/1e4).toFixed(2)+'万', sym,              'var(--text)') +
      card('24H 额（亿U）',  ((tk.quote_volume??0)/1e8).toFixed(2)+'亿', 'USDT',          'var(--text)') +
      card('24H 涨跌幅',     _fmtPct(tk.price_change_pct), d.interval + ' 周期',
           (tk.price_change_pct??0) >= 0 ? 'var(--green)' : 'var(--red)') +
      card('BTC 4H 趋势',    d.btc_trend ?? 'N/A',     'EMA20 vs EMA50',
           (d.btc_trend||'').includes('bull') ? 'var(--green)' : 'var(--red)');
  }

  // ── ② 信号评分 Tab ───────────────────────────────────
  function _renderSignal(d) {
    const sig = d.signals || {};
    const ls  = sig.long_score  || 0;
    const ss  = sig.short_score || 0;
    const lr  = sig.long_reasons  || [];
    const sr  = sig.short_reasons || [];
    const dom = sig.dominant || '中性';
    const ws  = sig.warnings || [];

    const lBadges = lr.map(r => _badge(r, 'long')).join('');
    const sBadges = sr.map(r => _badge(r, 'short')).join('');
    const domClr  = dom === '多' ? 'var(--green)' : dom === '空' ? 'var(--red)' : 'var(--orange)';

    let warnHtml = '';
    if (ws.length) {
      warnHtml = `<div class="warn-banner" style="width:100%;">🚨 ${ws.join('  |  ')}</div>`;
    }

    document.getElementById('signal-content').innerHTML = `
      <div class="score-box long" style="flex:1; min-width:200px;">
        <div style="display:flex; align-items:baseline; gap:8px; margin-bottom:4px;">
          <span class="score-num text-green">${ls}</span>
          <span class="score-sub">分 · 多单综合评分</span>
        </div>
        <div class="score-badges">${lBadges || _badge('暂无信号', 'neutral')}</div>
      </div>
      <div class="score-box short" style="flex:1; min-width:200px;">
        <div style="display:flex; align-items:baseline; gap:8px; margin-bottom:4px;">
          <span class="score-num text-red">${ss}</span>
          <span class="score-sub">分 · 空单综合评分</span>
        </div>
        <div class="score-badges">${sBadges || _badge('暂无信号', 'neutral')}</div>
      </div>
      <div style="width:100%; display:flex; align-items:center; gap:8px; flex-shrink:0;">
        <span style="font-size:12px; color:var(--sub);">主导方向：</span>
        <span style="font-size:16px; font-weight:800; ${domClr ? 'color:'+domClr : ''}">${dom}</span>
      </div>
      ${warnHtml}`;
  }

  // ── ③ 交易计划 Tab ───────────────────────────────────
  function _renderPlan(d) {
    const plan = d.plan || {};
    const sr   = d.sr   || {};
    const L    = plan.long  || {};
    const S    = plan.short || {};

    const planCard = (p, dir) => {
      const isL   = dir === 'long';
      const clr   = isL ? 'var(--green)' : 'var(--red)';
      const icon  = isL ? '📗' : '📕';
      const slSign= isL ? `-${p.sl_pct}%` : `+${p.sl_pct}%`;
      const rrClr = (p.rr_ratio ?? 0) >= 1.5 ? 'var(--green)' : 'var(--orange)';

      const row = (lbl, val, vc = '') => `
        <div class="plan-row">
          <span class="lbl">${lbl}</span>
          <span class="val" ${vc ? `style="${vc}"` : ''}>${val}</span>
        </div>`;

      return `
        <div class="plan-card ${dir}" style="flex:1; min-width:210px;">
          <div class="plan-head" style="color:${clr};">${icon} ${isL ? '多' : '空'}头 GTC 计划</div>
          ${row('GTC 区间', `$${(p.gtc_lo??0).toFixed(2)} ~ $${(p.gtc_hi??0).toFixed(2)}`, 'color:'+clr)}
          ${row('入场价',   _fmtPrice(p.entry, 4))}
          ${row('止损价',   `${_fmtPrice(p.stop_loss, 4)} (${slSign})`, 'color:var(--red)')}
          ${row('止盈1(50%)', _fmtPrice(p.tp1, 4), 'color:var(--green)')}
          ${row('止盈2(30%)', _fmtPrice(p.tp2, 4), 'color:var(--green)')}
          ${row('止盈3(20%)', _fmtPrice(p.tp3, 4), 'color:var(--green)')}
          ${row('仓位/名义', `${(p.qty??0).toFixed(4)} / $${(p.notional??0).toFixed(0)}`)}
          ${row('保证金',   `$${(p.margin??0).toFixed(2)}`)}
          ${row('实际杠杆', `${p.leverage ?? '--'}x`, 'color:var(--blue)')}
          ${row('盈亏比',   `1 : ${p.rr_ratio ?? '--'}`, 'color:'+rrClr)}
        </div>`;
    };

    const srCard = `
      <div class="sr-card" style="min-width:150px;">
        <div style="font-size:11px; font-weight:700; color:var(--sub); margin-bottom:6px;">关键价位</div>
        <div class="sr-row"><span class="text-sub">支撑位</span><span style="color:var(--green);">${_fmtPrice(sr.nearest_support, 2)}</span></div>
        <div class="sr-row"><span class="text-sub">压力位</span><span style="color:var(--red);">${_fmtPrice(sr.nearest_resistance, 2)}</span></div>
        <div class="sr-row"><span class="text-sub">VWAP</span><span style="color:var(--cyan);">${_fmtPrice(sr.vwap, 2)}</span></div>
        <div class="sr-row"><span class="text-sub">布林上轨</span><span>${_fmtPrice(sr.boll_up, 2)}</span></div>
        <div class="sr-row"><span class="text-sub">布林下轨</span><span>${_fmtPrice(sr.boll_down, 2)}</span></div>
        <div class="sr-row" style="border:0;"><span class="text-sub">ATR</span><span style="color:var(--orange);">${_fmtNum(sr.atr, 4)}</span></div>
        <div style="margin-top:6px;">
          <div style="font-size:10px; color:var(--sub);">支撑位列表</div>
          <div style="color:var(--green); font-size:10px;">${(sr.supports||[]).map(v=>'$'+v.toFixed(0)).join('  ')}</div>
          <div style="font-size:10px; color:var(--sub); margin-top:3px;">压力位列表</div>
          <div style="color:var(--red); font-size:10px;">${(sr.resistances||[]).map(v=>'$'+v.toFixed(0)).join('  ')}</div>
        </div>
      </div>`;

    document.getElementById('plan-content').innerHTML =
      planCard(L, 'long') + planCard(S, 'short') + srCard;
  }

  // ── ④ 随机模型 Tab ───────────────────────────────────
  function _renderStoch(d) {
    const stoch  = d.stoch  || {};
    const regime = d.regime || {};
    const kelly  = d.kelly  || {};
    const gbm    = stoch.gbm          || {};
    const ou     = stoch.ou           || {};
    const merton = stoch.merton       || {};
    const garch  = stoch.garch        || {};
    const heston = stoch.heston       || {};
    const ms     = stoch.multi_signal || {};
    const hurst  = stoch.hurst ?? 0.5;

    const regClr  = regime.color || 'var(--orange)';
    const regName = regime.regime || '混合行情';
    const regIcon = regime.icon   || '🟡';

    const hClr = hurst > 0.55 ? 'var(--green)' : hurst < 0.45 ? 'var(--red)' : 'var(--orange)';
    const hLbl = hurst > 0.55 ? '趋势' : hurst < 0.48 ? '震荡' : '随机游走';

    const pBull  = ms.p_bull ?? 0.5;
    const pBear  = ms.p_bear ?? 0.5;
    const bullC  = pBull > 0.55 ? 'var(--green)' : pBull < 0.45 ? 'var(--red)' : 'var(--orange)';
    const bearC  = pBear > 0.55 ? 'var(--red)'   : 'var(--green)';

    const fFinal = kelly.recommended_risk_pct ?? 2;
    const kColor = fFinal >= 2 ? 'var(--green)' : fFinal >= 1 ? 'var(--orange)' : 'var(--red)';

    const stochRow = (lbl, val, vc = '') =>
      `<div class="stoch-row"><span class="sl">${lbl}</span><span class="sv" ${vc ? `style="${vc}"` : ''}>${val}</span></div>`;

    // 预测表格
    const fc = stoch.forecast || {};
    const fcRows = [1, 8, 24, 168].map(T => {
      const fv = fc[T] || fc[String(T)] || {};
      if (!fv.median) return '';
      const label = {1:'1根K线', 8:'8根K线', 24:'24根K线', 168:'168根K线'}[T];
      const bp = (fv.bull_p ?? 0.5) * 100;
      const bpC = bp > 55 ? 'color:var(--green)' : bp < 45 ? 'color:var(--red)' : '';
      return `<tr>
        <td>${label}</td>
        <td>$${(fv.median||0).toFixed(2)}</td>
        <td>$${(fv.ci95_lo||0).toFixed(2)}</td>
        <td>$${(fv.ci95_hi||0).toFixed(2)}</td>
        <td style="${bpC}">${bp.toFixed(1)}%</td>
      </tr>`;
    }).join('');

    document.getElementById('stoch-content').innerHTML = `
      <!-- 行情识别 -->
      <div class="stoch-card">
        <div class="stoch-head">行情类型</div>
        <div class="regime-badge" style="background:${regClr}22; color:${regClr}; border:1px solid ${regClr}55;">
          ${regIcon} ${regName}
        </div>
        ${stochRow('Hurst 指数',   `${hurst.toFixed(3)}（${hLbl}）`, 'color:'+hClr)}
        ${stochRow('ADX',          (regime.adx||0).toFixed(1))}
        ${stochRow('GARCH波动倍率', `${(regime.vol_ratio||1).toFixed(2)}x`,
                   (regime.vol_ratio||1) > 1.5 ? 'color:var(--red)' : 'color:var(--green)')}
        ${stochRow('近30根跳跃',   `${regime.jump_count||0} 次`,
                   (regime.jump_count||0) >= 2 ? 'color:var(--red)' : '')}
      </div>

      <!-- 多模型综合研判 -->
      <div class="stoch-card">
        <div class="stoch-head">多模型综合研判</div>
        <div style="display:flex; gap:10px; margin-bottom:8px;">
          <div style="flex:1; text-align:center;">
            <div style="font-size:26px; font-weight:900; color:${bullC}">${(pBull*100).toFixed(0)}%</div>
            <div style="font-size:9px; color:var(--sub);">做多概率</div>
          </div>
          <div style="flex:1; text-align:center;">
            <div style="font-size:26px; font-weight:900; color:${bearC}">${(pBear*100).toFixed(0)}%</div>
            <div style="font-size:9px; color:var(--sub);">做空概率</div>
          </div>
        </div>
        ${stochRow('Vasicek估值', `${ms.valuation||'N/A'}（z=${(ms.zscore||0).toFixed(2)}σ）`)}
        ${stochRow('GBM年化漂移', `${(gbm.mu_ann||0).toFixed(1)}%`,
                   (gbm.mu_ann||0) >= 0 ? 'color:var(--green)' : 'color:var(--red)')}
        ${stochRow('GBM年化波动', `${(gbm.sigma_ann||0).toFixed(1)}%`)}
        ${stochRow('GARCH当前波动', `${(garch.vol_ann_current||0).toFixed(1)}%`)}
        ${stochRow('下K线跳跃概率', `${((merton.jump_prob_next||0)*100).toFixed(2)}%`,
                   (merton.jump_prob_next||0) > 0.05 ? 'color:var(--red)' : '')}
      </div>

      <!-- Kelly 仓位建议 -->
      <div class="kelly-card">
        <div class="stoch-head">凯利公式仓位建议</div>
        <div style="text-align:center; margin-bottom:8px;">
          <div style="font-size:30px; font-weight:900; color:${kColor}">${fFinal.toFixed(2)}%</div>
          <div style="font-size:10px; color:var(--sub);">建议风险比例</div>
          <div style="font-size:17px; font-weight:700; color:var(--blue); margin-top:4px;">
            $${(kelly.recommended_risk_usd||0).toFixed(2)}
          </div>
          <div style="font-size:10px; color:var(--sub);">建议风险金额 USDT</div>
        </div>
        ${stochRow('GBM Kelly f*',  `${((kelly.f_gbm||0)*100).toFixed(2)}%`)}
        ${stochRow('信号 Kelly f*', `${((kelly.f_discrete||0)*100).toFixed(2)}%`)}
        ${stochRow('半Kelly ÷2',    `${((kelly.f_half||0)*100).toFixed(2)}%`)}
        ${stochRow('行情折扣系数',  `×${(kelly.regime_factor||1).toFixed(2)}`)}
        ${stochRow('最终建议',      `${fFinal.toFixed(2)}%`, 'color:'+kColor)}
      </div>

      <!-- 价格预测详情 -->
      ${fcRows ? `
      <div style="width:100%; background:var(--card); border:1px solid var(--border); border-radius:8px; padding:10px 12px; margin-top:0;">
        <div class="stoch-head">GBM 价格路径预测（Itô 精确解）</div>
        <div class="grid-wrap">
          <table class="grid-table">
            <thead><tr>
              <th>预测周期</th><th>中位数</th><th>95% 下限</th><th>95% 上限</th><th>涨价概率</th>
            </tr></thead>
            <tbody>${fcRows}</tbody>
          </table>
        </div>
        <div style="font-size:10px; color:var(--sub); margin-top:6px;">
          漂移α=${((gbm.alpha_hat||0)*100).toFixed(4)}%/bar · σ=${((gbm.sigma_hat||0)*100).toFixed(4)}%/bar ·
          Sharpe=${(gbm.sharpe||0).toFixed(3)} · OU半衰期=${(ou.half_life||0).toFixed(1)}根K线 ·
          GARCH[α=${(garch.alpha||0).toFixed(4)} β=${(garch.beta||0).toFixed(4)}] ·
          Heston Feller=${heston.feller_ok ? '✅' : '⚠️'}
        </div>
      </div>` : ''}`;
  }

  // ── ⑤ 网格挂单 Tab ──────────────────────────────────
  function _renderGrid(d) {
    const gl = d.grid_long  || [];
    const gs = d.grid_short || [];

    const makeTable = (rows, dir) => {
      if (!rows.length) return `<div style="color:var(--sub); font-size:11px;">暂无数据</div>`;
      const clr = dir === 'long' ? 'var(--green)' : 'var(--red)';
      const heads = ['#', '入场价', '止损价', '止盈目标', '数量', '保证金', '止损%', '风险'];
      const keys  = ['idx', 'entry', 'sl', 'tp', 'qty', 'margin', 'sl_pct', 'warn'];
      return `
        <div class="grid-wrap">
          <table class="grid-table">
            <thead><tr style="color:${clr}">
              ${heads.map(h => `<th>${h}</th>`).join('')}
            </tr></thead>
            <tbody>
              ${rows.map(r => `<tr>
                ${keys.map(k => {
                  const v = r[k];
                  const isWarn = k === 'warn' && v;
                  const priceClr = k === 'entry' ? clr : k === 'sl' ? 'var(--red)' : k === 'tp' ? 'var(--green)' : '';
                  return `<td ${isWarn ? 'class="warn-cell"' : ''} ${priceClr ? `style="color:${priceClr}"` : ''}>
                    ${typeof v === 'number' ? (k === 'sl_pct' ? v.toFixed(2)+'%' : v.toFixed(k === 'idx' ? 0 : 4)) : (v || '-')}
                  </td>`;
                }).join('')}
              </tr>`).join('')}
            </tbody>
          </table>
        </div>`;
    };

    document.getElementById('grid-content').innerHTML = `
      <div style="flex:1; min-width:280px;">
        <div style="font-size:12px; font-weight:700; color:var(--green); margin-bottom:6px;">📗 做多网格</div>
        ${makeTable(gl, 'long')}
      </div>
      <div style="flex:1; min-width:280px;">
        <div style="font-size:12px; font-weight:700; color:var(--red); margin-bottom:6px;">📕 做空网格</div>
        ${makeTable(gs, 'short')}
      </div>`;
  }

  // ── ⑥ 分析报告 Tab ──────────────────────────────────
  function _renderReport(d) {
    document.getElementById('report-text').textContent = d.report || '暂无报告';
  }

  // ══════════════════════════════════════════════════════
  // WebSocket 价格监控
  // ══════════════════════════════════════════════════════

  function startMonitor() {
    if (_ws && _ws.readyState === WebSocket.OPEN) return;

    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    _ws = new WebSocket(`${proto}//${location.host}/ws/monitor`);

    _ws.onopen = () => {
      _wsActive = true;
      _updateWsStatus(true);
      // 同步当前品种
      const sym = document.getElementById('symbol-select').value;
      _ws.send(JSON.stringify({ cmd: 'set_symbol', symbol: sym }));
      // 若有分析结果，立即注册入场提醒
      if (_result?.plan) _registerPlanAlerts(_result.plan);
    };

    _ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === 'price') _handlePriceTick(msg);
      } catch (_) {}
    };

    _ws.onclose = () => {
      _wsActive = false;
      _updateWsStatus(false);
      // 5秒后尝试重连
      setTimeout(() => { if (_wsActive === false) startMonitor(); }, 5000);
    };

    _ws.onerror = () => { _ws.close(); };
  }

  function stopMonitor() {
    if (_ws) { _ws.close(); _ws = null; }
    _wsActive = false;
    _updateWsStatus(false);
  }

  function _handlePriceTick(msg) {
    const price = msg.price;
    const chg   = msg.change_pct;

    // 更新顶部价格（仅在已加载分析结果的情况下，避免覆盖初始状态）
    if (_result) {
      const pe = document.getElementById('tb-price');
      pe.textContent = '$' + parseFloat(price).toLocaleString('en-US', {minimumFractionDigits: 2});
      pe.style.color = chg >= 0 ? 'var(--green)' : 'var(--red)';
      document.getElementById('tb-change').textContent = _fmtPct(chg);
      document.getElementById('tb-change').style.color = chg >= 0 ? 'var(--green)' : 'var(--red)';
    }

    // 触发入场提醒
    if (msg.triggered && msg.triggered.length > 0) {
      msg.triggered.forEach(t => _queueAlert(t));
    }
  }

  function _registerPlanAlerts(plan) {
    if (!_ws || _ws.readyState !== WebSocket.OPEN || !plan) return;

    const L = plan.long;
    const S = plan.short;

    // ── v2.1 稳定性检查 ──────────────────────────────────
    // 用四个边界价位拼成特征串；价位未变化则跳过重注册，
    // 避免每次分析都重置服务端 triggered 标志，从根本上杜绝重复触发。
    const planKey = `${L?.gtc_lo}:${L?.gtc_hi}:${S?.gtc_lo}:${S?.gtc_hi}`;
    if (planKey === _lastPlanKey) return;
    _lastPlanKey = planKey;

    // 先清空旧提醒（仅在计划价位真正变化时才重置）
    _ws.send(JSON.stringify({ cmd: 'clear_alerts' }));

    if (L?.gtc_lo != null) {
      _ws.send(JSON.stringify({
        cmd: 'add_alert', direction: 'long',
        lo: L.gtc_lo, hi: L.gtc_hi,
        label: `多头入场区 $${(L.gtc_lo).toFixed(0)} ~ $${(L.gtc_hi).toFixed(0)}`,
      }));
    }
    if (S?.gtc_lo != null) {
      _ws.send(JSON.stringify({
        cmd: 'add_alert', direction: 'short',
        lo: S.gtc_lo, hi: S.gtc_hi,
        label: `空头入场区 $${(S.gtc_lo).toFixed(0)} ~ $${(S.gtc_hi).toFixed(0)}`,
      }));
    }

    _renderAlertList(plan);
  }

  function _renderAlertList(plan) {
    const el = document.getElementById('alert-list');
    if (!el || !plan) return;
    const L = plan.long, S = plan.short;
    el.innerHTML = `
      <div class="alert-item">
        <span style="color:var(--green);">📗 多</span>
        <span>$${(L?.gtc_lo||0).toFixed(0)} ~ $${(L?.gtc_hi||0).toFixed(0)}</span>
      </div>
      <div class="alert-item">
        <span style="color:var(--red);">📕 空</span>
        <span>$${(S?.gtc_lo||0).toFixed(0)} ~ $${(S?.gtc_hi||0).toFixed(0)}</span>
      </div>`;
  }

  function _updateWsStatus(active) {
    document.getElementById('ws-dot').textContent = active ? '🟢' : '⚫';
    document.getElementById('pulse-dot').classList.toggle('active', active);
    document.getElementById('monitor-label').textContent = active ? '监控运行中' : '未开启监控';
    const btn = document.getElementById('btn-monitor');
    btn.textContent = active ? '🛑 停止监控' : '📡 开启价格监控';
    btn.classList.toggle('btn-monitor-off', active);
  }

  // ══════════════════════════════════════════════════════
  // 弹窗提醒 + 音效
  // ══════════════════════════════════════════════════════

  function _queueAlert(trigger) {
    // ── v2.1 全局告警开关检查 ─────────────────────────────
    if (!_alertEnabled) return;

    // ── v2.1 同向冷却期检查（5 分钟内同方向不重复弹窗）────
    const dir = trigger.direction === 'short' ? 'short' : 'long';
    const now = Date.now();
    if (now - (_lastAlertAt[dir] || 0) < _ALERT_COOLDOWN_MS) return;
    _lastAlertAt[dir] = now;

    _alertQueue.push(trigger);
    if (_alertQueue.length === 1) _showNextAlert();
  }

  function _showNextAlert() {
    if (!_alertQueue.length) return;
    const t = _alertQueue[0];

    const dirText = t.direction === 'long' ? '📗 多头' : '📕 空头';
    document.getElementById('alert-title').textContent = `${dirText} 入场区间提醒！`;
    document.getElementById('alert-body').innerHTML =
      `<strong>${t.label}</strong><br><br>` +
      `当前价格：<strong style="color:var(--orange);">$${(t.price||0).toFixed(2)}</strong><br>` +
      `已进入 $${(t.lo||0).toFixed(0)} ~ $${(t.hi||0).toFixed(0)} 入场区间<br><br>` +
      `<span style="color:var(--sub); font-size:12px;">请根据计划评估是否执行下单</span>`;

    document.getElementById('alert-overlay').classList.add('show');
    _playAlertSound();
  }

  function dismissAlert() {
    document.getElementById('alert-overlay').classList.remove('show');
    _alertQueue.shift();
    // 若队列还有待展示的提醒，延迟500ms展示下一个
    if (_alertQueue.length) setTimeout(_showNextAlert, 500);
  }

  // ── v2.1 告警开关：同步 UI 状态文字与样式 ──────────────
  function _syncAlertToggleUI(enabled) {
    const statusEl = document.getElementById('alert-status-text');
    const checkEl  = document.getElementById('alert-toggle');
    if (statusEl) {
      statusEl.textContent = enabled ? '✅ 预警已开启' : '⛔ 预警已关闭';
      statusEl.style.color = enabled ? 'var(--green)' : 'var(--red)';
    }
    if (checkEl && checkEl.checked !== enabled) checkEl.checked = enabled;
  }

  // ── v2.1 告警开关：切换并持久化，供 HTML inline & 内部调用 ──
  function setAlertEnabled(enabled) {
    _alertEnabled = !!enabled;
    localStorage.setItem(_ALERT_STORAGE_KEY, _alertEnabled ? 'true' : 'false');
    _syncAlertToggleUI(_alertEnabled);

    // 关闭时立即清空队列并收起弹窗
    if (!_alertEnabled) {
      _alertQueue = [];
      document.getElementById('alert-overlay')?.classList.remove('show');
    }
  }

  function _playAlertSound() {
    try {
      if (!_audioCtx) _audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const ctx = _audioCtx;

      // 播放三声短促的提示音（A5 → E5 → A5）
      const notes = [880, 659, 880];
      notes.forEach((freq, i) => {
        const osc  = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.connect(gain); gain.connect(ctx.destination);

        osc.type      = 'sine';
        osc.frequency.value = freq;
        const t0 = ctx.currentTime + i * 0.22;
        gain.gain.setValueAtTime(0, t0);
        gain.gain.linearRampToValueAtTime(0.4, t0 + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.001, t0 + 0.2);
        osc.start(t0);
        osc.stop(t0 + 0.21);
      });
    } catch (_) {}
  }

  // ══════════════════════════════════════════════════════
  // 叠加层按钮联动
  // ══════════════════════════════════════════════════════

  function _bindOverlayButtons() {
    const map = {
      'ovl-ma':   'ma',
      'ovl-boll': 'boll',
      'ovl-vwap': 'vwap',
      'ovl-macd': 'macd',
      'ovl-sr':   'sr',
    };
    Object.entries(map).forEach(([btnId, ovlName]) => {
      const btn = document.getElementById(btnId);
      if (!btn) return;
      const isActive = btn.classList.contains('active') || btn.classList.contains('active-macd');
      btn.addEventListener('click', () => {
        const nowActive = btn.classList.contains('active') || btn.classList.contains('active-macd');
        const next = !nowActive;
        // 切换 CSS 类
        if (ovlName === 'macd') {
          btn.classList.toggle('active-macd', next);
        } else {
          btn.classList.toggle('active', next);
        }
        // 通知图表更新（需要有数据）
        const cd = _result?.chart || null;
        Chart.toggleOverlay(ovlName, next, cd);
        // S/R 线需要同步价格线
        if (ovlName === 'sr' && _result) {
          Chart.setPriceLines(_result.sr, _result.plan, next);
        }
      });
    });
  }

  // ══════════════════════════════════════════════════════
  // Tab 切换
  // ══════════════════════════════════════════════════════

  function _bindTabs() {
    document.querySelectorAll('.tab-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const tab = btn.dataset.tab;
        document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
        document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));
        btn.classList.add('active');
        const pane = document.getElementById('tab-' + tab);
        if (pane) pane.classList.add('active');
      });
    });
  }

  // ══════════════════════════════════════════════════════
  // Loading 工具
  // ══════════════════════════════════════════════════════

  function _showLoading(text) {
    document.getElementById('loading-text').textContent = text || '加载中…';
    document.getElementById('loading').classList.add('show');
    document.getElementById('btn-analyze').disabled = true;
    document.getElementById('btn-refresh').disabled = true;
  }

  function _hideLoading() {
    document.getElementById('loading').classList.remove('show');
    document.getElementById('btn-analyze').disabled = false;
    document.getElementById('btn-refresh').disabled = false;
  }

  function _showError(msg) {
    alert('❌ ' + msg);
  }

  // ══════════════════════════════════════════════════════
  // 报告操作
  // ══════════════════════════════════════════════════════

  function copyReport() {
    const txt = document.getElementById('report-text')?.textContent || '';
    if (!txt || txt === '暂无报告，请先执行分析') return;
    navigator.clipboard.writeText(txt)
      .then(() => alert('✅ 报告已复制到剪贴板'))
      .catch(() => alert('❌ 复制失败，请手动选择文字复制'));
  }

  function downloadReport() {
    const txt = document.getElementById('report-text')?.textContent || '';
    if (!txt || txt === '暂无报告，请先执行分析') return;
    const sym = _result?.symbol || 'report';
    const ts  = new Date().toISOString().replace(/[:.]/g,'-').slice(0,19);
    const fn  = `report_${sym}_${ts}.txt`;
    const blob = new Blob([txt], { type: 'text/plain;charset=utf-8' });
    const url  = URL.createObjectURL(blob);
    const a    = document.createElement('a');
    a.href = url; a.download = fn; a.click();
    URL.revokeObjectURL(url);
  }

  // ══════════════════════════════════════════════════════
  // 初始化
  // ══════════════════════════════════════════════════════

  function init() {
    // 初始化图表
    Chart.init();

    // 绑定 Tab 切换
    _bindTabs();

    // 绑定叠加层按钮
    _bindOverlayButtons();

    // 周期按钮 + v3.3：切换周期时同步更新 K线根数提示
    document.querySelectorAll('.int-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.int-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        _updateLimitDefaults(btn.dataset.interval);  // 同步上限提示
      });
    });

    // v3.3：K线根数选择器 — "自定义" 时显示自定义输入框
    document.getElementById('limit-select')?.addEventListener('change', (e) => {
      const wrap = document.getElementById('limit-custom-wrap');
      if (wrap) wrap.style.display = e.target.value === '0' ? '' : 'none';
    });

    // v3.3：自定义输入框 — 输入时实时验证上限
    document.getElementById('limit-custom-input')?.addEventListener('input', (e) => {
      const interval = document.querySelector('.int-btn.active')?.dataset.interval || '1h';
      const cfg      = _INTERVAL_LIMIT_CFG[interval] || _DEFAULT_LIMIT_CFG;
      const val      = parseInt(e.target.value) || 0;
      const hint     = document.getElementById('limit-custom-hint');
      if (hint) {
        if (val > cfg.max) {
          hint.textContent = `⚠️ 超出上限，将自动截断为 ${cfg.max}`;
          hint.style.color = 'var(--orange)';
        } else if (val < 100) {
          hint.textContent = '⚠️ 至少输入 100';
          hint.style.color = 'var(--orange)';
        } else {
          // 大批量提示预计请求次数
          const batches = Math.ceil(val / 1000);
          hint.textContent = batches > 1
            ? `📡 将分 ${batches} 批请求 API，约需 ${batches * 2}~${batches * 4} 秒`
            : '✅';
          hint.style.color = batches > 1 ? 'var(--sub)' : 'var(--green)';
        }
      }
    });

    // 风险滑块同步标签
    const riskSlider = document.getElementById('risk-pct');
    const riskLabel  = document.getElementById('risk-label');
    if (riskSlider && riskLabel) {
      riskSlider.addEventListener('input', () => {
        riskLabel.textContent = parseFloat(riskSlider.value).toFixed(1);
      });
    }

    // 分析按钮
    document.getElementById('btn-analyze')?.addEventListener('click', () => analyze(false));
    document.getElementById('btn-refresh')?.addEventListener('click', () => {
      // 刷新时清除缓存（通过新分析覆盖）
      analyze(true);
    });

    // 监控按钮
    document.getElementById('btn-monitor')?.addEventListener('click', () => {
      if (_wsActive) { stopMonitor(); }
      else           { startMonitor(); }
    });

    // ── v2.1 告警开关初始化（从 localStorage 恢复状态）──────
    const alertToggleEl = document.getElementById('alert-toggle');
    if (alertToggleEl) {
      alertToggleEl.checked = _alertEnabled;
      alertToggleEl.addEventListener('change', (e) => setAlertEnabled(e.target.checked));
    }
    _syncAlertToggleUI(_alertEnabled);

    // 弹窗确认按钮
    document.getElementById('btn-alert-dismiss')?.addEventListener('click', dismissAlert);

    // 报告操作按钮
    document.getElementById('btn-copy-report')?.addEventListener('click', copyReport);
    document.getElementById('btn-dl-report')?.addEventListener('click', downloadReport);

    // 品种切换时：同步 WS 品种 + 自动加载新品种行情
    document.getElementById('symbol-select')?.addEventListener('change', (e) => {
      document.getElementById('tb-symbol').textContent = e.target.value;
      if (_ws && _ws.readyState === WebSocket.OPEN) {
        _ws.send(JSON.stringify({ cmd: 'set_symbol', symbol: e.target.value }));
      }
      analyze(false);   // ← v3.1：切换品种立即自动分析，无需点击按钮
    });

    // v3.3：初始化周期 limit 提示（以当前激活的周期为准）
    const initInterval = document.querySelector('.int-btn.active')?.dataset.interval || '1h';
    _updateLimitDefaults(initInterval);

    // 自动启动价格监控
    startMonitor();
  }

  // 在 DOM 就绪后初始化
  document.addEventListener('DOMContentLoaded', init);

  // 公开接口（供 HTML 内联事件调用）
  // v2.1 新增 setAlertEnabled 供外部直接调用
  return { copyReport, downloadReport, dismissAlert, setAlertEnabled };

})();
