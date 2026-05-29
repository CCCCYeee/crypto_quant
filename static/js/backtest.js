/**
 * backtest.js — 策略回测前端控制器 v1.0
 * =====================================================
 * 职责：
 *   ① 收集回测参数（复用主界面的品种/周期/资金参数）
 *   ② 调用 /api/backtest 执行历史回测
 *   ③ 渲染资金曲线（lightweight-charts 独立实例）
 *   ④ 渲染指标统计卡片（总收益、胜率、盈亏比、回撤等）
 *   ⑤ 渲染交易明细表格
 *   ⑥ 渲染逐步执行日志
 *   ⑦ 将买卖标记叠加到主图蜡烛图（调用 Chart.setTradeMarkers）
 *
 * 设计原则：
 *   — 完全解耦，不修改 App / Chart 任何现有逻辑
 *   — 清除按钮恢复主图标记和本模块所有状态
 */

const Backtest = (() => {

  // ── 私有状态 ──────────────────────────────────────────
  let _equityChart  = null;   // lightweight-charts 资金曲线实例
  let _equitySeries = null;   // 面积序列
  let _roEquity     = null;   // ResizeObserver（避免重复创建）
  let _running      = false;  // 防重入锁

  // ── 读取回测参数 ────────────────────────────────────
  function _params() {
    // v3.3：回测 limit 优先读专属 bt-limit 输入框，避免与主图根数耦合
    // bt-limit 默认 1000，支持直接输入最大 10000 根
    const btLimitEl = document.getElementById('bt-limit');
    const btLimit   = btLimitEl ? (parseInt(btLimitEl.value) || 1000) : 1000;

    return {
      // 复用主界面参数
      symbol:          document.getElementById('symbol-select').value,
      interval:        document.querySelector('.int-btn.active')?.dataset.interval || '1h',
      limit:           btLimit,
      initial_capital: parseFloat(document.getElementById('total-funds').value)         || 10000,
      leverage:        parseFloat(document.getElementById('leverage').value)            || 5,
      risk_pct:        parseFloat(document.getElementById('risk-pct').value) / 100      || 0.02,
      // 回测专属参数
      long_threshold:  parseInt(document.getElementById('bt-long-thr').value)           || 6,
      short_threshold: parseInt(document.getElementById('bt-short-thr').value)          || 6,
      atr_sl_mult:     parseFloat(document.getElementById('bt-sl-mult').value)          || 1.5,
      atr_tp_mult:     parseFloat(document.getElementById('bt-tp-mult').value)          || 2.5,
      warmup:          60,
      strategy:        document.getElementById('bt-strategy').value,
    };
  }

  // ══════════════════════════════════════════════════════
  // 主入口：启动回测
  // ══════════════════════════════════════════════════════

  async function runBacktest() {
    if (_running) return;
    _running = true;

    const p = _params();
    _setStatus(`⏳ 正在回测 ${p.symbol} ${p.interval}，共 ${p.limit} 根K线…`);
    _hideResults();

    const btn = document.getElementById('btn-run-backtest');
    if (btn) btn.disabled = true;

    try {
      const resp = await fetch('/api/backtest', {
        method:  'POST',
        headers: { 'Content-Type': 'application/json' },
        body:    JSON.stringify(p),
      });
      const json = await resp.json();

      if (!json.ok) {
        _setStatus('❌ 回测失败：' + (json.error || '未知错误'));
        return;
      }

      _renderResults(json.data, p);

    } catch (err) {
      _setStatus('❌ 网络错误：' + err.message);
    } finally {
      _running = false;
      if (btn) btn.disabled = false;
    }
  }

  // ══════════════════════════════════════════════════════
  // 渲染全部结果
  // ══════════════════════════════════════════════════════

  function _renderResults(data, params) {
    const { equity_curve, trade_markers, trades, metrics, log } = data;

    _renderMetrics(metrics);
    _renderEquityChart(equity_curve);
    _renderTradesTable(trades);
    _renderLog(log);

    // 将买卖标记叠加到主图
    Chart.setTradeMarkers(trade_markers || []);

    // 显示各区块
    document.getElementById('bt-metrics').style.display = '';
    document.getElementById('bt-equity-wrap').style.display = '';
    document.getElementById('bt-trades-wrap').style.display = '';
    document.getElementById('bt-log-wrap').style.display = '';

    const sym = params.symbol.replace('USDT', '');
    _setStatus(
      `✅ 回测完成  ${sym} ${params.interval}  共${metrics.total_trades}笔交易  ` +
      `总收益 ${metrics.total_return_pct >= 0 ? '+' : ''}${metrics.total_return_pct}%`
    );
  }

  // ── ① 指标统计卡片 ──────────────────────────────────

  function _renderMetrics(m) {
    const retClr = m.total_return_pct >= 0 ? 'var(--green)' : 'var(--red)';
    const ddClr  = m.max_drawdown_pct > 20  ? 'var(--red)'
                 : m.max_drawdown_pct > 10  ? 'var(--orange)' : 'var(--green)';
    const pfClr  = m.profit_factor >= 1.5   ? 'var(--green)'
                 : m.profit_factor >= 1.0   ? 'var(--orange)' : 'var(--red)';
    const wrClr  = m.win_rate >= 50         ? 'var(--green)'
                 : m.win_rate >= 40         ? 'var(--orange)' : 'var(--red)';
    const shClr  = m.sharpe_ratio >= 1.0    ? 'var(--green)'
                 : m.sharpe_ratio >= 0      ? 'var(--orange)' : 'var(--red)';

    const card = (label, value, color, sub = '') => `
      <div class="metric-card">
        <div class="mc-label">${label}</div>
        <div class="mc-value" style="color:${color};">${value}</div>
        ${sub ? `<div class="mc-sub">${sub}</div>` : ''}
      </div>`;

    const retSign = m.total_return_pct >= 0 ? '+' : '';
    const pfStr   = m.profit_factor >= 999 ? '∞' : m.profit_factor.toFixed(2);

    document.getElementById('bt-metrics').innerHTML =
      card('总收益', retSign + m.total_return_pct + '%', retClr,
           `${m.initial_capital.toFixed(0)} → ${m.final_equity.toFixed(0)} U`) +
      card('胜率', m.win_rate + '%', wrClr,
           `${m.win_count}胜 / ${m.loss_count}负`) +
      card('盈亏比', pfStr, pfClr, '总盈 / 总亏') +
      card('最大回撤', '-' + m.max_drawdown_pct + '%', ddClr) +
      card('交易次数', m.total_trades, 'var(--text)') +
      card('Sharpe', m.sharpe_ratio.toFixed(2), shClr) +
      card('均盈', (m.avg_win_pct  >= 0 ? '+' : '') + m.avg_win_pct  + '%', 'var(--green)') +
      card('均亏', m.avg_loss_pct + '%', 'var(--red)');
  }

  // ── ② 资金曲线图 ────────────────────────────────────

  function _renderEquityChart(equityCurve) {
    const el = document.getElementById('bt-equity-chart');
    if (!el || !equityCurve || !equityCurve.length) return;

    if (!_equityChart) {
      _equityChart = LightweightCharts.createChart(el, {
        layout: {
          background:  { color: '#080806' },
          textColor:   '#8a7a48',
          fontSize:    10,
          fontFamily:  "'Segoe UI','PingFang SC',system-ui,sans-serif",
        },
        grid: {
          vertLines: { color: '#1a1600' },
          horzLines: { color: '#1a1600' },
        },
        crosshair: { mode: 0 },
        timeScale: {
          borderColor:    '#2e2912',
          timeVisible:    true,
          secondsVisible: false,
        },
        rightPriceScale: { borderColor: '#2e2912' },
        width:  el.clientWidth  || 600,
        height: 150,
      });

      _equitySeries = _equityChart.addAreaSeries({
        lineColor:       '#c8a430',
        topColor:        'rgba(200,164,48,0.25)',
        bottomColor:     'rgba(200,164,48,0.02)',
        lineWidth:       2,
        priceLineVisible:   false,
        lastValueVisible:   true,
        crosshairMarkerVisible: true,
      });

      // ResizeObserver：仅创建一次
      if (_roEquity) _roEquity.disconnect();
      _roEquity = new ResizeObserver(() => {
        if (_equityChart && el.clientWidth > 0) {
          _equityChart.resize(el.clientWidth, 150);
        }
      });
      _roEquity.observe(el);
    }

    _equitySeries.setData(equityCurve);
    _equityChart.timeScale().fitContent();
  }

  // ── ③ 交易明细表格 ──────────────────────────────────

  function _renderTradesTable(trades) {
    const el = document.getElementById('bt-trades-wrap');
    if (!el) return;

    if (!trades || !trades.length) {
      el.innerHTML = `<div style="color:var(--sub); font-size:11px; padding:6px 0;">⚠️ 无交易记录（可能阈值过高或数据不足）</div>`;
      return;
    }

    const ts2str = (ts) => {
      if (!ts) return '--';
      const d = new Date(ts * 1000);
      return d.toLocaleString('zh-CN', {
        month: '2-digit', day: '2-digit',
        hour:  '2-digit', minute: '2-digit',
        hour12: false,
      });
    };

    // 最新的在前（倒序）
    const rows = [...trades].reverse().map(t => {
      const pnlClr = t.net_pnl >= 0 ? 'color:var(--green)' : 'color:var(--red)';
      const dirClr = t.direction === 'long' ? 'color:var(--green)' : 'color:var(--red)';
      const dirTxt = t.direction === 'long' ? '📗 多' : '📕 空';
      const pnlSign = t.net_pnl >= 0 ? '+' : '';
      const rtnSign = t.return_pct >= 0 ? '+' : '';
      return `<tr>
        <td style="${dirClr}">${dirTxt}</td>
        <td>${ts2str(t.entry_time)}</td>
        <td>$${t.entry_price.toFixed(2)}</td>
        <td>${ts2str(t.exit_time)}</td>
        <td>$${t.exit_price.toFixed(2)}</td>
        <td style="${pnlClr}">${pnlSign}${t.net_pnl.toFixed(2)}</td>
        <td style="${pnlClr}">${rtnSign}${t.return_pct.toFixed(2)}%</td>
        <td>${t.exit_reason}</td>
        <td style="color:var(--sub);">$${t.equity.toFixed(0)}</td>
      </tr>`;
    }).join('');

    el.innerHTML = `
      <div style="font-size:11px; font-weight:700; color:var(--sub); margin:8px 0 4px;">
        📋 交易明细（共 ${trades.length} 笔，最新优先）
      </div>
      <div class="grid-wrap">
        <table class="grid-table">
          <thead><tr>
            <th>方向</th>
            <th>开仓时间</th>
            <th>开仓价</th>
            <th>平仓时间</th>
            <th>平仓价</th>
            <th>净盈亏(U)</th>
            <th>收益率</th>
            <th>平仓原因</th>
            <th>累计权益</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
  }

  // ── ④ 回测日志 ───────────────────────────────────────

  function _renderLog(log) {
    const el = document.getElementById('bt-log-wrap');
    if (!el) return;

    const lines = (log || []).map(l => {
      let clr = 'var(--sub)';
      if (l.includes('[开仓]'))            clr = 'var(--blue)';
      else if (l.includes('[平仓]') && l.includes('✅ 盈'))  clr = 'var(--green)';
      else if (l.includes('[平仓]') && l.includes('❌ 亏'))  clr = 'var(--red)';
      else if (l.includes('[强平]'))        clr = 'var(--orange)';
      else if (l.includes('[回测结束]'))    clr = 'var(--orange)';
      else if (l.includes('[回测开始]') || l.includes('[参数]') || l.includes('[数据]'))
                                            clr = '#768390';
      return `<div style="color:${clr}; white-space:pre;">${_escHtml(l)}</div>`;
    }).join('');

    el.innerHTML = `
      <div style="font-size:11px; font-weight:700; color:var(--sub); margin:8px 0 4px;">📝 回测日志</div>
      <div style="
        background:#090d13; border:1px solid var(--border); border-radius:6px;
        padding:8px 10px; font-size:10px; font-family:'Cascadia Code','Consolas',monospace;
        max-height:130px; overflow-y:auto; line-height:1.7;
      ">${lines || '<span style="color:var(--sub);">暂无日志</span>'}</div>`;
  }

  function _escHtml(s) {
    return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  // ══════════════════════════════════════════════════════
  // 清除结果
  // ══════════════════════════════════════════════════════

  function clearResults() {
    _hideResults();
    _setStatus('回测结果已清除，可重新配置参数后再次启动');

    // 清除主图交易标记
    Chart.clearTradeMarkers();

    // 销毁资金曲线 chart（下次重新创建）
    if (_equityChart) {
      if (_roEquity) { _roEquity.disconnect(); _roEquity = null; }
      _equityChart.remove();
      _equityChart  = null;
      _equitySeries = null;
    }
  }

  function _hideResults() {
    ['bt-metrics', 'bt-equity-wrap', 'bt-trades-wrap', 'bt-log-wrap'].forEach(id => {
      const el = document.getElementById(id);
      if (el) el.style.display = 'none';
    });
  }

  // ── 状态文字 ──────────────────────────────────────────
  function _setStatus(msg) {
    const el = document.getElementById('bt-status');
    if (!el) return;
    el.textContent = msg;
    el.style.display = msg ? '' : 'none';
  }

  // ══════════════════════════════════════════════════════
  // 初始化
  // ══════════════════════════════════════════════════════

  function init() {
    document.getElementById('btn-run-backtest')?.addEventListener('click',  runBacktest);
    document.getElementById('btn-clear-backtest')?.addEventListener('click', clearResults);

    // 切换到回测 tab 时触发 resize，确保图表尺寸正确
    document.querySelectorAll('.tab-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        if (btn.dataset.tab === 'backtest' && _equityChart) {
          setTimeout(() => {
            const el = document.getElementById('bt-equity-chart');
            if (el && el.clientWidth > 0) _equityChart.resize(el.clientWidth, 150);
          }, 30);
        }
      });
    });
  }

  document.addEventListener('DOMContentLoaded', init);

  // 公开接口
  return { runBacktest, clearResults };

})(); // Backtest
