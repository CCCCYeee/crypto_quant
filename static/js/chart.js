/**
 * chart.js — K 线图表管理器
 * =====================================================
 * 基于 lightweight-charts v4.1 实现 TradingView 风格图表：
 *
 *  主图（chart-main）：
 *    蜡烛图 + 成交量（底部叠加）
 *    MA5/MA20/MA60 均线
 *    布林带上/中/下轨
 *    VWAP 线
 *    支撑/压力 + 交易计划价格线（可选）
 *
 *  副图（chart-macd）：
 *    MACD DIF/DEA 折线 + HIST 柱状
 *    与主图时间轴同步（双向联动）
 *
 *  交互：
 *    鼠标悬浮显示 hover-info 面板（OHLCV + 核心指标）
 *    时间轴拖拽/滚轮缩放
 *    ResizeObserver 自动适配容器大小变化
 */

const Chart = (() => {
  // ── 私有状态 ───────────────────────────────────────────────
  let _main  = null;   // 主 Chart 实例
  let _macd  = null;   // MACD 副 Chart 实例

  // 主图序列
  const _s = {
    candle:   null,
    volume:   null,
    ma5:      null,
    ma20:     null,
    ma60:     null,
    ema12:    null,
    ema26:    null,
    ema50:    null,
    bollUp:   null,
    bollMid:  null,
    bollDown: null,
    vwap:     null,
  };

  // MACD 序列
  const _m = { dif: null, dea: null, hist: null };

  // 价格线（S/R + 交易计划）
  let _priceLines = [];

  // 覆盖层开关状态（与 UI 按钮同步）
  const _ovl = { ma: true, boll: true, vwap: true, macd: true, sr: false };

  // 最新一帧指标快照（供 hover-info 读取）
  let _lastIndicators = {};

  // ── 图表统一配置 ──────────────────────────────────────────
  const BASE_OPTS = {
    layout: {
      background:  { color: '#0d1117' },
      textColor:   '#768390',
      fontSize:    10,
      fontFamily:  "'Segoe UI','PingFang SC',system-ui,sans-serif",
    },
    grid: {
      vertLines: { color: '#161b22' },
      horzLines: { color: '#161b22' },
    },
    crosshair: {
      mode: 0,  // Normal
      vertLine: { color: '#444d56', style: 3, width: 1, labelVisible: true },
      horzLine: { color: '#444d56', style: 3, width: 1, labelVisible: true },
    },
    timeScale: {
      borderColor:    '#30363d',
      timeVisible:    true,
      secondsVisible: false,
      rightOffset:    5,
      barSpacing:     6,
      fixLeftEdge:    false,
      fixRightEdge:   false,
    },
    rightPriceScale: {
      borderColor: '#30363d',
      scaleMargins: { top: 0.05, bottom: 0.2 },
    },
    handleScale: { axisPressedMouseMove: { time: true, price: true } },
    handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true },
  };

  // ── 颜色常量 ──────────────────────────────────────────────
  const C = {
    up:    '#3fb950',  down:   '#f85149',
    ma5:   '#e3b341',  ma20:   '#388bfd',   ma60:   '#a371f7',
    ema12: '#3fb950',  ema26:  '#f85149',   ema50:  '#ff7b72',
    bollU: '#6e7681',  bollM:  '#8b949e',   bollD:  '#6e7681',
    vwap:  '#39c5cf',
    dif:   '#388bfd',  dea:    '#e3b341',
    sup:   '#3fb950',  res:    '#f85149',
    entry: '#388bfd',  sl:     '#f85149',   tp:     '#3fb950',
  };

  // ═══════════════════════════════════════════════════════
  // 初始化
  // ═══════════════════════════════════════════════════════

  function init() {
    const mainEl = document.getElementById('chart-main');
    const macdEl = document.getElementById('chart-macd');
    if (!mainEl) return;

    // ── 主图 ─────────────────────────────────────────────
    _main = LightweightCharts.createChart(mainEl, {
      ...BASE_OPTS,
      width:  mainEl.clientWidth,
      height: mainEl.clientHeight || 400,
    });

    // 蜡烛图
    _s.candle = _main.addCandlestickSeries({
      upColor:         C.up,
      downColor:       C.down,
      borderUpColor:   C.up,
      borderDownColor: C.down,
      wickUpColor:     C.up,
      wickDownColor:   C.down,
    });

    // 成交量（独立价格轴，叠加在主图底部 20%）
    _s.volume = _main.addHistogramSeries({
      priceFormat:  { type: 'volume' },
      priceScaleId: 'vol',
      lastValueVisible: false,
      priceLineVisible: false,
    });
    _main.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });

    // 均线系列（lineStyle: 0=实线, 2=虚线）
    const _addLine = (color, width, style = 0) =>
      _main.addLineSeries({ color, lineWidth: width, lineStyle: style,
                             priceLineVisible: false, lastValueVisible: false,
                             crosshairMarkerVisible: false });

    _s.ma5    = _addLine(C.ma5,  1);
    _s.ma20   = _addLine(C.ma20, 1);
    _s.ma60   = _addLine(C.ma60, 1.5);
    _s.ema12  = _addLine(C.ema12, 1);
    _s.ema26  = _addLine(C.ema26, 1);
    _s.bollUp  = _addLine(C.bollU, 1, 2);
    _s.bollMid = _addLine(C.bollM, 1, 1);
    _s.bollDown= _addLine(C.bollD, 1, 2);
    _s.vwap    = _addLine(C.vwap, 1.5);
    _s.vwap.applyOptions({ lastValueVisible: true });

    // ── MACD 副图 ─────────────────────────────────────────
    if (macdEl) {
      _macd = LightweightCharts.createChart(macdEl, {
        ...BASE_OPTS,
        width:  macdEl.clientWidth,
        height: macdEl.clientHeight || 110,
        rightPriceScale: { borderColor: '#30363d', scaleMargins: { top: 0.1, bottom: 0.1 } },
      });

      _m.hist = _macd.addHistogramSeries({
        priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: false,
      });
      _m.dif  = _macd.addLineSeries({ color: C.dif, lineWidth: 1.5,
                                       priceLineVisible: false, lastValueVisible: true });
      _m.dea  = _macd.addLineSeries({ color: C.dea, lineWidth: 1.5,
                                       priceLineVisible: false, lastValueVisible: true });

      // ── 双向时间轴同步 ──────────────────────────────────
      let _syncing = false;
      _main.timeScale().subscribeVisibleLogicalRangeChange(range => {
        if (_syncing || !range) return;
        _syncing = true;
        _macd.timeScale().setVisibleLogicalRange(range);
        _syncing = false;
      });
      _macd.timeScale().subscribeVisibleLogicalRangeChange(range => {
        if (_syncing || !range) return;
        _syncing = true;
        _main.timeScale().setVisibleLogicalRange(range);
        _syncing = false;
      });

      // ── 双向十字线同步 ──────────────────────────────────
      _main.subscribeCrosshairMove(param => {
        if (!param.point) return;
        try { _macd.setCrosshairPosition(param.point.x, 0, _m.hist); } catch(_) {}
      });
      _macd.subscribeCrosshairMove(param => {
        if (!param.point) return;
        try { _main.setCrosshairPosition(param.point.x, 0, _s.candle); } catch(_) {}
      });
    }

    // ── Hover info 面板 ──────────────────────────────────
    _main.subscribeCrosshairMove(_onHover);

    // ── ResizeObserver 自适应 ────────────────────────────
    const ro = new ResizeObserver(_handleResize);
    ro.observe(mainEl);
    if (macdEl) ro.observe(macdEl);
  }

  // ═══════════════════════════════════════════════════════
  // 数据加载
  // ═══════════════════════════════════════════════════════

  /**
   * 加载图表数据
   * @param {Object} chart - API 返回的 chart 对象
   * @param {Object} ovl   - 当前叠加层开关状态
   */
  function setData(chart, ovl) {
    if (!_main || !chart) return;

    // 快照供 hover 使用
    _lastIndicators = chart;

    // 蜡烛 + 成交量（始终显示）
    _s.candle.setData(chart.klines || []);
    _s.volume.setData(chart.volume || []);

    // 均线
    _s.ma5.setData( ovl.ma ? (chart.ma5  || []) : []);
    _s.ma20.setData(ovl.ma ? (chart.ma20 || []) : []);
    _s.ma60.setData(ovl.ma ? (chart.ma60 || []) : []);

    // 布林带
    _s.bollUp.setData(  ovl.boll ? (chart.boll_up   || []) : []);
    _s.bollMid.setData( ovl.boll ? (chart.boll_mid  || []) : []);
    _s.bollDown.setData(ovl.boll ? (chart.boll_down || []) : []);

    // VWAP
    _s.vwap.setData(ovl.vwap ? (chart.vwap || []) : []);

    // MACD
    if (_m.hist) {
      _m.hist.setData(ovl.macd ? (chart.macd_hist || []) : []);
      _m.dif.setData( ovl.macd ? (chart.macd_dif  || []) : []);
      _m.dea.setData( ovl.macd ? (chart.macd_dea  || []) : []);
    }

    // 滚动到最新
    _main.timeScale().scrollToRealTime();
    if (_macd) _macd.timeScale().scrollToRealTime();
  }

  // ═══════════════════════════════════════════════════════
  // 价格线：支撑/压力 + 交易计划
  // ═══════════════════════════════════════════════════════

  function setPriceLines(sr, plan, showSR) {
    // 先清除所有现有价格线
    _priceLines.forEach(l => { try { _s.candle.removePriceLine(l); } catch(_) {} });
    _priceLines = [];

    const _add = (price, color, title, width = 1, style = 2) => {
      try {
        const pl = _s.candle.createPriceLine({
          price, color, lineWidth: width, lineStyle: style,
          axisLabelVisible: true, title,
        });
        _priceLines.push(pl);
      } catch (_) {}
    };

    // 支撑/压力线（需手动开启）
    if (showSR && sr) {
      (sr.supports    || []).forEach((p, i) => _add(p, C.sup, i === 0 ? `S  ${p.toFixed(0)}` : `S${i+1}`));
      (sr.resistances || []).forEach((p, i) => _add(p, C.res, i === 0 ? `R  ${p.toFixed(0)}` : `R${i+1}`));
    }

    // 交易计划价格线（始终显示）
    if (plan) {
      const L = plan.long,  S = plan.short;
      if (L) {
        _add(L.entry,     C.entry, `多入 ${L.entry.toFixed(0)}`,     1, 0);
        _add(L.stop_loss, C.sl,    `多损 ${L.stop_loss.toFixed(0)}`, 1, 2);
        _add(L.tp1,       C.tp,    `多TP1`,                          1, 2);
      }
      if (S) {
        _add(S.entry,     C.entry, `空入 ${S.entry.toFixed(0)}`,     1, 0);
        _add(S.stop_loss, C.sl,    `空损 ${S.stop_loss.toFixed(0)}`, 1, 2);
        _add(S.tp1,       C.tp,    `空TP1`,                          1, 2);
      }
    }
  }

  // ═══════════════════════════════════════════════════════
  // 叠加层切换
  // ═══════════════════════════════════════════════════════

  function toggleOverlay(name, active, chartData) {
    _ovl[name] = active;

    if (!_main || !chartData) return;

    switch (name) {
      case 'ma':
        _s.ma5.setData( active ? (chartData.ma5  || []) : []);
        _s.ma20.setData(active ? (chartData.ma20 || []) : []);
        _s.ma60.setData(active ? (chartData.ma60 || []) : []);
        break;
      case 'boll':
        _s.bollUp.setData(  active ? (chartData.boll_up   || []) : []);
        _s.bollMid.setData( active ? (chartData.boll_mid  || []) : []);
        _s.bollDown.setData(active ? (chartData.boll_down || []) : []);
        break;
      case 'vwap':
        _s.vwap.setData(active ? (chartData.vwap || []) : []);
        break;
      case 'macd': {
        const macdEl = document.getElementById('chart-macd');
        if (macdEl) {
          if (active) { macdEl.classList.remove('hidden'); }
          else        { macdEl.classList.add('hidden'); }
        }
        if (_m.hist) {
          _m.hist.setData(active ? (chartData.macd_hist || []) : []);
          _m.dif.setData( active ? (chartData.macd_dif  || []) : []);
          _m.dea.setData( active ? (chartData.macd_dea  || []) : []);
        }
        // 触发主图 resize
        setTimeout(() => {
          const me = document.getElementById('chart-main');
          if (_main && me) _main.resize(me.clientWidth, me.clientHeight);
        }, 50);
        break;
      }
    }
  }

  // ═══════════════════════════════════════════════════════
  // Hover info 面板（鼠标悬浮时显示 OHLCV + 指标）
  // ═══════════════════════════════════════════════════════

  function _onHover(param) {
    const el = document.getElementById('hover-info');
    if (!el) return;

    if (!param.time || !param.seriesData) {
      el.classList.add('hidden');
      return;
    }

    const candle = param.seriesData.get(_s.candle);
    if (!candle) { el.classList.add('hidden'); return; }

    // 找到对应时间点的指标数据
    const t = param.time;
    const _find = (arr) => {
      if (!arr || !arr.length) return null;
      const found = arr.find(d => d.time === t);
      return found ? found.value : null;
    };

    const d    = _lastIndicators;
    const ma5  = _find(d.ma5);
    const ma20 = _find(d.ma20);
    const ma60 = _find(d.ma60);
    const rsi  = _find(d.rsi);
    const dif  = _find(d.macd_dif);

    const fmt  = (v, dec = 2) => v != null ? v.toFixed(dec) : '--';
    const priceColor = candle.close >= candle.open ? '#3fb950' : '#f85149';

    document.getElementById('hover-content').innerHTML = `
      <div style="color:#8b949e; font-size:9px; margin-bottom:4px;">${_fmtTime(t)}</div>
      <div>O<span style="color:${priceColor};margin-left:4px;">${fmt(candle.open, 4)}</span>
           H<span style="color:#3fb950;margin-left:4px;">${fmt(candle.high, 4)}</span>
           L<span style="color:#f85149;margin-left:4px;">${fmt(candle.low, 4)}</span>
           C<span style="color:${priceColor};margin-left:4px;">${fmt(candle.close, 4)}</span>
      </div>
      <div style="margin-top:3px;">
        <span style="color:#e3b341;">MA5 ${fmt(ma5)}</span>
        <span style="color:#388bfd; margin-left:8px;">MA20 ${fmt(ma20)}</span>
        <span style="color:#a371f7; margin-left:8px;">MA60 ${fmt(ma60)}</span>
      </div>
      <div style="margin-top:2px;">
        <span style="color:#8b949e;">RSI</span>
        <span style="margin-left:4px; color:${_rsiColor(rsi)}">${fmt(rsi, 1)}</span>
        <span style="color:#8b949e; margin-left:8px;">DIF</span>
        <span style="color:#388bfd; margin-left:4px;">${fmt(dif, 4)}</span>
      </div>`;

    el.classList.remove('hidden');
  }

  function _rsiColor(rsi) {
    if (rsi == null) return '#8b949e';
    if (rsi > 70) return '#f85149';
    if (rsi < 30) return '#3fb950';
    return '#cdd9e5';
  }

  function _fmtTime(unixSec) {
    if (!unixSec) return '';
    const d = new Date(unixSec * 1000);
    return d.toLocaleString('zh-CN', {
      month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', hour12: false,
    });
  }

  // ═══════════════════════════════════════════════════════
  // Resize 处理
  // ═══════════════════════════════════════════════════════

  function _handleResize(entries) {
    for (const entry of entries) {
      const id = entry.target.id;
      const { width, height } = entry.contentRect;
      if (id === 'chart-main' && _main) {
        _main.resize(width, height);
      } else if (id === 'chart-macd' && _macd) {
        _macd.resize(width, height);
      }
    }
  }

  // ════════════════════════════════════════════════════
  // 回测交易标记（新增，不影响任何现有功能）
  // ════════════════════════════════════════════════════

  /**
   * 在主图蜡烛图上渲染回测买卖标记。
   * @param {Array} markers  [{time, position, color, shape, text}, ...]
   *   time     : Unix 秒时间戳（与K线时间轴对齐）
   *   position : 'aboveBar' | 'belowBar'
   *   color    : 颜色字符串
   *   shape    : 'arrowUp' | 'arrowDown'
   *   text     : 标记文字
   */
  function setTradeMarkers(markers) {
    if (!_s.candle || !Array.isArray(markers)) return;
    // lightweight-charts 要求 markers 按 time 升序排列
    const sorted = [...markers].sort((a, b) => a.time - b.time);
    _s.candle.setMarkers(sorted);
  }

  /** 清除主图上的所有回测标记 */
  function clearTradeMarkers() {
    if (!_s.candle) return;
    _s.candle.setMarkers([]);
  }

  // ── 公开 API ──────────────────────────────────────────
  return {
    init,
    setData,
    setPriceLines,
    toggleOverlay,
    setTradeMarkers,
    clearTradeMarkers,
    /** 当前叠加层状态 */
    get overlays() { return { ..._ovl }; },
  };

})(); // Chart
