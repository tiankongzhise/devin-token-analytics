const $ = (id) => document.getElementById(id);

const state = { data: null, costs: null, tokenMode: "precise", timeMode: "local", serverStopped: false };
const SHUTDOWN_HEADER = 'X-Devin-Token-Analytics-Shutdown';
const SHUTDOWN_HEADER_VALUE = 'confirmed';
const PORTABLE_BUNDLE_HEADER = 'X-Devin-Token-Analytics-Portable-Bundle';
const PORTABLE_BUNDLE_HEADER_VALUE = 'confirmed';
const VERIFY_ANALYSIS_HEADER = 'X-Devin-Token-Analytics-Verify-Analysis';
const VERIFY_ANALYSIS_HEADER_VALUE = 'confirmed';
const PRICING_REFRESH_HEADER = 'X-Devin-Token-Analytics-Refresh-Pricing';
const PRICING_REFRESH_HEADER_VALUE = 'confirmed';

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[ch]));
}

function fmtInt(value) {
  if (value === null || value === undefined) return '—';
  return Number(value || 0).toLocaleString('zh-CN');
}

function fmtTok(value) {
  if (value === null || value === undefined) return '—';
  const n = Number(value || 0);
  if (state.tokenMode === 'precise') return fmtInt(n);
  const abs = Math.abs(n);
  const trim = (x) => x >= 100 ? x.toFixed(0) : x >= 10 ? x.toFixed(1) : x.toFixed(2);
  if (abs >= 1e9) return `${trim(n / 1e9)}b`;
  if (abs >= 1e6) return `${trim(n / 1e6)}m`;
  return `${trim(n / 1e3)}K`;
}

function fmtFloat(value, digits = 2) {
  if (value === null || value === undefined) return '—';
  return Number(value).toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function fmtShare(value) {
  if (value === null || value === undefined) return '—';
  return `${(Number(value) * 100).toFixed(2)}%`;
}

function fmtUsd(value) {
  if (value === null || value === undefined) return '—';
  const n = Number(value);
  if (n !== 0 && Math.abs(n) < 0.01) return `<span title="$${n.toFixed(6)}">$${n.toFixed(4)}</span>`;
  return `$${n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtRate(value) {
  if (value === null || value === undefined) return '<span class="muted">未公布</span>';
  const n = Number(value);
  return `$${n.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 4 })}`;
}

function fmtPct(value) {
  if (value === null || value === undefined) return '<span class="muted">不可比</span>';
  const cls = Number(value) >= 0 ? 'positive' : 'negative';
  return `<span class="${cls}">${Number(value) >= 0 ? '+' : ''}${Number(value).toFixed(2)}%</span>`;
}

function parseTimeValue(value) {
  if (!value) return null;
  let text = String(value).trim();
  // Hour/minute bucket keys are UTC+8 wall time but do not carry a timezone.
  if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(text)) {
    text = text.replace(' ', 'T') + '+08:00';
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(text.replace('+08:00',''))) text = text.replace('+08:00', ':00+08:00');
  } else if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/.test(text)) {
    text += '+08:00';
  }
  const date = new Date(text);
  return Number.isNaN(date.getTime()) ? null : date;
}

function shortTime(value) {
  const date = parseTimeValue(value);
  if (!date) return value || '—';
  const pad = (n) => String(n).padStart(2, '0');
  if (state.timeMode === 'utc') {
    return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())} ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(date.getUTCSeconds())} UTC`;
  }
  const local = new Date(date.getTime() + 8 * 3600 * 1000);
  return `${local.getUTCFullYear()}-${pad(local.getUTCMonth() + 1)}-${pad(local.getUTCDate())} ${pad(local.getUTCHours())}:${pad(local.getUTCMinutes())}:${pad(local.getUTCSeconds())} UTC+8`;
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

function firstRecoveryRow(scope = 'free_models') {
  return (state.data.rate_limit_recovery || []).find((row) => row.model_scope === scope) || null;
}

function recoveryRateText() {
  const row = firstRecoveryRow();
  return row && row.estimated_recovery_total_tokens_per_hour !== null && row.estimated_recovery_total_tokens_per_hour !== undefined
    ? fmtTok(Math.round(row.estimated_recovery_total_tokens_per_hour))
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
    row.model_scope === 'free_models' ? '全部免费模型' : row.model_scope,
    fmtInt(row.window_generations),
    fmtTok(row.window_input_tokens),
    fmtTok(row.window_output_tokens),
    fmtTok(row.window_cache_read_tokens),
    fmtTok(row.window_cache_creation_tokens),
    fmtTok(row.window_context_input_tokens),
    fmtTok(row.window_total_tokens),
    fmtTok(row.hit_window_total_tokens),
    row.estimated_recovery_total_tokens_per_hour == null ? '—' : fmtTok(Math.round(row.estimated_recovery_total_tokens_per_hour)),
    row.estimated_recovery_output_tokens_per_hour == null ? '—' : fmtTok(Math.round(row.estimated_recovery_output_tokens_per_hour)),
    row.smoothed_recovery_total_tokens_per_hour == null ? '—' : fmtTok(Math.round(row.smoothed_recovery_total_tokens_per_hour)),
    fmtInt(row.smoothing_pair_count),
  ]);
  table($('recovery-tokens'), ['模型口径', 'gen', '输入', '输出', '缓存读', '缓存写', '上下文输入', 'reset后total', '命中窗口total', '单窗口total/h', '输出/h', '平滑total/h', '平滑窗口数'], tokenRows, '无恢复窗口数据');
}

