const $ = (id) => document.getElementById(id);

const state = { data: null };

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[ch]));
}

function fmtInt(value) {
  if (value === null || value === undefined) return '—';
  return Number(value || 0).toLocaleString('zh-CN');
}

function fmtFloat(value, digits = 2) {
  if (value === null || value === undefined) return '—';
  return Number(value).toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function fmtShare(value) {
  if (value === null || value === undefined) return '—';
  return `${(Number(value) * 100).toFixed(2)}%`;
}

function fmtPct(value) {
  if (value === null || value === undefined) return '<span class="muted">不可比</span>';
  const cls = Number(value) >= 0 ? 'positive' : 'negative';
  return `<span class="${cls}">${Number(value) >= 0 ? '+' : ''}${Number(value).toFixed(2)}%</span>`;
}

function shortTime(value) {
  if (!value) return '—';
  return String(value).replace('T', ' ').replace('+08:00', '');
}

function table(container, headers, rows, empty = '无数据') {
  if (!rows.length) {
    container.innerHTML = `<p class="muted">${esc(empty)}</p>`;
    return;
  }
  container.innerHTML = `<table><thead><tr>${headers.map((h, i) => `<th class="${i === 0 ? 'left' : ''}">${esc(h)}</th>`).join('')}</tr></thead>` +
    `<tbody>${rows.map((row) => `<tr>${row.map((cell, i) => `<td class="${i === 0 ? 'left' : ''}">${typeof cell === 'string' && cell.startsWith('<') ? cell : esc(cell)}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}

function card(label, value, sub = '', cls = '') {
  return `<div class="card ${cls}"><div class="label">${esc(label)}</div><div class="value">${esc(value)}</div><div class="sub">${esc(sub)}</div></div>`;
}

function scopeMap() {
  return Object.fromEntries((state.data.scopes || []).map((row) => [row.scope, row]));
}

function firstRecoveryRow(scope = 'all') {
  return (state.data.rate_limit_recovery || []).find((row) => row.model_scope === scope) || null;
}

function recoveryRateText() {
  const row = firstRecoveryRow('all');
  return row && row.estimated_recovery_total_tokens_per_hour !== null && row.estimated_recovery_total_tokens_per_hour !== undefined
    ? fmtInt(Math.round(row.estimated_recovery_total_tokens_per_hour))
    : '—';
}

function renderRecovery() {
  const rows = state.data.rate_limit_recovery || [];
  const seen = new Set();
  const intervals = [];
  for (const row of rows) {
    if (seen.has(row.pair_key)) continue;
    seen.add(row.pair_key);
    intervals.push([
      shortTime(row.first_hit_local),
      shortTime(row.first_reset_local),
      shortTime(row.second_hit_local),
      fmtFloat(row.hit_to_hit_minutes),
      fmtFloat(row.reset_to_second_hit_minutes),
    ]);
  }
  table($('recovery-intervals'), ['首次命中', '首次 reset', '第二次命中', '命中间隔 min', 'reset后可运行 min'], intervals, '只有一个限额 episode，暂无可比较 pair');

  const tokenRows = rows.map((row) => [
    row.model_scope === 'all' ? '全部模型' : row.model_scope,
    fmtInt(row.window_generations),
    fmtInt(row.window_input_tokens),
    fmtInt(row.window_output_tokens),
    fmtInt(row.window_cache_read_tokens),
    fmtInt(row.window_cache_creation_tokens),
    fmtInt(row.window_context_input_tokens),
    fmtInt(row.window_total_tokens),
    fmtInt(row.hit_window_total_tokens),
    row.estimated_recovery_total_tokens_per_hour == null ? '—' : fmtInt(Math.round(row.estimated_recovery_total_tokens_per_hour)),
    row.estimated_recovery_output_tokens_per_hour == null ? '—' : fmtInt(Math.round(row.estimated_recovery_output_tokens_per_hour)),
  ]);
  table($('recovery-tokens'), ['模型口径', 'gen', '输入', '输出', '缓存读', '缓存写', '上下文输入', 'reset后total', '命中窗口total', '估算恢复total/h', '输出/h'], tokenRows, '无恢复窗口数据');
}

function renderKpis() {
  const d = state.data;
  const sm = scopeMap();
  const trailing = sm.trailing_24h_to_limit_all || {};
  const todayLimit = sm.today_through_limit_all || {};
  const ep = d.rate_limit_episode || {};
  $('kpis').innerHTML = [
    card('首次命中限额', shortTime(ep.first_seen_local), ep.reset_at_local ? `reset ${shortTime(ep.reset_at_local)}` : '无 reset', 'warn'),
    card('限额前 24h total', fmtInt(trailing.total_tokens), `${fmtInt(trailing.generations)} generations`),
    card('当天截至 limit total', fmtInt(todayLimit.total_tokens), `${fmtInt(todayLimit.generations)} generations`),
    card('24h 缓存读取占比', fmtShare(trailing.cache_read_share), `${fmtInt(trailing.cache_read_tokens)} cache read`),
    card('等效恢复速率', recoveryRateText(), 'total tokens / hour（观察折算）'),
  ].join('');
}

function renderLimit() {
  const d = state.data;
  const ep = d.rate_limit_episode;
  if (!ep) {
    $('limit-details').innerHTML = '<p class="muted">未发现 free model rate limit。</p>';
    return;
  }
  const ev = d.rate_limit_evidence || {};
  $('limit-details').innerHTML = `<dl class="kv">
    <div><dt>首次命中（本地）</dt><dd>${esc(ep.first_seen_local)}</dd></div>
    <div><dt>首次命中（UTC）</dt><dd>${esc(ep.first_seen_utc)}</dd></div>
    <div><dt>提示重置（本地）</dt><dd>${esc(ep.reset_at_local || '—')}</dd></div>
    <div><dt>关联 session</dt><dd>${esc(ep.session_ids || '—')}</dd></div>
    <div><dt>证据位置</dt><dd>${esc(ev.source_file || '—')}${ev.line_number ? ':' + esc(ev.line_number) : ''}</dd></div>
    <div><dt>原始错误</dt><dd>${esc(ep.message || '—')}</dd></div>
  </dl>
  <p class="muted">限额日志不写模型名；模型上下文需用限额前成功 generation 推断。SWE 系列的 cache_creation_tokens 不上报，0 仅代表没有已上报值。</p>`;
}

function renderScopes() {
  const rows = (state.data.scopes || []).map((r) => [
    r.label,
    fmtInt(r.generations),
    fmtInt(r.input_tokens),
    fmtInt(r.output_tokens),
    fmtInt(r.cache_read_tokens),
    fmtInt(r.cache_creation_tokens),
    fmtShare(r.generations ? (r.cache_creation_reported_generations || 0) / r.generations : null),
    fmtInt(r.context_input_tokens),
    fmtInt(r.total_tokens),
    fmtShare(r.cache_read_share),
  ]);
  table($('scope-table'), ['口径', 'gen', '输入/写入', '输出', '缓存读', '缓存写(已报)', '缓存写覆盖率', '上下文输入', 'total', '缓存读率'], rows);
}

function renderProjectBars() {
  const rows = state.data.projects || [];
  const max = Math.max(...rows.map((r) => r.total_tokens || 0), 1);
  $('project-bars').innerHTML = rows.slice(0, 10).map((r) => {
    const width = Math.max(1, (r.total_tokens || 0) / max * 100);
    return `<div class="bar-row" title="${esc(r.working_directory || '')}">
      <div class="bar-name">${esc(r.project_name)}</div>
      <div class="bar-track"><div class="bar-fill" style="width:${width}%"></div></div>
      <div class="bar-value">${fmtInt(r.total_tokens)}</div>
    </div>`;
  }).join('') || '<p class="muted">无数据</p>';
}

function renderComposition() {
  const r = scopeMap().trailing_24h_to_limit_all || {};
  const total = r.total_tokens || 0;
  const parts = [
    ['普通输入/写入', r.input_tokens || 0, 'input'],
    ['缓存读取', r.cache_read_tokens || 0, 'read'],
    ['缓存写入(已报)', r.cache_creation_tokens || 0, 'write'],
    ['输出', r.output_tokens || 0, 'output'],
  ];
  const width = (v) => total ? Math.max(.25, v / total * 100) : 0;
  $('composition').innerHTML = `<div class="stack">${parts.map(([name, value, cls]) => `<div class="${cls}" style="width:${width(value)}%" title="${esc(name)} ${fmtInt(value)}"></div>`).join('')}</div>` +
    `<div class="legend">${parts.map(([name, value, cls]) => `<span><i class="${cls}" style="background:${{input:'#6aa6ff',read:'#7ee0c3',write:'#f5b35f',output:'#d38aff'}[cls]}"></i>${esc(name)}：${fmtInt(value)}（${total ? fmtShare(value / total) : '—'}）</span>`).join('')}</div>` +
    `<p class="muted">占比基数为 total tokens = context input + output。缓存写入仅统计源数据已上报部分。</p>`;
}

function renderProjectTable() {
  const rows = (state.data.projects || []).map((r) => [
    r.project_name,
    fmtInt(r.total_tokens),
    fmtInt(r.generations),
    fmtInt(r.input_tokens),
    fmtInt(r.output_tokens),
    fmtInt(r.cache_read_tokens),
    fmtInt(r.cache_creation_tokens),
    fmtShare(r.cache_read_share),
    fmtFloat(r.avg_output_tps),
    fmtFloat(r.peak_minute_total_tps),
    shortTime(r.peak_minute_local),
  ]);
  table($('project-table'), ['项目', 'total', 'gen', '输入', '输出', '缓存读', '缓存写(已报)', '缓存读率', '平均输出 tok/s', '峰值分钟 total tok/s', '峰值分钟'], rows);
}

function renderModelsSessions() {
  const models = (state.data.models || []).map((r) => [
    r.generation_model,
    fmtInt(r.total_tokens),
    fmtInt(r.generations),
    fmtInt(r.input_tokens),
    fmtInt(r.output_tokens),
    fmtInt(r.cache_read_tokens),
    fmtShare(r.cache_read_share),
    fmtFloat(r.avg_output_tps),
    fmtFloat(r.p95_total_time_ms, 0),
  ]);
  table($('model-table'), ['模型', 'total', 'gen', '输入', '输出', '缓存读', '缓存读率', '平均输出 tok/s', 'p95 ms'], models);

  const sessions = (state.data.sessions || []).slice(0, 15).map((r) => [
    r.session_id,
    r.project_name,
    r.models || '—',
    fmtInt(r.total_tokens),
    fmtInt(r.generations),
    fmtShare(r.cache_read_share),
    fmtFloat(r.avg_output_tps),
  ]);
  table($('session-table'), ['session', '项目', '模型', 'total', 'gen', '缓存读率', '平均输出 tok/s'], sessions);
}

function lineChart(rows, key, container) {
  if (!rows.length) {
    container.innerHTML = '<p class="muted">无数据</p>';
    return;
  }
  const width = Math.max(760, rows.length * 16);
  const height = 270;
  const padL = 62, padR = 16, padT = 18, padB = 38;
  const max = Math.max(...rows.map((r) => Number(r[key] || 0)), 1);
  const x = (i) => padL + (rows.length === 1 ? 0 : i / (rows.length - 1)) * (width - padL - padR);
  const y = (v) => padT + (1 - Number(v || 0) / max) * (height - padT - padB);
  const points = rows.map((r, i) => `${x(i).toFixed(1)},${y(r[key]).toFixed(1)}`).join(' ');
  const area = `${padL},${height - padB} ${points} ${width - padR},${height - padB}`;
  const ticks = [0, .25, .5, .75, 1].map((f) => {
    const yy = padT + f * (height - padT - padB);
    const value = max * (1 - f);
    return `<line class="chart-grid" x1="${padL}" x2="${width - padR}" y1="${yy}" y2="${yy}"/><text x="8" y="${yy + 4}">${fmtInt(value)}</text>`;
  }).join('');
  const labels = [0, Math.floor(rows.length / 2), rows.length - 1].map((idx) => {
    const xx = x(idx);
    return `<text x="${xx - 32}" y="${height - 10}">${esc(rows[idx].hour_key || '')}</text>`;
  }).join('');
  const circles = rows.map((r, i) => `<circle class="chart-point" cx="${x(i)}" cy="${y(r[key])}" r="3"><title>${esc(r.hour_key)} · total ${fmtInt(r.total_tokens)} · output ${fmtInt(r.output_tokens)} · gen ${fmtInt(r.generations)}</title></circle>`).join('');
  container.innerHTML = `<svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-label="hourly token trend">
    ${ticks}<polygon class="chart-area" points="${area}"/><polyline class="chart-line" points="${points}"/>${circles}${labels}
  </svg>`;
}

function renderTrends() {
  lineChart(state.data.hourly_series || [], 'total_tokens', $('hourly-chart'));
  const hours = (state.data.hourly_peaks || []).slice(0, 12).map((r) => [
    r.hour_key,
    fmtInt(r.total_tokens),
    fmtFloat((r.total_tokens || 0) / 3600),
    fmtInt(r.output_tokens),
    fmtFloat((r.output_tokens || 0) / 3600),
    fmtInt(r.generations),
  ]);
  table($('hourly-peaks'), ['小时', 'total', 'total tok/s', '输出', '输出 tok/s', 'gen'], hours);

  const minutes = (state.data.minute_peaks || []).slice(0, 20).map((r) => [
    r.minute_key,
    r.project_name,
    fmtInt(r.total_tokens),
    fmtFloat(r.total_tokens_per_sec),
    fmtInt(r.input_tokens),
    fmtInt(r.output_tokens),
    fmtFloat(r.output_tokens_per_sec),
    fmtInt(r.cache_read_tokens),
    fmtInt(r.cache_creation_tokens),
    fmtInt(r.generations),
  ]);
  table($('minute-peaks'), ['分钟', '项目', 'total', 'total tok/s', '输入', '输出', '输出 tok/s', '缓存读', '缓存写', 'gen'], minutes);
}

function comparisonsBy(type) {
  return Object.fromEntries((state.data.comparisons || []).filter((r) => r.period_type === type).map((r) => [r.period_key, r]));
}

function renderPeriods() {
  const cd = comparisonsBy('daily');
  const dailyRows = (state.data.daily || []).map((r) => {
    const c = cd[r.period_key] || {};
    return [
      r.period_key,
      fmtInt(r.total_tokens),
      fmtInt(r.generations),
      fmtInt(r.input_tokens),
      fmtInt(r.output_tokens),
      fmtInt(r.cache_read_tokens),
      fmtInt(r.cache_creation_tokens),
      fmtShare(r.cache_read_share),
      fmtPct(c.prev_change_pct),
      fmtPct(c.week_ago_change_pct),
      fmtPct(c.year_ago_change_pct),
      r.is_partial ? '是' : '否',
    ];
  });
  table($('daily-table'), ['日期', 'total', 'gen', '输入', '输出', '缓存读', '缓存写', '缓存读率', '环比', '周同比', '年同比', '边界'], dailyRows);

  const cw = comparisonsBy('weekly');
  const weeklyRows = (state.data.weekly || []).map((r) => {
    const c = cw[r.period_key] || {};
    return [r.period_key, fmtInt(r.total_tokens), fmtInt(r.generations), fmtInt(r.input_tokens), fmtInt(r.output_tokens), fmtInt(r.cache_read_tokens), fmtShare(r.cache_read_share), fmtPct(c.prev_change_pct), fmtPct(c.year_ago_change_pct), r.is_partial ? '是' : '否'];
  });
  table($('weekly-table'), ['周', 'total', 'gen', '输入', '输出', '缓存读', '缓存读率', '环比', '年同比', '边界'], weeklyRows);

  const cm = comparisonsBy('monthly');
  const monthlyRows = (state.data.monthly || []).map((r) => {
    const c = cm[r.period_key] || {};
    return [r.period_key, fmtInt(r.total_tokens), fmtInt(r.generations), fmtInt(r.input_tokens), fmtInt(r.output_tokens), fmtInt(r.cache_read_tokens), fmtShare(r.cache_read_share), fmtPct(c.prev_change_pct), fmtPct(c.year_ago_change_pct), r.is_partial ? '是' : '否'];
  });
  table($('monthly-table'), ['月', 'total', 'gen', '输入', '输出', '缓存读', '缓存读率', '环比', '年同比', '边界'], monthlyRows);
}

async function renderMarkdown() {
  try {
    const response = await fetch('/api/report-markdown', { cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    $('markdown').textContent = payload.markdown || '报告为空';
  } catch (error) {
    $('markdown').textContent = `无法载入 Markdown：${error.message}`;
  }
}

function renderAll() {
  renderKpis();
  renderLimit();
  renderRecovery();
  renderScopes();
  renderProjectBars();
  renderComposition();
  renderProjectTable();
  renderModelsSessions();
  renderTrends();
  renderPeriods();
}

async function load() {
  const status = $('status');
  status.className = 'status';
  status.textContent = '正在载入 dashboard…';
  try {
    const response = await fetch('/api/dashboard', { cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    state.data = await response.json();
    renderAll();
    renderMarkdown();
    const imported = state.data.latest_import?.imported_at_utc || state.data.generated_at_utc;
    status.className = 'status ok';
    status.textContent = `已载入。最近导入：${imported}`;
  } catch (error) {
    status.className = 'status error';
    status.textContent = `载入失败：${error.message}`;
  }
}

$('refresh').addEventListener('click', load);
load();
