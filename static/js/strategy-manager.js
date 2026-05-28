/**
 * strategy-manager.js — 策略方案管理器 v1.0
 * =====================================================
 * 职责：
 *   ① showStrategyDetails — 弹窗展示 14 维评分规则全览
 *   ② showSchemeManager   — 策略方案管理（新建/编辑/保存/应用）
 *   ③ 拖拽操作            — 候选指标区 ↔ 已选方案指标区（HTML5 DnD）
 *   ④ 参数编辑            — 双击已选指标弹出参数配置框
 *   ⑤ localStorage 持久化 — 方案数据跨会话保存
 *
 * 设计原则：
 *   — 完全解耦，不修改 App / Chart / Backtest 任何现有逻辑
 *   — 应用方案时仅修改回测面板的阈值输入框，不影响实盘逻辑
 */

const StrategyManager = (() => {

  // ══════════════════════════════════════════════════════════
  // 数据定义：全量指标（对应 indicators/indicators.py）
  // ══════════════════════════════════════════════════════════
  const INDICATORS = [
    {
      id:'ema', name:'EMA', label:'指数移动平均', cat:'趋势类',
      params:[{key:'periods', label:'均线周期（逗号分隔）', type:'text', default:'12,26,50'}]
    },
    {
      id:'ma', name:'MA', label:'简单移动平均', cat:'趋势类',
      params:[{key:'periods', label:'均线周期（逗号分隔）', type:'text', default:'5,10,20,60'}]
    },
    {
      id:'boll', name:'BOLL', label:'布林带', cat:'趋势类',
      params:[
        {key:'period',  label:'均线周期',   type:'number', default:20,  min:5,   max:100},
        {key:'std_dev', label:'标准差倍数', type:'number', default:2.0, min:0.5, max:4, step:0.5}
      ]
    },
    {
      id:'dmi', name:'DMI', label:'动向指标(+DI/-DI/ADX)', cat:'趋势类',
      params:[
        {key:'period',     label:'DI周期',  type:'number', default:14, min:5, max:50},
        {key:'adx_period', label:'ADX周期', type:'number', default:14, min:5, max:50}
      ]
    },
    {
      id:'rsi', name:'RSI', label:'相对强弱指数', cat:'超买超卖',
      params:[{key:'period', label:'计算周期', type:'number', default:14, min:2, max:100}]
    },
    {
      id:'kdj', name:'KDJ', label:'随机指标(K/D/J)', cat:'超买超卖',
      params:[
        {key:'period',   label:'RSV周期', type:'number', default:9, min:3, max:50},
        {key:'k_smooth', label:'K值平滑', type:'number', default:3, min:1, max:10},
        {key:'d_smooth', label:'D值平滑', type:'number', default:3, min:1, max:10}
      ]
    },
    {
      id:'cci', name:'CCI', label:'顺势指标', cat:'超买超卖',
      params:[{key:'period', label:'计算周期', type:'number', default:20, min:5, max:100}]
    },
    {
      id:'wr', name:'WR', label:'威廉指标', cat:'超买超卖',
      params:[{key:'period', label:'计算周期', type:'number', default:14, min:2, max:100}]
    },
    {
      id:'macd', name:'MACD', label:'MACD动量指标', cat:'核心指标',
      params:[
        {key:'fast',   label:'快线周期',   type:'number', default:12, min:3,  max:50},
        {key:'slow',   label:'慢线周期',   type:'number', default:26, min:5,  max:100},
        {key:'signal', label:'信号线周期', type:'number', default:9,  min:3,  max:30}
      ]
    },
    {
      id:'sar', name:'SAR', label:'抛物线转向止损', cat:'核心指标',
      params:[
        {key:'step',     label:'加速因子步长', type:'number', default:0.02, min:0.01, max:0.1,  step:0.01},
        {key:'max_step', label:'加速因子上限', type:'number', default:0.2,  min:0.05, max:0.5,  step:0.05}
      ]
    },
    {
      id:'atr', name:'ATR', label:'真实波动幅度均值', cat:'高阶量化',
      params:[{key:'period', label:'Wilder平滑周期', type:'number', default:14, min:2, max:100}]
    },
    {
      id:'vwap', name:'VWAP', label:'成交量加权均价', cat:'高阶量化',
      params:[]
    },
    {
      id:'mfi', name:'MFI', label:'资金流量指标', cat:'高阶量化',
      params:[{key:'period', label:'计算周期', type:'number', default:14, min:2, max:100}]
    },
    {
      id:'vol', name:'VOL', label:'成交量均线+量比', cat:'成交量类',
      params:[
        {key:'short', label:'短期均线周期', type:'number', default:5,  min:2, max:20},
        {key:'long',  label:'长期均线周期', type:'number', default:10, min:5, max:50}
      ]
    },
    {
      id:'obv', name:'OBV', label:'能量潮', cat:'成交量类',
      params:[]
    },
    {
      id:'vr', name:'VR', label:'成交量比率(涨跌量比)', cat:'成交量类',
      params:[{key:'period', label:'统计周期', type:'number', default:26, min:5, max:100}]
    },
  ];

  // ══════════════════════════════════════════════════════════
  // 数据定义：14 维评分规则（对应 trading_plan.py calc_signal_score）
  // 总分 14 = 2+2+1+2+1+1+1+1+1+1+1
  // ══════════════════════════════════════════════════════════
  const SCORING_RULES = [
    {
      name:'EMA 趋势排列', max:2, icon:'📈',
      long: 'EMA12 > EMA26 > EMA50 → +2；EMA12 > EMA26 → +1',
      short:'EMA12 < EMA26 < EMA50 → +2；EMA12 < EMA26 → +1',
      note: '多头排列代表短期动能强于长期，是上涨趋势的核心确认信号'
    },
    {
      name:'MACD 金叉/死叉', max:2, icon:'⚡',
      long: 'DIF 上穿 DEA（金叉）→ +2；MACD 柱状扩张（正向）→ +1',
      short:'DIF 下穿 DEA（死叉）→ +2；MACD 柱状扩张（负向）→ +1',
      note: 'MACD 金叉是最经典的做多信号，零轴上方金叉比零轴下方金叉更可靠'
    },
    {
      name:'RSI 位置', max:1, icon:'💫',
      long: '50 < RSI < 70（多头强势区）→ +1；RSI ≤ 30（超卖）→ +1',
      short:'30 < RSI ≤ 50（空头弱势区）→ +1；RSI ≥ 70（超买）→ +1',
      note: 'RSI > 50 代表多头主导，< 50 代表空头主导，50 是分水岭'
    },
    {
      name:'KDJ 金叉/死叉', max:2, icon:'🌊',
      long: 'K < 50 处 K 上穿 D（低位金叉）→ +2；K > D → +1',
      short:'K > 50 处 K 下穿 D（高位死叉）→ +2；K < D → +1',
      note: '低位金叉（K < 50）是最强多头信号，建议配合 MACD 共振'
    },
    {
      name:'CCI 强弱', max:1, icon:'🎯',
      long: 'CCI > +100（突破强势区）→ +1',
      short:'CCI < -100（突破弱势区）→ +1',
      note: 'CCI 突破 ±100 是趋势加速信号；±200 是极端状态，需谨慎'
    },
    {
      name:'DMI 趋势方向', max:1, icon:'🧭',
      long: 'ADX > 20 且 +DI > -DI（多头方向力量占优）→ +1',
      short:'ADX > 20 且 -DI > +DI（空头方向力量占优）→ +1',
      note: 'ADX < 20 时无明显趋势，横盘震荡期 DMI 信号无效，应忽略'
    },
    {
      name:'SAR 趋势', max:1, icon:'🔄',
      long: 'SAR_TREND = 1（价格在 SAR 抛物线上方）→ +1',
      short:'SAR_TREND = -1（价格在 SAR 抛物线下方）→ +1',
      note: 'SAR 同时是追踪止损线和趋势方向判断工具，方向切换即趋势反转'
    },
    {
      name:'布林带位置', max:1, icon:'📊',
      long: '%B < 0.20（价格触及/突破布林下轨）→ +1',
      short:'%B > 0.80（价格触及/突破布林上轨）→ +1',
      note: '布林带下轨触碰为超卖，上轨触碰为超买；带宽收窄预示即将大幅突破'
    },
    {
      name:'MFI 资金流', max:1, icon:'💰',
      long: 'MFI > 60（资金净流入，主力吸筹）→ +1',
      short:'MFI < 40（资金净流出，主力派发）→ +1',
      note: 'MFI 是「带量的 RSI」，能反映主力资金真实动向，比纯价格指标更可靠'
    },
    {
      name:'成交量配合', max:1, icon:'📦',
      long: 'VOL_RATIO > 1.5 且价格上涨（量价齐升）→ +1',
      short:'VOL_RATIO > 1.5 且价格下跌（量价齐跌）→ +1',
      note: '量价配合是趋势可靠性的重要验证；无量上涨难以持续，无量下跌需警惕'
    },
    {
      name:'多空比', max:1, icon:'⚖️',
      long: '多空比 > 1.3（市场整体仓位偏多）→ +1',
      short:'多空比 < 0.8（市场整体仓位偏空）→ +1',
      note: '多空比反映市场整体仓位情绪，是重要的市场情绪辅助指标'
    },
  ];

  // ── localStorage 持久化 ───────────────────────────────────
  const _KEY = 'qs_strategy_schemes_v1';
  let _schemes = [];
  let _current  = null;   // 正在编辑的方案（深拷贝）
  let _dragZone = null;   // 'candidates' | 'selected'
  let _dragId   = null;   // 被拖拽的指标 id
  let _editId   = null;   // 正在编辑参数的指标 id

  function _load() {
    try { _schemes = JSON.parse(localStorage.getItem(_KEY) || '[]'); }
    catch (_) { _schemes = []; }
  }
  function _save() {
    localStorage.setItem(_KEY, JSON.stringify(_schemes));
  }

  // ── 创建默认方案 ──────────────────────────────────────────
  function _mkDefault(name) {
    const ids = ['ema','macd','rsi','kdj','boll','dmi','sar','mfi','vol'];
    return {
      id:       Date.now() + Math.random(),
      name:     name || '标准方案',
      selected: ids.map(id => {
        const d = INDICATORS.find(i => i.id === id);
        return { id, params: Object.fromEntries((d?.params||[]).map(p=>[p.key, p.default])) };
      }),
    };
  }

  // ══════════════════════════════════════════════════════════
  // ① 策略详情模态
  // ══════════════════════════════════════════════════════════

  function showStrategyDetails() {
    const total = SCORING_RULES.reduce((s, r) => s + r.max, 0);
    const rows  = SCORING_RULES.map((r, i) => `
      <tr>
        <td style="padding:9px 12px;">
          <span style="color:var(--gold);font-weight:800;">${r.icon} ${r.name}</span>
        </td>
        <td style="padding:9px 12px;text-align:center;">
          <span style="background:var(--gold);color:#080806;border-radius:4px;
                       padding:2px 9px;font-weight:900;font-size:11px;">+${r.max}</span>
        </td>
        <td style="padding:9px 12px;color:var(--green);font-size:11px;line-height:1.5;">${r.long}</td>
        <td style="padding:9px 12px;color:var(--red);font-size:11px;line-height:1.5;">${r.short}</td>
        <td style="padding:9px 12px;color:var(--sub);font-size:10px;line-height:1.5;">${r.note}</td>
      </tr>`).join('');

    document.getElementById('sd-tbody').innerHTML = rows;
    document.getElementById('sd-total').textContent = total;
    document.getElementById('strategy-detail-overlay').classList.add('show');
  }

  function hideStrategyDetails() {
    document.getElementById('strategy-detail-overlay').classList.remove('show');
  }

  // ══════════════════════════════════════════════════════════
  // ② 策略方案管理器
  // ══════════════════════════════════════════════════════════

  function showSchemeManager() {
    _load();
    if (!_current) {
      _current = _schemes.length > 0
        ? JSON.parse(JSON.stringify(_schemes[0]))
        : _mkDefault();
    }
    _renderManager();
    document.getElementById('scheme-manager-overlay').classList.add('show');
  }

  function hideSchemeManager() {
    document.getElementById('scheme-manager-overlay').classList.remove('show');
  }

  function _renderManager() {
    // 左侧方案列表
    const listEl = document.getElementById('sm-scheme-list');
    if (listEl) {
      listEl.innerHTML = _schemes.length
        ? _schemes.map(s => `
            <div class="sm-scheme-item${_current?.id === s.id?' active':''}" data-sid="${s.id}">
              <span class="sm-scheme-name-txt">${s.name}</span>
              <span class="sm-scheme-del" data-del="${s.id}">✕</span>
            </div>`).join('')
        : '<div style="color:var(--sub);font-size:11px;padding:8px 0;">暂无保存方案</div>';

      listEl.querySelectorAll('.sm-scheme-item').forEach(el =>
        el.addEventListener('click', e => {
          if (e.target.classList.contains('sm-scheme-del')) return;
          _selectScheme(el.dataset.sid);
        }));
      listEl.querySelectorAll('.sm-scheme-del').forEach(el =>
        el.addEventListener('click', () => _deleteScheme(el.dataset.del)));
    }

    const nameEl = document.getElementById('sm-scheme-name');
    if (nameEl && _current) nameEl.value = _current.name;

    _renderZones();
  }

  // ── 渲染候选区 & 已选区 ─────────────────────────────────
  function _renderZones() {
    const selIds = (_current?.selected || []).map(s => s.id);
    const cats   = [...new Set(INDICATORS.map(i => i.cat))];

    // 候选区（未选中的指标）
    let candHtml = '';
    cats.forEach(cat => {
      const inCat = INDICATORS.filter(i => i.cat === cat && !selIds.includes(i.id));
      if (!inCat.length) return;
      candHtml += `<div class="sm-cat-label">${cat}</div>`;
      candHtml += inCat.map(ind => `
        <div class="sm-ind-card" draggable="true" data-ind="${ind.id}" data-zone="candidates"
             title="拖拽到右侧或点击 ＋ 添加到方案">
          <span class="sm-ind-name">${ind.name}</span>
          <span class="sm-ind-lbl">${ind.label}</span>
          <span class="sm-ind-plus" data-add="${ind.id}">＋</span>
        </div>`).join('');
    });

    // 已选区
    let selHtml = '';
    (_current?.selected || []).forEach(sel => {
      const def = INDICATORS.find(i => i.id === sel.id);
      if (!def) return;
      const pStr = def.params.length
        ? def.params.map(p => `${p.label}: <b>${sel.params[p.key]??p.default}</b>`).join('<br>')
        : '';
      selHtml += `
        <div class="sm-sel-card${def.params.length?' sm-editable':''}" draggable="true"
             data-ind="${sel.id}" data-zone="selected"
             ${def.params.length ? `data-edit="${sel.id}" title="双击编辑参数"` : 'title="无参数可配置"'}>
          <div class="sm-sel-row">
            <span class="sm-ind-name" style="color:var(--gold);">${def.name}</span>
            <span class="sm-sel-rm" data-rm="${sel.id}">✕</span>
          </div>
          <div class="sm-ind-lbl">${def.label}</div>
          ${pStr ? `<div class="sm-ind-params">${pStr}</div>` : ''}
          ${def.params.length ? '<div class="sm-edit-hint">双击编辑参数</div>' : ''}
        </div>`;
    });

    const candEl = document.getElementById('sm-candidates');
    const selEl  = document.getElementById('sm-selected');

    if (candEl) {
      candEl.innerHTML = candHtml ||
        '<div style="color:var(--sub);font-size:11px;padding:12px;text-align:center;">所有指标均已添加到方案中</div>';
      candEl.querySelectorAll('.sm-ind-plus').forEach(el =>
        el.addEventListener('click', e => { e.stopPropagation(); _addInd(el.dataset.add); }));
      _bindDrag(candEl, 'candidates');
    }
    if (selEl) {
      selEl.innerHTML = selHtml ||
        '<div style="color:var(--sub);font-size:11px;padding:20px;text-align:center;">← 从左侧拖入指标<br>或点击「＋」按钮添加</div>';
      selEl.querySelectorAll('.sm-sel-rm').forEach(el =>
        el.addEventListener('click', e => { e.stopPropagation(); _rmInd(el.dataset.rm); }));
      selEl.querySelectorAll('[data-edit]').forEach(el =>
        el.addEventListener('dblclick', () => _openParamEditor(el.dataset.edit)));
      _bindDrag(selEl, 'selected');
    }
  }

  function _bindDrag(container, zone) {
    container.querySelectorAll('[draggable="true"]').forEach(el => {
      el.addEventListener('dragstart', e => {
        _dragZone = zone;
        _dragId   = el.dataset.ind;
        e.dataTransfer.effectAllowed = 'move';
        requestAnimationFrame(() => el.classList.add('dragging'));
      });
      el.addEventListener('dragend', () => {
        el.classList.remove('dragging');
        document.querySelectorAll('.sm-drop-zone').forEach(z => z.classList.remove('drag-over'));
      });
    });
  }

  // ── Drop zone 回调（由 HTML ondragover/ondrop 调用）────────
  function _onDragOver(evt, zone) {
    evt.preventDefault();
    evt.dataTransfer.dropEffect = 'move';
    document.getElementById(zone === 'selected' ? 'sm-selected' : 'sm-candidates')
            ?.classList.add('drag-over');
  }
  function _onDragLeave(zone) {
    document.getElementById(zone === 'selected' ? 'sm-selected' : 'sm-candidates')
            ?.classList.remove('drag-over');
  }
  function _onDrop(evt, targetZone) {
    evt.preventDefault();
    document.getElementById(targetZone === 'selected' ? 'sm-selected' : 'sm-candidates')
            ?.classList.remove('drag-over');
    if (!_dragId || _dragZone === targetZone) return;
    if (targetZone === 'selected') _addInd(_dragId);
    else                           _rmInd(_dragId);
    _dragZone = null; _dragId = null;
  }

  function _addInd(id) {
    if (!_current) return;
    const def = INDICATORS.find(i => i.id === id);
    if (!def || _current.selected.some(s => s.id === id)) return;
    _current.selected.push({
      id,
      params: Object.fromEntries((def.params||[]).map(p => [p.key, p.default])),
    });
    _renderZones();
  }
  function _rmInd(id) {
    if (!_current) return;
    _current.selected = _current.selected.filter(s => s.id !== id);
    _renderZones();
  }

  // ══════════════════════════════════════════════════════════
  // ③ 参数编辑器
  // ══════════════════════════════════════════════════════════

  function _openParamEditor(id) {
    _editId = id;
    const def = INDICATORS.find(i => i.id === id);
    const sel = _current?.selected?.find(s => s.id === id);
    if (!def || !sel || !def.params.length) return;

    document.getElementById('pe-title').textContent = `${def.name} — ${def.label} 参数设置`;
    document.getElementById('pe-form').innerHTML = def.params.map(p => {
      const v = sel.params[p.key] ?? p.default;
      const inp = p.type === 'text'
        ? `<input type="text" class="pe-input" id="pe-${p.key}" value="${v}">`
        : `<input type="number" class="pe-input" id="pe-${p.key}"
               value="${v}" min="${p.min??''}" max="${p.max??''}" step="${p.step??1}">`;
      return `
        <div style="margin-bottom:12px;">
          <label style="font-size:11px;color:var(--sub);display:block;margin-bottom:4px;">${p.label}</label>
          ${inp}
        </div>`;
    }).join('');

    document.getElementById('param-editor-overlay').classList.add('show');
  }

  function _saveParams() {
    const def = INDICATORS.find(i => i.id === _editId);
    const sel = _current?.selected?.find(s => s.id === _editId);
    if (!def || !sel) return;
    def.params.forEach(p => {
      const el = document.getElementById(`pe-${p.key}`);
      if (el) sel.params[p.key] = p.type === 'text' ? el.value : parseFloat(el.value);
    });
    hideParamEditor();
    _renderZones();
  }

  function hideParamEditor() {
    document.getElementById('param-editor-overlay').classList.remove('show');
    _editId = null;
  }

  // ══════════════════════════════════════════════════════════
  // ④ 方案管理操作
  // ══════════════════════════════════════════════════════════

  function _selectScheme(sid) {
    const s = _schemes.find(s => String(s.id) === String(sid));
    if (s) { _current = JSON.parse(JSON.stringify(s)); _renderManager(); }
  }

  function _deleteScheme(sid) {
    if (!confirm('确认删除该方案？')) return;
    _schemes = _schemes.filter(s => String(s.id) !== String(sid));
    _save();
    if (String(_current?.id) === String(sid)) _current = null;
    _renderManager();
  }

  function newScheme() {
    _current = _mkDefault('新方案 ' + (_schemes.length + 1));
    _renderManager();
  }

  function saveScheme() {
    if (!_current) return;
    const nameEl = document.getElementById('sm-scheme-name');
    if (nameEl && nameEl.value.trim()) _current.name = nameEl.value.trim();
    const idx = _schemes.findIndex(s => s.id === _current.id);
    if (idx >= 0) _schemes[idx] = JSON.parse(JSON.stringify(_current));
    else          _schemes.push(JSON.parse(JSON.stringify(_current)));
    _save();
    _renderManager();
    _toast('✅ 方案「' + _current.name + '」已保存');
  }

  function applyScheme() {
    if (!_current) return;
    // 根据已选指标中含有的评分维度数量，推算合理阈值
    const scoreDimIds = ['ema','macd','rsi','kdj','cci','dmi','sar','boll','mfi','vol'];
    const selIds      = (_current.selected || []).map(s => s.id);
    const activeDims  = scoreDimIds.filter(id => selIds.includes(id)).length;
    const suggested   = Math.max(3, Math.round(activeDims * 0.55));

    const ltEl = document.getElementById('bt-long-thr');
    const stEl = document.getElementById('bt-short-thr');
    if (ltEl) ltEl.value = suggested;
    if (stEl) stEl.value = suggested;

    hideSchemeManager();
    _toast(`✅ 方案「${_current.name}」已应用 · 建议阈值: ${suggested} 分（${activeDims} 个评分维度）`);
  }

  // ── Toast 通知 ────────────────────────────────────────────
  function _toast(msg) {
    let el = document.getElementById('sm-toast');
    if (!el) {
      el = document.createElement('div');
      el.id = 'sm-toast';
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove('show'), 2800);
  }

  // ══════════════════════════════════════════════════════════
  // 初始化
  // ══════════════════════════════════════════════════════════

  function init() {
    _load();

    // 策略详情
    document.getElementById('btn-view-strategy')?.addEventListener('click', showStrategyDetails);
    document.getElementById('btn-close-sd')?.addEventListener('click', hideStrategyDetails);
    document.getElementById('strategy-detail-overlay')?.addEventListener('click', e => {
      if (e.target === e.currentTarget) hideStrategyDetails();
    });

    // 方案管理器
    document.getElementById('btn-scheme-manager')?.addEventListener('click', showSchemeManager);
    document.getElementById('btn-close-sm')?.addEventListener('click', hideSchemeManager);
    document.getElementById('btn-new-scheme')?.addEventListener('click', newScheme);
    document.getElementById('btn-save-scheme')?.addEventListener('click', saveScheme);
    document.getElementById('btn-apply-scheme')?.addEventListener('click', applyScheme);
    document.getElementById('scheme-manager-overlay')?.addEventListener('click', e => {
      if (e.target === e.currentTarget) hideSchemeManager();
    });

    // 参数编辑器
    document.getElementById('btn-close-pe')?.addEventListener('click', hideParamEditor);
    document.getElementById('pe-confirm')?.addEventListener('click', _saveParams);
    document.getElementById('param-editor-overlay')?.addEventListener('click', e => {
      if (e.target === e.currentTarget) hideParamEditor();
    });
  }

  document.addEventListener('DOMContentLoaded', init);

  // ── 公开接口 ──────────────────────────────────────────────
  return {
    showStrategyDetails,
    hideStrategyDetails,
    showSchemeManager,
    hideSchemeManager,
    hideParamEditor,
    newScheme,
    saveScheme,
    applyScheme,
    // Drop zone 处理（HTML 内联 ondragover/ondrop 调用）
    _onDragOver,
    _onDragLeave,
    _onDrop,
  };

})(); // StrategyManager