function renderKpis() {
  const d = state.data;
  const sm = scopeMap();
  const trailing = sm.trailing_24h_to_limit_all || {};
  const currentFree = sm.current_day_free || {};
  const currentPaid = sm.current_day_paid || {};
  const limitDay = sm.today_through_limit_all || {};
  const ep = d.rate_limit_episode || {};
  $('kpis').innerHTML = [
    card('最近命中限额', shortTime(ep.first_seen_local), ep.reset_at_local ? `reset ${shortTime(ep.reset_at_local)}` : '无 reset', 'warn'),
    card('今日免费 total', fmtTok(currentFree.total_tokens), `${fmtInt(currentFree.generations)} generations · SWE`),
    card('今日付费 total', fmtTok(currentPaid.total_tokens), `${fmtInt(currentPaid.generations)} generations · Claude`),
    card('限额日截至 limit total', fmtTok(limitDay.total_tokens), `${fmtInt(limitDay.generations)} generations`),
    card('限额前 24h total', fmtTok(trailing.total_tokens), `${fmtInt(trailing.generations)} generations`),
    card('24h 缓存读取占比', fmtShare(trailing.cache_read_share), `${fmtTok(trailing.cache_read_tokens)} cache read`),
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
  const firstOfDay = d.rate_limit_first_of_day_episode || {};
  const firstOfDayLine = firstOfDay.first_seen_epoch && firstOfDay.first_seen_epoch !== ep.first_seen_epoch
    ? `<div><dt>当日首次命中</dt><dd>${esc(shortTime(firstOfDay.first_seen_local))}（限额日分析锚点）</dd></div>`
    : '';
  $('limit-details').innerHTML = `<dl class="kv">
    <div><dt>最近命中</dt><dd>${esc(shortTime(ep.first_seen_local))}</dd></div>
    <div><dt>最近命中（UTC）</dt><dd>${esc(ep.first_seen_utc)}</dd></div>
    <div><dt>提示重置</dt><dd>${esc(ep.reset_at_local ? shortTime(ep.reset_at_local) : '—')}</dd></div>
    ${firstOfDayLine}
    <div><dt>关联 session</dt><dd>${esc(ep.session_ids || '—')}</dd></div>
    <div><dt>证据位置</dt><dd>${esc(ev.source_file || '—')}${ev.line_number ? ':' + esc(ev.line_number) : ''}</dd></div>
    <div><dt>原始错误</dt><dd>${esc(ep.message || '—')}</dd></div>
  </dl>
  <p class="muted">限额日志不写模型名；模型上下文需用限额前成功 generation 推断。自 Devin CLI ~3000.18 起限额以 ACP FreeModelLimit 错误投递到对话内部，日志行不带会话标识且限额为账号/设备级；“关联 session”按命中前后免费模型 generation 活动推断。SWE 系列的 cache_creation_tokens 不上报，0 仅代表没有已上报值。</p>`;
  const epRows = (d.rate_limit_episodes || []).slice().reverse().map((row) => [
    shortTime(row.first_seen_local),
    row.reset_at_local ? shortTime(row.reset_at_local) : '—',
    fmtInt(row.event_count),
    row.session_ids || '—',
  ]);
  table($('limit-episodes'), ['首次命中', 'reset', '事件数', '关联 session'], epRows, '未发现 free model rate limit');
}

function renderScopes() {
  const rows = (state.data.scopes || [])
    .filter((r) => !String(r.scope || '').endsWith('_swe_2_1_max'))
    .map((r) => [
    r.label,
    fmtInt(r.generations),
    fmtTok(r.input_tokens),
    fmtTok(r.output_tokens),
    fmtTok(r.cache_read_tokens),
    fmtTok(r.cache_creation_tokens),
    fmtShare(r.generations ? (r.cache_creation_reported_generations || 0) / r.generations : null),
    fmtTok(r.context_input_tokens),
    fmtTok(r.total_tokens),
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
      <div class="bar-value">${fmtTok(r.total_tokens)}</div>
    </div>`;
  }).join('') || '<p class="muted">无数据</p>';
}

function renderComposition() {
  const r = scopeMap().current_day_all || {};
  const total = r.total_tokens || 0;
  const parts = [
    ['普通输入/写入', r.input_tokens || 0, 'input'],
    ['缓存读取', r.cache_read_tokens || 0, 'read'],
    ['缓存写入(已报)', r.cache_creation_tokens || 0, 'write'],
    ['输出', r.output_tokens || 0, 'output'],
  ];
  const width = (v) => total ? Math.max(.25, v / total * 100) : 0;
  $('composition').innerHTML = `<div class="stack">${parts.map(([name, value, cls]) => `<div class="${cls}" style="width:${width(value)}%" title="${esc(name)} ${fmtTok(value)}"></div>`).join('')}</div>` +
    `<div class="legend">${parts.map(([name, value, cls]) => `<span><i class="${cls}" style="background:${{input:'#6aa6ff',read:'#7ee0c3',write:'#f5b35f',output:'#d38aff'}[cls]}"></i>${esc(name)}：${fmtTok(value)}（${total ? fmtShare(value / total) : '—'}）</span>`).join('')}</div>` +
    `<p class="muted">占比基数为 total tokens = context input + output。缓存写入仅统计源数据已上报部分。</p>`;
}

function renderProjectTable() {
  const rows = (state.data.projects || []).map((r) => [
    r.project_name,
    fmtTok(r.total_tokens),
    fmtInt(r.generations),
    fmtTok(r.input_tokens),
    fmtTok(r.output_tokens),
    fmtTok(r.cache_read_tokens),
    fmtTok(r.cache_creation_tokens),
    fmtShare(r.cache_read_share),
    fmtFloat(r.avg_output_tps),
    fmtFloat(r.peak_minute_total_tps),
    shortTime(r.peak_minute_local),
  ]);
  table($('project-table'), ['项目', 'total', 'gen', '输入', '输出', '缓存读', '缓存写(已报)', '缓存读率', '平均输出 tok/s', '峰值分钟 total tok/s', '峰值分钟'], rows);
}

function billingCategory(model) {
  const value = String(model || '').toLowerCase();
  if (value.startsWith('swe-')) return '免费/SWE';
  if (value.startsWith('claude-')) return '付费/Claude';
  if (value === 'compactor') return '内部/未归类';
  return '未知';
}

function renderUsageQuota() {
  const episodes = (state.data.usage_quota_episodes || []).map((r) => [
    shortTime(r.first_seen_local), r.quota_period, fmtInt(r.event_count), r.session_ids || '—', r.message || '—'
  ]);
  table($('quota-episodes'), ['首次命中', 'quota', '事件数', 'session', '原始错误'], episodes, '未发现付费 usage quota 事件');
  const wanted = (r) => (r.quota_period === 'daily' && ['rolling_24h', 'calendar_day'].includes(r.window_type)) ||
    (r.quota_period === 'weekly' && ['rolling_7d', 'calendar_week'].includes(r.window_type));
  const windows = (state.data.usage_quota_windows || []).filter(wanted).map((r) => [
    shortTime(r.hit_local), r.quota_period, r.window_type, fmtInt(r.generations), fmtTok(r.context_input_tokens), fmtTok(r.output_tokens), fmtTok(r.total_tokens)
  ]);
  table($('quota-windows'), ['命中时间', 'quota', '窗口', 'gen', '上下文输入', '输出', 'paid total'], windows, '无付费 quota 对照窗口');
}

function sessionDisplayCell(row) {
  const sessionId = String(row.session_id || '(unknown)');
  const title = String(row.session_title || '').trim();
  const primary = title || sessionId;
  const tooltip = `${primary}\n内部 ID：${sessionId}`;
  return `<span class="session-cell" title="${esc(tooltip)}"><span class="session-title">${esc(primary)}</span></span>`;
}

function renderModelsSessions() {
  const models = (state.data.models || []).map((r) => [
    r.generation_model,
    billingCategory(r.generation_model),
    fmtTok(r.total_tokens),
    fmtInt(r.generations),
    fmtTok(r.input_tokens),
    fmtTok(r.output_tokens),
    fmtTok(r.cache_read_tokens),
    fmtShare(r.cache_read_share),
    fmtFloat(r.avg_output_tps),
    fmtFloat(r.p95_total_time_ms, 0),
  ]);
  table($('model-table'), ['模型', '计费类别', 'total', 'gen', '输入', '输出', '缓存读', '缓存读率', '平均输出 tok/s', 'p95 ms'], models);

  const sessions = (state.data.sessions || []).slice(0, 15).map((r) => [
    sessionDisplayCell(r),
    r.project_name,
    r.models || '—',
    fmtTok(r.total_tokens),
    fmtInt(r.generations),
    fmtShare(r.cache_read_share),
    fmtFloat(r.avg_output_tps),
  ]);
  table($('session-table'), ['session 标题', '项目', '模型', 'total', 'gen', '缓存读率', '平均输出 tok/s'], sessions);
}

function rowsForScope(rows, scope) {
  return (rows || []).filter((row) => row.scope === scope);
}

function shortKey(value) {
  const text = String(value || '');
  return text.length > 30 ? `${text.slice(0, 18)}…${text.slice(-8)}` : text;
}

function dimensionCell(label, key) {
  return `<span title="${esc(key)}">${esc(label || shortKey(key))}</span>`;
}

function renderDimensions() {
  const scope = $('dimension-scope')?.value || 'current_day_all';
  const deviceRows = rowsForScope(state.data.devices, scope).map((r) => [
    dimensionCell(r.device_label, r.device_id),
    fmtTok(r.total_tokens), fmtInt(r.generations), fmtInt(r.sessions), fmtInt(r.accounts),
    fmtTok(r.input_tokens), fmtTok(r.output_tokens), fmtTok(r.cache_read_tokens), shortTime(r.last_finished_at_local),
  ]);
  table($('device-table'), ['设备', 'total', 'gen', 'session', '账号数', '输入', '输出', '缓存读', '最近 generation'], deviceRows, '无设备数据');

  const accountRows = rowsForScope(state.data.accounts, scope).map((r) => [
    dimensionCell(r.account_label, r.account_key),
    fmtTok(r.total_tokens), fmtInt(r.generations), fmtInt(r.sessions), fmtInt(r.devices),
    fmtTok(r.input_tokens), fmtTok(r.output_tokens), fmtTok(r.cache_read_tokens), shortTime(r.last_finished_at_local),
  ]);
  table($('account-table'), ['账号', 'total', 'gen', 'session', '设备数', '输入', '输出', '缓存读', '最近 generation'], accountRows, '无账号数据');

  const crossRows = rowsForScope(state.data.device_accounts, scope).map((r) => [
    dimensionCell(r.device_label, r.device_id), dimensionCell(r.account_label, r.account_key),
    fmtTok(r.total_tokens), fmtInt(r.generations), fmtInt(r.sessions), fmtTok(r.input_tokens), fmtTok(r.output_tokens), fmtTok(r.cache_read_tokens),
  ]);
  table($('device-account-table'), ['设备', '账号', 'total', 'gen', 'session', '输入', '输出', '缓存读'], crossRows, '无设备×账号数据');

  const sync = state.data.sync_status || {};
  const pgConfigured = sync.pg_sync_configured === '1';
  const error = pgConfigured && sync.pg_last_error ? `<p class="negative">最近错误：${esc(sync.pg_last_error)}（${esc(shortTime(sync.pg_last_error_at_utc))}）</p>` : '';
  $('pg-status').innerHTML = `<dl class="kv">
    <div><dt>本机设备</dt><dd>${esc(sync.local_device_label || '—')} <span class="muted">${esc(shortKey(sync.local_device_id))}</span></dd></div>
    <div><dt>待推送事实</dt><dd>${esc(fmtInt(sync.pending_rows))}</dd></div>
    <div><dt>最近成功</dt><dd>${esc(sync.pg_last_success_at_utc ? shortTime(sync.pg_last_success_at_utc) : '尚未成功/未配置')}</dd></div>
    <div><dt>拉取水位</dt><dd>${esc(sync.pg_last_pull_seq || '0')}</dd></div>
    <div><dt>schema</dt><dd>${esc(sync.pg_sync_schema || '—')}</dd></div>
  </dl>${error}<p class="muted">SQLite 是先决写入点；PostgreSQL 失败会保留 outbox 并自动重试。双向模式下远端设备事实会拉回本地后重建聚合。</p>`;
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
    return `<line class="chart-grid" x1="${padL}" x2="${width - padR}" y1="${yy}" y2="${yy}"/><text x="8" y="${yy + 4}">${fmtTok(value)}</text>`;
  }).join('');
  const labels = [0, Math.floor(rows.length / 2), rows.length - 1].map((idx) => {
    const xx = x(idx);
    return `<text x="${xx - 32}" y="${height - 10}">${esc(shortTime(rows[idx].hour_key || '')).slice(5, 16)}</text>`;
  }).join('');
  const circles = rows.map((r, i) => `<circle class="chart-point" cx="${x(i)}" cy="${y(r[key])}" r="3"><title>${esc(shortTime(r.hour_key))} · total ${fmtTok(r.total_tokens)} · output ${fmtInt(r.output_tokens)} · gen ${fmtInt(r.generations)}</title></circle>`).join('');
  container.innerHTML = `<svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-label="hourly token trend">
    ${ticks}<polygon class="chart-area" points="${area}"/><polyline class="chart-line" points="${points}"/>${circles}${labels}
  </svg>`;
}

function renderTrends() {
  lineChart(state.data.hourly_series || [], 'total_tokens', $('hourly-chart'));
  const hours = (state.data.hourly_peaks || []).slice(0, 12).map((r) => [
    shortTime(r.hour_key),
    fmtTok(r.total_tokens),
    fmtFloat((r.total_tokens || 0) / 3600),
    fmtTok(r.output_tokens),
    fmtFloat((r.output_tokens || 0) / 3600),
    fmtInt(r.generations),
  ]);
  table($('hourly-peaks'), ['小时', 'total', 'total tok/s', '输出', '输出 tok/s', 'gen'], hours);

  const minutes = (state.data.minute_peaks || []).slice(0, 20).map((r) => [
    shortTime(r.minute_key),
    r.project_name,
    fmtTok(r.total_tokens),
    fmtFloat(r.total_tokens_per_sec),
    fmtTok(r.input_tokens),
    fmtTok(r.output_tokens),
    fmtFloat(r.output_tokens_per_sec),
    fmtTok(r.cache_read_tokens),
    fmtTok(r.cache_creation_tokens),
    fmtInt(r.generations),
  ]);
  table($('minute-peaks'), ['分钟', '项目', 'total', 'total tok/s', '输入', '输出', '输出 tok/s', '缓存读', '缓存写', 'gen'], minutes);
}

function comparisonsBy(type) {
  return Object.fromEntries((state.data.comparisons || []).filter((r) => r.period_type === type).map((r) => [r.period_key, r]));
}

function periodRowsNewestFirst(rows) {
  return [...(rows || [])].sort((a, b) => Number(b.period_start_epoch || 0) - Number(a.period_start_epoch || 0));
}

function renderPeriods() {
  const cd = comparisonsBy('daily');
  const dailyRows = periodRowsNewestFirst(state.data.daily).map((r) => {
    const c = cd[r.period_key] || {};
    return [
      r.period_key,
      fmtTok(r.total_tokens),
      fmtInt(r.generations),
      fmtTok(r.input_tokens),
      fmtTok(r.output_tokens),
      fmtTok(r.cache_read_tokens),
      fmtTok(r.cache_creation_tokens),
      fmtShare(r.cache_read_share),
      fmtPct(c.prev_change_pct),
      fmtPct(c.week_ago_change_pct),
      fmtPct(c.year_ago_change_pct),
      r.is_partial ? '是' : '否',
    ];
  });
  table($('daily-table'), ['日期', 'total', 'gen', '输入', '输出', '缓存读', '缓存写', '缓存读率', '环比', '周同比', '年同比', '边界'], dailyRows);

  const cw = comparisonsBy('weekly');
  const weeklyRows = periodRowsNewestFirst(state.data.weekly).map((r) => {
    const c = cw[r.period_key] || {};
    return [r.period_key, fmtTok(r.total_tokens), fmtInt(r.generations), fmtInt(r.input_tokens), fmtInt(r.output_tokens), fmtInt(r.cache_read_tokens), fmtShare(r.cache_read_share), fmtPct(c.prev_change_pct), fmtPct(c.year_ago_change_pct), r.is_partial ? '是' : '否'];
  });
  table($('weekly-table'), ['周', 'total', 'gen', '输入', '输出', '缓存读', '缓存读率', '环比', '年同比', '边界'], weeklyRows);

  const cm = comparisonsBy('monthly');
  const monthlyRows = periodRowsNewestFirst(state.data.monthly).map((r) => {
    const c = cm[r.period_key] || {};
    return [r.period_key, fmtTok(r.total_tokens), fmtInt(r.generations), fmtInt(r.input_tokens), fmtInt(r.output_tokens), fmtInt(r.cache_read_tokens), fmtShare(r.cache_read_share), fmtPct(c.prev_change_pct), fmtPct(c.year_ago_change_pct), r.is_partial ? '是' : '否'];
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

function renderPeriodTables() {
  const makeRows = (rows) => rows.map((r) => [
    r.period_key, fmtTok(r.total_tokens), fmtInt(r.generations), fmtTok(r.input_tokens), fmtTok(r.output_tokens), fmtTok(r.cache_read_tokens), fmtShare(r.cache_read_share), r.is_partial ? '是' : '否'
  ]);
  table($('daily-table'), ['日期','total','gen','输入','输出','缓存读','缓存读率','边界'], makeRows(periodRowsNewestFirst(state.data.daily)));
  table($('weekly-table'), ['周','total','gen','输入','输出','缓存读','缓存读率','边界'], makeRows(periodRowsNewestFirst(state.data.weekly)));
  table($('monthly-table'), ['月','total','gen','输入','输出','缓存读','缓存读率','边界'], makeRows(periodRowsNewestFirst(state.data.monthly)));
}

function populatePeriodKeys() {
  const type = $('period-type').value;
  const rows = periodRowsNewestFirst(state.data[type]);
  const select = $('period-key');
  const old = select.value;
  select.innerHTML = rows.map((r) => `<option value="${esc(r.period_key)}">${esc(r.period_key)}</option>`).join('');
  select.value = rows.some((r) => r.period_key === old) ? old : (rows[0]?.period_key || '');
}

async function loadPeriodAnalysis() {
  const type = $('period-type').value, key = $('period-key').value;
  if (!key) return;
  const response = await fetch(`/api/period-analysis?type=${encodeURIComponent(type)}&key=${encodeURIComponent(key)}`, {cache:'no-store'});
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
  const cur = payload.current || {};
  $('period-current').innerHTML = [
    card('所选周期', key, cur.period_start_local ? `${cur.period_start_local} → ${cur.period_end_local}` : ''),
    card('total tokens', fmtTok(cur.total_tokens), `${fmtInt(cur.generations)} generations`),
    card('上下文输入', fmtTok(cur.context_input_tokens), `缓存读 ${fmtTok(cur.cache_read_tokens)} · 缓存率 ${fmtShare(cur.cache_read_share)}`),
    card('输出', fmtTok(cur.output_tokens), `缓存写(已报) ${fmtTok(cur.cache_creation_tokens)}`),
  ].join('');
  const rows = (payload.comparisons || []).map((c) => {
    const ref = c.row || {};
    return [c.label, c.key, c.available ? fmtTok(ref.total_tokens) : '无导入覆盖', fmtPct(c.change_pct), c.note || (c.available ? '' : '超出已导入时间范围，不能按0计算')];
  });
  table($('period-comparison-table'), ['比较口径','基期','基期 total','变化','备注'], rows);
  $('period-note').textContent = '说明：缺失参考周期表示超出本地已导入记录范围，不会错误地按 0 计算。周的一月前口径定义为“周起点前移一个自然月后所在 ISO 周”。';
}

function renderLimitWindows() {
  const mode = $('limit-window-mode').value;
  const rows = (state.data.rate_limit_windows || []).map((r) => mode === 'rolling'
    ? [shortTime(r.hit_local), fmtTok(r.rolling24_total_tokens), fmtTok(r.rolling24_context_input_tokens), fmtTok(r.rolling24_input_tokens), fmtTok(r.rolling24_output_tokens), fmtTok(r.rolling24_cache_read_tokens), fmtInt(r.rolling24_generations)]
    : [shortTime(r.hit_local), fmtTok(r.calendar_day_total_tokens), fmtTok(r.calendar_day_context_input_tokens), fmtTok(r.calendar_day_input_tokens), fmtTok(r.calendar_day_output_tokens), fmtTok(r.calendar_day_cache_read_tokens), fmtInt(r.calendar_day_generations)]);
  table($('limit-window-table'), ['命中时间','total','上下文输入','普通输入','输出','缓存读','gen'], rows, '无限额窗口数据');
  const ws = state.data.rate_limit_windows || [];
  const notes=[];
  if (ws.length >= 2) {
    const first=ws[0], last=ws[ws.length-1];
    if ((last.rolling24_total_tokens||0) < (first.rolling24_total_tokens||0)) {
      notes.push(`第二次命中时滚动24h total（${fmtTok(last.rolling24_total_tokens)}）低于第一次（${fmtTok(first.rolling24_total_tokens)}），因此“固定的原始 total-token 24h 滑动上限”与观测不一致；可能存在隐藏权重、请求数或更短窗口限制。`);
    }
  }
  if (ws.some((r) => r.reset_minute_of_hour !== 0)) notes.push('reset 时间未对齐自然日午夜，纯“自然日零点重置”假设缺乏支持；但自然日累计仍可作为对照口径查看。');
  notes.push('本地数据无法观察服务端配额算法，以上只是证据排除/对照，不是官方结论。');
  $('limit-inference').innerHTML = notes.map((x)=>`<p class="muted">${esc(x)}</p>`).join('');
}

function costSourceLabel(source) {
  return {
    'cli+docs': '账号实时+文档表',
    'cli-only': '账号实时（无官方缓存写价）',
    'docs-only': '文档表快照',
    'swe-promo-pinned': 'SWE 官方折扣价（固定）',
    'swe-flash-standard-pinned': 'Flash 官方标准价（固定）',
  }[source] || source || '—';
}

function costApproxLabel(value) {
  return {
    'fusion-lead-rate': 'fusion 按 lead 模型费率折算（高估方向近似）',
    'family-base-rate': '按模型家族基础费率近似',
  }[value] || null;
}

function localDateKey(offsetDays = 0) {
  const now = new Date();
  const local = new Date(now.getTime() + 8 * 3600 * 1000 + offsetDays * 86400 * 1000);
  return local.toISOString().slice(0, 10);
}

function costPartsCell(row) {
  if (row.priced === false) return '<span class="muted">—</span>';
  return `<span class="muted">入</span>${fmtUsd(row.input_cost_usd)} <span class="muted">读</span>${fmtUsd(row.cache_read_cost_usd)} <span class="muted">写</span>${fmtUsd(row.cache_write_cost_usd)} <span class="muted">出</span>${fmtUsd(row.output_cost_usd)}`;
}

function costClassBadge(cls) {
  return {
    free: '<span class="badge badge-free">Free</span>',
    usage: '<span class="badge badge-usage">Usage</span>',
    unpriced: '<span class="badge badge-unpriced">未定价</span>',
  }[cls] || '<span class="badge">—</span>';
}

function usdText(value) {
  return fmtUsd(value ?? 0).replace(/<[^>]+>/g, '');
}

function classSplitSub(classes) {
  const free = (classes || {}).free || {};
  const usage = (classes || {}).usage || {};
  return `Free ${usdText(free.total_cost_usd)} · Usage ${usdText(usage.total_cost_usd)}`;
}

function emptyClassSplit() {
  return { total_cost_usd: 0, generations: 0, total_tokens: 0 };
}

function sumClassSplit(rows, cls) {
  const acc = emptyClassSplit();
  for (const row of rows) {
    const bucket = ((row.classes || {})[cls]) || {};
    acc.total_cost_usd += bucket.total_cost_usd || 0;
    acc.generations += bucket.generations || 0;
    acc.total_tokens += bucket.total_tokens || 0;
  }
  return acc;
}

function renderCosts() {
  const costs = state.costs;
  if (!costs) return;
  const daily = costs.daily || [];
  const byModel = costs.by_model || [];
  const classTotals = costs.class_totals || {};
  const freeTotal = classTotals.free || emptyClassSplit();
  const usageTotal = classTotals.usage || emptyClassSplit();
  const unpricedTotal = classTotals.unpriced || emptyClassSplit();

  $('cost-class-hero').innerHTML = [
    `<div class="hero-panel hero-free"><div class="hero-label">Free 模型用量折算</div>` +
    `<div class="hero-value">${fmtUsd(freeTotal.total_cost_usd)}</div>` +
    `<div class="hero-sub">swe-2 / swe-2.1 等官方目录标记 Free 的变体 · 按折扣价/标准价折算</div>` +
    `<div class="hero-stats">${fmtInt(freeTotal.generations)} gen · ${fmtTok(freeTotal.total_tokens)} total tokens</div></div>`,
    `<div class="hero-panel hero-usage"><div class="hero-label">Usage 计费模型用量折算</div>` +
    `<div class="hero-value">${fmtUsd(usageTotal.total_cost_usd)}</div>` +
    `<div class="hero-sub">Claude / Gemini / GPT 等计费模型及 lightning 速度档 · 按官方标价折算</div>` +
    `<div class="hero-stats">${fmtInt(usageTotal.generations)} gen · ${fmtTok(usageTotal.total_tokens)} total tokens</div></div>`,
    `<div class="hero-panel hero-unpriced"><div class="hero-label">未定价（不计入折算）</div>` +
    `<div class="hero-value hero-value-small">${esc((costs.unpriced_models || []).join(', ') || '无')}</div>` +
    `<div class="hero-sub">无官方定价的内部模型，token 不参与折算</div>` +
    `<div class="hero-stats">${fmtInt(unpricedTotal.generations)} gen · ${fmtTok(unpricedTotal.total_tokens)} total tokens</div></div>`,
  ].join('');

  const todayKey = localDateKey(0);
  const yesterdayKey = localDateKey(-1);
  const weekStartKey = localDateKey(-6);
  const byDate = Object.fromEntries(daily.map((row) => [row.date, row]));
  const todayRow = byDate[todayKey] || {};
  const yesterdayRow = byDate[yesterdayKey] || {};
  const trailing7Rows = daily.filter((row) => row.date >= weekStartKey && row.date <= todayKey);
  const trailing7 = trailing7Rows.reduce((sum, row) => sum + (row.total_cost_usd || 0), 0);
  const trailing7Split = {
    free: sumClassSplit(trailing7Rows, 'free'),
    usage: sumClassSplit(trailing7Rows, 'usage'),
  };
  const unpriced = costs.unpriced_models || [];
  $('cost-kpis').innerHTML = [
    card('今日折算成本', usdText(todayRow.total_cost_usd), `${todayKey} · ${classSplitSub(todayRow.classes)}`),
    card('昨日折算成本', usdText(yesterdayRow.total_cost_usd), `${yesterdayKey} · ${classSplitSub(yesterdayRow.classes)}`),
    card('近 7 天折算成本', usdText(trailing7), `${weekStartKey} → ${todayKey} · ${classSplitSub(trailing7Split)}`),
    card('全部历史折算成本', usdText(costs.total_cost_usd), `${daily.length} 个有用量自然日 · ${classSplitSub(classTotals)}`),
    card('未定价模型', unpriced.length ? unpriced.join(', ') : '无', unpriced.length ? '其 token 不计入成本' : '全部模型均有官方定价', unpriced.length ? 'warn' : ''),
  ].join('');

  const dailyRows = daily.map((row) => {
    const classes = row.classes || {};
    return [
      row.date,
      fmtUsd((classes.free || {}).total_cost_usd || 0),
      fmtUsd((classes.usage || {}).total_cost_usd || 0),
      fmtUsd(row.total_cost_usd),
      costPartsCell(row),
      fmtInt(row.generations),
      fmtTok(row.total_tokens),
      row.has_unpriced ? '<span class="negative">含未定价</span>' : '否',
    ];
  });
  table($('cost-daily-table'), ['日期', 'Free 折算', 'Usage 折算', '合计折算', '成本构成（入/读/写/出）', 'gen', 'total tokens', '含未定价模型'], dailyRows, '无用量数据');

  const dayModelRows = [];
  for (const day of daily) {
    for (const modelRow of day.models || []) {
      dayModelRows.push([
        day.date,
        modelRow.model,
        costClassBadge(modelRow.cost_class),
        modelRow.priced ? fmtUsd(modelRow.total_cost_usd) : '<span class="muted">未定价</span>',
        costPartsCell(modelRow),
        fmtInt(modelRow.generations),
        fmtTok(modelRow.total_tokens),
      ]);
    }
  }
  table($('cost-daily-model-table'), ['日期', '模型', '类别', '折算成本', '成本构成（入/读/写/出）', 'gen', 'total tokens'], dayModelRows, '无用量数据');

  const modelRows = byModel.map((row) => {
    const card_ = row.rate_card || {};
    const approx = costApproxLabel(card_.approximation);
    return [
      row.model,
      costClassBadge(row.cost_class),
      row.priced ? fmtUsd(row.total_cost_usd) : '<span class="muted">未定价</span>',
      costPartsCell(row),
      fmtTok(row.input_tokens),
      fmtTok(row.cache_read_tokens),
      fmtTok(row.cache_creation_tokens),
      fmtTok(row.output_tokens),
      fmtInt(row.generations),
      approx || (row.cache_write_unpriced_tokens ? `<span class="muted">缓存写 ${fmtInt(row.cache_write_unpriced_tokens)} tok 无官方价未计</span>` : ''),
    ];
  });
  table($('cost-model-table'), ['模型', '类别', '折算成本', '成本构成（入/读/写/出）', '输入 tok', '缓存读 tok', '缓存写 tok', '输出 tok', 'gen', '备注'], modelRows, '无用量数据');

  const rateRows = byModel.filter((row) => row.rate_card).map((row) => {
    const card_ = row.rate_card;
    const approx = costApproxLabel(card_.approximation);
    return [
      row.model,
      costClassBadge(card_.cost_class),
      fmtRate(card_.input_per_million),
      fmtRate(card_.cache_read_per_million),
      fmtRate(card_.cache_write_per_million),
      fmtRate(card_.output_per_million),
      costSourceLabel(card_.source) + (card_.rate_uid !== card_.model_uid ? `（按 ${esc(card_.rate_uid)}）` : '') + (approx ? ` · ${esc(approx)}` : ''),
    ];
  });
  table($('cost-rate-table'), ['模型', '类别', '输入 $/1M', '缓存读 $/1M', '缓存写 $/1M', '输出 $/1M', '定价依据'], rateRows, '无定价数据');

  const catalogRows = (costs.catalog || []).map((row) => [
    row.model_uid,
    costClassBadge(row.cost_class) + `<span class="muted tier-label">${esc(row.cost_tier || '无 tier')}</span>`,
    fmtRate(row.input_per_million),
    fmtRate(row.cache_read_per_million),
    fmtRate(row.cache_write_per_million),
    fmtRate(row.output_per_million),
    costSourceLabel(row.source),
  ]);
  table($('cost-catalog-table'), ['模型', '类别 / tier', '输入 $/1M', '缓存读 $/1M', '缓存写 $/1M', '输出 $/1M', '定价来源'], catalogRows, '无定价目录');

  const meta = costs.pricing_meta || {};
  const snapshotKind = meta.runtime_override_active ? '运行时覆盖快照' : '内嵌基线快照';
  $('cost-pricing-meta').textContent = `快照生成 ${meta.generated_on || '—'} · ${snapshotKind} · 文档表 ${meta.docs_table_date || '—'} · 来源：devin models list（账号级）+ docs.devin.ai/desktop/models`;
  $('cost-rules').innerHTML = `<ul class="muted rules">${(meta.rules || []).map((rule) => `<li>${esc(rule)}</li>`).join('')}</ul>`;
}

function renderAll() {
  renderKpis();
  renderLimit();
  renderUsageQuota();
  renderRecovery();
  renderScopes();
  renderProjectBars();
  renderComposition();
  renderProjectTable();
  renderModelsSessions();
  renderDimensions();
  renderTrends();
  renderPeriodTables();
  renderLimitWindows();
  renderCosts();
  populatePeriodKeys();
  loadPeriodAnalysis().catch((error)=>{$('period-note').textContent=error.message});
}

async function loadCosts() {
  try {
    const response = await fetch('/api/costs', { cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    state.costs = await response.json();
  } catch (error) {
    state.costs = null;
    $('cost-kpis').innerHTML = `<div class="card warn"><div class="label">成本折算</div><div class="value">载入失败</div><div class="sub">${esc(error.message)}</div></div>`;
  }
}

async function load() {
  const status = $('status');
  status.className = 'status';
  status.textContent = '正在载入 dashboard…';
  try {
    const [response] = await Promise.all([
      fetch('/api/dashboard', { cache: 'no-store' }),
      loadCosts(),
    ]);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    state.data = await response.json();
    renderAll();
    renderMarkdown();
    const imported = state.data.latest_import?.imported_at_utc || state.data.generated_at_utc;
    status.className = 'status ok';
    status.textContent = `已载入。最近导入：${shortTime(imported)}`;
  } catch (error) {
    status.className = 'status error';
    status.textContent = `载入失败：${error.message}`;
  }
}


function waitMs(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function serverLooksStopped() {
  for (let attempt = 0; attempt < 16; attempt++) {
    try {
      await fetch('/api/server-info', { cache: 'no-store' });
    } catch (_) {
      return true;
    }
    await waitMs(250);
  }
  return false;
}

async function shutdownService() {
  const button = $('shutdown');
  const status = $('status');
  if (!window.confirm('确定关闭后台 WebUI 服务吗？关闭后此页面将无法刷新或同步。')) return;
  button.disabled = true;
  button.textContent = '正在关闭…';
  status.className = 'status';
  status.textContent = '正在关闭后台服务…';
  let requestError = null;
  try {
    const response = await fetch('/api/shutdown', {
      method: 'POST',
      headers: { [SHUTDOWN_HEADER]: SHUTDOWN_HEADER_VALUE },
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload.ok) throw new Error(payload.error || `HTTP ${response.status}`);
  } catch (error) {
    requestError = error;
  }

  if (await serverLooksStopped()) {
    state.serverStopped = true;
    status.className = 'status ok';
    status.textContent = '后台服务已关闭；当前页面只是浏览器中的静态副本，可以直接关闭标签页。';
    button.textContent = '服务已关闭';
    $('sync').disabled = true;
    $('verify-analysis').disabled = true;
    $('refresh').disabled = true;
    $('refresh-pricing').disabled = true;
    $('portable-generate').disabled = true;
    return;
  }

  status.className = 'status error';
  status.textContent = `关闭失败：${requestError ? requestError.message : '服务仍在运行'}`;
  button.disabled = false;
  button.textContent = '关闭服务';
}

async function verifyAnalysis() {
  const button = $('verify-analysis');
  const status = $('status');
  const resultBox = $('verify-result');
  button.disabled = true;
  button.textContent = '校对中…';
  resultBox.className = 'verify-result';
  resultBox.innerHTML = '正在同时运行原 Python 聚合与优化版 SQL 预聚合/单遍聚合，并逐项比较结果…';
  status.className = 'status';
  status.textContent = '正在校对分析结果…';
  try {
    const response = await fetch('/api/verify-analysis', {
      method: 'POST',
      headers: { [VERIFY_ANALYSIS_HEADER]: VERIFY_ANALYSIS_HEADER_VALUE },
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    const duration = payload.duration_ms || {};
    const detail = `共校对 ${fmtInt(payload.tables_checked)} 张表 / ${fmtInt(payload.rows_checked)} 行；原 Python 聚合 ${fmtInt(duration.python_reference)} ms，优化版 ${fmtInt(duration.optimized)} ms。`;
    if (payload.consistent) {
      resultBox.className = 'verify-result ok';
      resultBox.innerHTML = `<strong>一致通过</strong><div class="detail">${esc(detail)}</div>`;
      status.className = 'status ok';
      status.textContent = '校对完成：一致通过';
    } else {
      const items = (payload.mismatches || []).slice(0, 10).map((row) =>
        `<li><code>${esc(row.path)}</code>：Python=<code>${esc(row.python_value)}</code>，优化版=<code>${esc(row.optimized_value)}</code></li>`
      ).join('');
      resultBox.className = 'verify-result error';
      resultBox.innerHTML = `<strong>不一致异常</strong><div class="detail">${esc(detail)} 检出 ${fmtInt(payload.mismatch_count)} 处差异${(payload.mismatch_count || 0) > 10 ? '（仅显示前 10 处）' : ''}。</div><ul>${items}</ul>`;
      status.className = 'status error';
      status.textContent = `校对完成：不一致异常（${fmtInt(payload.mismatch_count)} 处差异）`;
    }
  } catch (error) {
    resultBox.className = 'verify-result error';
    resultBox.innerHTML = `<strong>校对执行失败</strong><div class="detail">${esc(error.message)}</div>`;
    status.className = 'status error';
    status.textContent = `校对失败：${error.message}`;
  } finally {
    if (!state.serverStopped) {
      button.disabled = false;
      button.textContent = '校对';
    }
  }
}

function pricingRateText(rates) {
  if (!Array.isArray(rates)) return '—';
  const labels = ['输入', '缓存读', '缓存写', '输出'];
  return rates.map((value, index) => {
    const text = value === null || value === undefined
      ? '未公布'
      : `$${Number(value).toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 4 })}`;
    return `${labels[index]} ${text}`;
  }).join(' / ');
}

function renderPricingRefreshResult(payload) {
  const box = $('pricing-refresh-result');
  const audit = payload.audit || {};
  const truncated = audit.truncated ? '（变化较多，仅显示部分明细）' : '';
  const storageText = payload.module_written
    ? '已更新源码 pricing_data.py，并写入本地运行时覆盖快照。'
    : payload.module_output_path
      ? '源码 pricing_data.py 未能更新（见警告）；本次定价已写入本地运行时覆盖快照。'
      : '当前运行环境没有可写源码快照；本次定价已写入本地运行时覆盖快照。';
  const warnings = (payload.warnings || []).map((item) => `<li>${esc(item)}</li>`).join('');
  const addedItems = (audit.added_models || []).map((row) =>
    `<li><code>${esc(row.model_uid)}</code>：${esc(pricingRateText(row.rates))} · ${esc(costSourceLabel(row.source))} · tier ${esc(row.cost_tier || '无')}</li>`
  ).join('');
  const rateChangeItems = (audit.rate_changes || []).map((row) =>
    `<li><code>${esc(row.model_uid)}</code>：${esc(pricingRateText(row.before))} → ${esc(pricingRateText(row.after))}</li>`
  ).join('');
  const tierChangeItems = (audit.tier_changes || []).map((row) =>
    `<li><code>${esc(row.model_uid)}</code>：tier ${esc(row.before || '无')} → ${esc(row.after || '无')}</li>`
  ).join('');
  const sourceChangeItems = (audit.source_changes || []).map((row) =>
    `<li><code>${esc(row.model_uid)}</code>：${esc(row.before || '—')} → ${esc(row.after || '—')}</li>`
  ).join('');
  const removedItems = (audit.removed_models || []).map((uid) => `<li><code>${esc(uid)}</code></li>`).join('');

  box.className = 'pricing-refresh-result ok';
  box.innerHTML = `<strong>定价更新完成。</strong><div class="detail">${esc(storageText)} 快照日期 ${esc(payload.generated_on || '—')}，共 ${fmtInt(payload.model_count)} 个模型；CLI 定价 ${fmtInt(payload.cli_rate_count)} 行，文档表 ${fmtInt(payload.docs_rate_count)} 行。</div>` +
    `<div class="detail">老模型核对：比较 ${fmtInt(audit.old_model_count)} 个已在快照中的模型；${fmtInt(audit.unchanged_old_rate_count)} 个费率不变，${fmtInt(audit.rate_change_count)} 个费率已按最新官方来源修正，${fmtInt(audit.tier_change_count)} 个 cost tier 变化，${fmtInt(audit.removed_count)} 个移除。${esc(truncated)}</div>` +
    (warnings.length ? `<ul class="negative">${warnings}</ul>` : '') +
    ((audit.added_count || 0) ? `<details open><summary>新增 ${fmtInt(audit.added_count)} 个模型</summary><ul>${addedItems}</ul></details>` : '<p class="muted">没有新增模型。</p>') +
    ((audit.rate_change_count || 0) ? `<details open><summary>老模型费率修正 ${fmtInt(audit.rate_change_count)} 个</summary><ul>${rateChangeItems}</ul></details>` : '<p class="muted">老模型费率核对通过：没有发现需要修正的数值变化。</p>') +
    ((audit.tier_change_count || 0) ? `<details open><summary>cost tier 变化 ${fmtInt(audit.tier_change_count)} 个</summary><ul>${tierChangeItems}</ul></details>` : '') +
    ((audit.removed_count || 0) ? `<details open><summary>移除 ${fmtInt(audit.removed_count)} 个模型</summary><ul>${removedItems}</ul></details>` : '') +
    ((audit.source_change_count || 0) ? `<details><summary>定价来源标记变化 ${fmtInt(audit.source_change_count)} 个</summary><ul>${sourceChangeItems}</ul></details>` : '');
}

function renderPricingRefreshError(message) {
  const box = $('pricing-refresh-result');
  box.className = 'pricing-refresh-result error';
  box.innerHTML = `<strong>定价更新失败</strong><div class="detail">${esc(message)}</div>`;
}

async function refreshPricing() {
  const button = $('refresh-pricing');
  const status = $('status');
  const box = $('pricing-refresh-result');
  button.disabled = true;
  button.textContent = '正在更新定价…';
  box.className = 'pricing-refresh-result';
  box.innerHTML = '正在运行 devin models list 并抓取 docs.devin.ai 定价表；随后会核对老模型费率并热加载新快照…';
  status.className = 'status';
  status.textContent = '正在更新模型定价…';
  try {
    const response = await fetch('/api/refresh-pricing', {
      method: 'POST',
      headers: { [PRICING_REFRESH_HEADER]: PRICING_REFRESH_HEADER_VALUE },
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    renderPricingRefreshResult(payload);
    await loadCosts();
    renderCosts();
    const audit = payload.audit || {};
    status.className = 'status ok';
    status.textContent = `定价更新完成：新增 ${fmtInt(audit.added_count)} 个模型，老模型费率修正 ${fmtInt(audit.rate_change_count)} 个`;
  } catch (error) {
    renderPricingRefreshError(error.message);
    status.className = 'status error';
    status.textContent = `定价更新失败：${error.message}`;
  } finally {
    if (!state.serverStopped) {
      button.disabled = false;
      button.textContent = '更新模型定价';
    }
  }
}

async function syncData() {
  const button = $('sync');
  const status = $('status');
  button.disabled = true;
  button.textContent = '同步中…';
  status.className = 'status';
  status.textContent = '正在增量同步到上一完整分钟…';
  try {
    const response = await fetch('/api/sync', {method:'POST'});
    const payload = await response.json();
    if (!response.ok || !payload.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    status.className = 'status ok';
    const analysisText = payload.analysis_rebuilt ? '分析已重建' : '分析已是最新';
    status.textContent = `同步完成：新增 ${fmtInt(payload.inserted_usage_rows)} 条 generation，截止 ${shortTime(payload.cutoff_inclusive_local || payload.cutoff_local)}；${analysisText}`;
    await load();
  } catch (error) {
    status.className = 'status error';
    status.textContent = `同步失败：${error.message}`;
  } finally {
    if (!state.serverStopped) {
      button.disabled = false;
      button.textContent = '同步数据';
    }
  }
}

function portableCredentialStatusText(value) {
  return {
    created: '已生成新的加密凭据迁移包',
    preserved_existing: '保留了输出目录中已有的加密凭据迁移包',
    not_included: '未包含加密凭据迁移包',
  }[value] || value || '—';
}

function updatePortablePassphraseState() {
  const enabled = $('portable-include-credentials').checked;
  $('portable-passphrase').disabled = !enabled;
  $('portable-passphrase-confirm').disabled = !enabled;
}

function portableResultError(message) {
  const result = $('portable-result');
  result.className = 'portable-result error';
  result.textContent = `生成失败：${message}`;
}

async function generatePortableBundle(event) {
  event.preventDefault();
  const outputDir = $('portable-output').value.trim();
  const includeCredentials = $('portable-include-credentials').checked;
  const passphrase = $('portable-passphrase').value;
  const confirmation = $('portable-passphrase-confirm').value;
  const overwrite = $('portable-overwrite').checked;
  const button = $('portable-generate');
  const result = $('portable-result');

  if (!outputDir) {
    portableResultError('输出文件夹地址不能为空');
    return;
  }
  if (includeCredentials && passphrase.length < 12) {
    portableResultError('迁移口令至少需要 12 个字符');
    return;
  }
  if (includeCredentials && passphrase !== confirmation) {
    portableResultError('两次输入的迁移口令不一致');
    return;
  }

  button.disabled = true;
  button.textContent = '正在生成…';
  result.className = 'portable-result muted';
  result.textContent = '正在生成便携迁移包；首次复制二进制和导出加密凭据可能需要几秒…';
  try {
    const response = await fetch('/api/portable-bundle', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        [PORTABLE_BUNDLE_HEADER]: PORTABLE_BUNDLE_HEADER_VALUE,
      },
      body: JSON.stringify({
        output_dir: outputDir,
        include_credentials: includeCredentials,
        credential_passphrase: includeCredentials ? passphrase : '',
        overwrite,
      }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    const files = payload.files || [];
    const warnings = payload.warnings || [];
    result.className = 'portable-result ok';
    result.innerHTML = `<strong>生成完成。</strong><br>输出目录：${esc(payload.output_dir)}<br>凭据迁移包：${esc(portableCredentialStatusText(payload.credential_transfer))}` +
      (warnings.length ? `<ul>${warnings.map((item) => `<li>${esc(item)}</li>`).join('')}</ul>` : '') +
      `<details><summary>查看 ${files.length} 个生成文件</summary><ul>${files.map((name) => `<li>${esc(name)}</li>`).join('')}</ul></details>`;
  } catch (error) {
    portableResultError(error.message);
  } finally {
    $('portable-passphrase').value = '';
    $('portable-passphrase-confirm').value = '';
    if (!state.serverStopped) {
      button.disabled = false;
      button.textContent = '生成便携迁移包';
    } else {
      button.textContent = '服务已关闭';
    }
  }
}

$('refresh').addEventListener('click', load);
$('sync').addEventListener('click', syncData);
$('verify-analysis').addEventListener('click', verifyAnalysis);
$('refresh-pricing').addEventListener('click', refreshPricing);
$('shutdown').addEventListener('click', shutdownService);
$('time-mode').addEventListener('click', () => {
  state.timeMode = state.timeMode === 'local' ? 'utc' : 'local';
  $('time-mode').textContent = state.timeMode === 'local' ? 'UTC' : 'UTC+8';
  if (state.data) renderAll();
});
$('token-mode').addEventListener('click', () => {
  state.tokenMode = state.tokenMode === 'precise' ? 'compact' : 'precise';
  $('token-mode').textContent = state.tokenMode === 'precise' ? '示意' : '精确';
  if (state.data) renderAll();
});
document.querySelectorAll('.tab').forEach((button) => button.addEventListener('click', () => {
  document.querySelectorAll('.tab').forEach((x)=>x.classList.toggle('active',x===button));
  document.querySelectorAll('.page').forEach((page)=>page.classList.toggle('hidden',page.id!==`page-${button.dataset.page}`));
}));
$('portable-bundle-form').addEventListener('submit', generatePortableBundle);
$('portable-include-credentials').addEventListener('change', updatePortablePassphraseState);
updatePortablePassphraseState();
$('period-type').addEventListener('change',()=>{populatePeriodKeys();loadPeriodAnalysis()});
$('period-key').addEventListener('change',()=>loadPeriodAnalysis());
$('dimension-scope').addEventListener('change',renderDimensions);
$('limit-window-mode').addEventListener('change',renderLimitWindows);
load();
