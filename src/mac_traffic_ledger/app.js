'use strict';

const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));

let view = 'overview';
let filters = {};
let focusRange = null;
let dailyService = false;
const pairPageSize = 10;
let pairFilter = null;
let verifyPairs = false;
let paginationRange = null;
let page = 0;
let generation = 0;
let request = null;
let refreshTimer = null;
let debounce = null;
const recentResults = new Map();

let theme = 'system';
try { theme = localStorage.getItem('ledger-theme') || 'system'; } catch (_) {}
const systemTheme = matchMedia('(prefers-color-scheme: dark)');
function applyTheme() {
  document.documentElement.dataset.theme = theme === 'system' ? (systemTheme.matches ? 'dark' : 'light') : theme;
  $('theme').textContent = '主题：' + ({system:'系统', light:'浅色', dark:'深色'}[theme] || '系统');
}
applyTheme();
systemTheme.addEventListener('change', applyTheme);
$('theme').onclick = () => {
  theme = {system:'light', light:'dark', dark:'system'}[theme] || 'system';
  try { localStorage.setItem('ledger-theme', theme); } catch (_) {}
  applyTheme();
};

function bytes(n) {
  const mb = (Number(n) || 0) / 1000000;
  return (mb > 0 && mb < 0.01 ? '＜0.01' : mb.toFixed(2)) + ' MB';
}

function signedBytes(n) {
  return (n > 0 ? '+' : n < 0 ? '−' : '') + bytes(Math.abs(n));
}

function date(n) {
  return new Date(n * 1000).toLocaleString('zh-CN', {hour12:false});
}

function day(n) {
  return new Date(n * 1000).toLocaleDateString('zh-CN');
}

function shortDate(n, seconds = false) {
  return new Date(n * 1000).toLocaleString('zh-CN', {
    month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit',
    second:seconds ? '2-digit' : undefined, hour12:false
  });
}

function minuteSpan(start, end, format = shortDate) {
  return format(start) + (Math.floor(start / 60) === Math.floor(end / 60)
    ? ' 这一分钟' : ' 至 ' + format(end));
}

function selectedRange() {
  // Drill-down intervals are half-open. The API includes the final minute.
  if (focusRange) return [focusRange.start, focusRange.end - 1];
  const range = $('range').value;
  let end = new Date();
  let start = new Date(end);
  if (range === 'custom') {
    start = new Date($('from').value + 'T00:00:00');
    end = new Date($('to').value + 'T23:59:59');
  } else if (range === 'hour') {
    start = new Date((Math.floor(+end / 60000) - 59) * 60000);
  } else if (range === 'yesterday' || range === '7d-full') {
    start.setHours(0, 0, 0, 0);
    end = new Date(+start - 1);
    start.setDate(start.getDate() - (range === 'yesterday' ? 1 : 7));
  } else {
    // Count local calendar dates, including today, even across a DST boundary.
    if (range === 'month') start.setDate(1);
    if (range === '7' || range === '30') start.setDate(start.getDate() - Number(range) + 1);
    start.setHours(0, 0, 0, 0);
  }
  if (!Number.isFinite(+start) || !Number.isFinite(+end) || start > end) {
    throw Error('请选择有效的起止日期。');
  }
  return [+start / 1000, +end / 1000];
}

function searchable() {
  return view === 'overview' || view === 'connections' || (view === 'daily' && !dailyService);
}

function params(reuseRanking = false) {
  if (view === 'budget') return new URLSearchParams({view});
  const [start, end] = paginationRange || selectedRange();
  if (view === 'connections' || view === 'audit') paginationRange = [start, end];
  const route = view === 'audit' ? 'PROXY' : $('route').value;
  const query = new URLSearchParams({start, end, route, view});
  if (view === 'audit') {
    query.set('paths', '0');
    query.set('verify', verifyPairs ? '1' : '0');
    query.set('page', page);
    query.set('limit', pairPageSize);
    if (pairFilter) query.set(pairFilter.key, pairFilter.value);
  }
  if (view === 'daily' && dailyService) query.set('by', 'service');
  if (searchable()) query.set('search', $('search').value);
  if (filters.process?.length === 1) query.set('process_name', filters.process[0]);
  else if (filters.process) query.set('process', JSON.stringify(filters.process));
  if (filters.host) query.set('host', filters.host);
  if (filters.service) query.set('service', filters.service);
  if (view === 'connections') {
    query.set('page', page);
    if (reuseRanking) query.set('reuse_ranking', '1');
  }
  return query;
}

function displayPeriod(query) {
  const start = Number(query.get('start'));
  const end = Number(query.get('end'));
  if (view === 'daily' || view === 'compare') {
    $('period').textContent = day(start) + ' 至 ' + day(end)
      + (view === 'daily' ? ' · 按自然日汇总' : ' · 与此前相同天数的自然日对比');
    return;
  }
  const stamp = n => new Date(n * 1000).toLocaleString('zh-CN', {
    year:'numeric', month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', hour12:false
  });
  const label = focusRange ? focusRange.label + ' ' : '';
  const retained = start < Date.now() / 1000 - 30 * 86400;
  $('period').textContent = label + minuteSpan(start, end, stamp)
    + (view === 'audit' ? ' · 代理账单与内部转发' : '')
    + (retained ? ' · 仅含最近 30 天的明细，较早的汇总请查看每日账单' : '');
}

function table(headers, rows, empty = '这个范围暂无记录。试试其他日期或筛选条件。') {
  if (!rows.length) return '<p class="empty">' + esc(empty) + '</p>';
  return '<table><thead><tr>' + headers.map(x => '<th>' + esc(x) + '</th>').join('')
    + '</tr></thead><tbody>' + rows.join('') + '</tbody></table>';
}

function cells(values) {
  return '<tr>' + values.map(v => '<td>' + v + '</td>').join('') + '</tr>';
}

function trafficCells(row, withTotal = true) {
  return '<td class="num">' + bytes(row.up) + '</td><td class="num">' + bytes(row.down) + '</td>'
    + (withTotal ? '<td class="num total-cell">' + bytes(row.up + row.down) + '</td>' : '');
}

function showError(message) {
  $('error').textContent = message;
  $('error').classList.remove('hidden');
}

function updateState(d) {
  const s = d.status;
  const live = s.state === 'recording' && Date.now() / 1000 - s.last_success < 15;
  $('status').textContent = live ? '采集中' : '采集暂不可用';
  $('status').className = 'status' + (live ? '' : ' warning');
  $('saved').textContent = s.last_committed ? '最近保存 ' + shortDate(s.last_committed) + ' · 每秒采样'
    : '每秒采样 · 最多 10 秒保存一次';
  if (d.meta) $('scope').textContent = '自 ' + date(Number(d.meta.created)) + ' 开始 · 明细 30 天 / 每日汇总长期保留';
  if (s.error) showError('采集器：' + s.error);
}

function setView(next, relay = '') {
  view = next;
  const wholeDays = view === 'analysis' || view === 'daily' || view === 'compare';
  const budget = view === 'budget';
  const processBill = view === 'daily' && !dailyService;
  if (wholeDays || budget || view === 'audit') filters = {};
  if (wholeDays || budget) focusRange = null;
  if (wholeDays && $('range').value === 'hour') $('range').value = 'today';
  $('range').querySelector('[value="hour"]').disabled = wholeDays;
  document.querySelectorAll('[data-view]').forEach(b =>
    b.setAttribute('aria-current', b.dataset.view === view ? 'page' : 'false'));
  document.querySelectorAll('[data-section]').forEach(panel =>
    panel.classList.toggle('hidden', panel.dataset.section !== view));
  $('toolbar').classList.toggle('hidden', budget);
  $('period').classList.toggle('hidden', budget);
  $('route').classList.toggle('hidden', view === 'audit');
  $('search').classList.toggle('hidden', !searchable());
  $('search').placeholder = view === 'daily' ? '搜索进程名称或路径…' : '搜索进程、域名或 IP…';
  $('export').classList.toggle('hidden', view !== 'connections' && !processBill);
  $('export').textContent = view === 'daily' ? '导出筛选账单 CSV' : '导出本页 CSV';
  resetFilters();
  if (relay) loadPaths(relay);
}

function updateSelection() {
  const custom = $('range').value === 'custom' && !focusRange;
  $('range').classList.toggle('hidden', !!focusRange);
  $('from').classList.toggle('hidden', !custom);
  $('to').classList.toggle('hidden', !custom);
  const labels = [];
  if (filters.process) labels.push('进程 / ' + filters.process[0]);
  if (filters.host) labels.push('目标 / ' + filters.host);
  if (filters.service) labels.push('服务 / ' + filters.service);
  if (focusRange && !labels.length) labels.push('已限定' + focusRange.label);
  $('filter').classList.toggle('hidden', !labels.length);
  $('selectedName').textContent = labels.join('　·　');
  $('clear').textContent = focusRange?.label === '事件时段' ? '清除事件筛选' : '清除筛选';
}

function drillDown(next, {start, end}, label, selected) {
  filters = selected;
  focusRange = {start, end, label};
  $('search').value = '';
  setView(next);
}

function processName(row) {
  const role = {relay:'中转', internal:'内部转发'}[row.role];
  return esc(row.process) + (role ? '<span class="role"> · ' + role + '</span>' : '');
}

function renderTargets(data) {
  const services = $('byService').getAttribute('aria-pressed') === 'true';
  const rows = services ? data.services : data.hosts;
  $('targetHint').textContent = services ? '按目标域名归类 · 点击服务筛选' : '域名与出口节点 · 前 100 项';
  const headers = services ? ['服务', '上传', '下载', '合计'] : ['访问目标 / 出口', '上传', '下载'];
  $('hosts').innerHTML = table(headers, rows.map((r,i) => {
    const name = services ? r.service : r.host;
    const node = services ? '' : '<span class="path" title="' + esc(r.node) + '">'
      + esc(r.route) + ' · ' + esc(r.node) + '</span>';
    const label = name ? '<button class="target-link" data-target="' + i + '">' + esc(name) + '</button>' : '未记录';
    return '<tr><td class="domain">' + label + node + '</td>' + trafficCells(r, services) + '</tr>';
  }));
  $('hosts').querySelectorAll('[data-target]').forEach(b => b.onclick = () => {
    const r = rows[Number(b.dataset.target)];
    filters = {process:filters.process, host:r.host, service:r.service};
    resetFilters();
  });
}

function renderCoverage(id, coverage) {
  const {recorded_minutes, expected_minutes, missing_minutes, longest_gap_minutes} = coverage;
  $(id).textContent = !expected_minutes ? '所选时段暂无采样记录。'
    : '采集覆盖 ' + recorded_minutes + ' / ' + expected_minutes + ' 分钟'
    + (missing_minutes ? ' · 缺少 ' + missing_minutes + ' 分钟，最长连续缺失 ' + longest_gap_minutes + ' 分钟' : '');
  $(id).classList.toggle('incomplete', coverage.partial);
}

function renderOverview(d) {
  const s = d.summary;
  $('total').textContent = bytes(s.up + s.down);
  $('up').textContent = bytes(s.up);
  $('down').textContent = bytes(s.down);
  renderCoverage('overviewCoverage', d.coverage);
  $('processCount').textContent = d.processes.length + ' 个进程';
  const withProxy = ['ALL', 'PROXY'].includes($('route').value);
  $('processes').innerHTML = table(['进程', '上传', '下载', '合计'], d.processes.map((r,i) =>
    '<tr><td><button class="process-link" data-process="' + i + '" aria-label="查看 ' + esc(r.process) + ' 的流量">'
    + '<span class="process-name">' + processName(r) + '</span>'
    + '<span class="path" title="' + esc(r.path) + '">' + esc(r.path || '路径未识别') + '</span>'
    + '</button>' + (r.role === 'relay' && withProxy
      ? '<button class="target-link relay-link" data-relay="' + i + '" aria-label="查看 '
        + esc(r.process) + ' 的代理中转路径">查看中转路径</button>' : '')
    + '</td>' + trafficCells(r) + '</tr>'
  ));
  $('processes').querySelectorAll('[data-process]').forEach(b => b.onclick = () => {
    const r = d.processes[Number(b.dataset.process)];
    filters.process = [r.process, r.path];
    resetFilters();
  });
  $('processes').querySelectorAll('[data-relay]').forEach(b => b.onclick = () => {
    setView('audit', d.processes[Number(b.dataset.relay)].process);
  });
  for (const button of [$('byHost'), $('byService')]) {
    button.onclick = () => {
      $('byHost').setAttribute('aria-pressed', String(button === $('byHost')));
      $('byService').setAttribute('aria-pressed', String(button === $('byService')));
      renderTargets(d);
    };
  }
  renderTargets(d);
  renderTrend(d);
  const total = s.up + s.down;
  const quality = total ? ((1 - s.unknown / total) * 100).toFixed(2) + '% 已识别' : '尚无流量';
  $('quality').textContent = quality + ' · 未知 ' + bytes(s.unknown);
  $('attribution').textContent = '当前筛选含中转进程 ' + bytes(s.relay) + '、内部转发 ' + bytes(s.internal)
    + '。本时段全部路由中，已标记的内部转发共 ' + bytes(d.internal_total) + '。';
  $('health').textContent = '全部路由计数增量 ' + bytes(d.health.core) + '，逐次未归属差额估计 '
    + bytes(d.health.missed) + '，超过 5 秒的采样间隔 ' + d.health.gaps + ' 次。';
}

const chart = $('chart'), trendTooltip = $('trendTooltip');
let trendBins = [], activeBin = -1;
function showTrendBin(index) {
  const bin = trendBins[index];
  chart.children[activeBin]?.classList.remove('is-active');
  activeBin = bin ? index : -1;
  if (!bin) {
    trendTooltip.hidden = true;
    return;
  }
  const bar = chart.children[index];
  bar.classList.add('is-active');
  const end = shortDate(bin.end, bin.end % 60 !== 0);
  $('trendInterval').textContent = shortDate(bin.start)+' 至 '+end;
  $('trendTotal').textContent = '合计 '+bytes(bin.up + bin.down);
  $('trendBreakdown').textContent = '上传 '+bytes(bin.up)+' · 下载 '+bytes(bin.down);
  trendTooltip.hidden = false;
  const panel = $('trendPanel').getBoundingClientRect(), rect = bar.getBoundingClientRect();
  const width = trendTooltip.offsetWidth;
  const left = rect.left - panel.left + (rect.width - width) / 2;
  trendTooltip.style.left = Math.max(0, Math.min(left, panel.width - width))+'px';
  trendTooltip.style.top = (rect.top - panel.top - 6)+'px';
}
chart.addEventListener('pointerover', e=>{
  const index = Number(e.target.dataset.bin);
  if (Number.isInteger(index) && index !== activeBin) showTrendBin(index);
});
chart.addEventListener('pointerleave', ()=>showTrendBin(-1));
chart.addEventListener('blur', ()=>showTrendBin(-1));
chart.addEventListener('keydown', e=>{
  if (e.key === 'Escape') showTrendBin(-1);
  else if (trendBins.length && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
    e.preventDefault();
    const index = activeBin < 0 ? trendBins.length-1 : activeBin + (e.key === 'ArrowLeft' ? -1 : 1);
    showTrendBin(Math.max(0, Math.min(index, trendBins.length-1)));
  }
});

function renderTrend(d) {
  // Keep chronological spacing even when no connections transferred data in a bucket.
  const points = new Map(d.trend.map(r=>[r.bucket,r]));
  const first = d.trend_origin ?? Math.floor(d.range[0] / d.trend_step) * d.trend_step;
  const now = Math.floor(Date.now() / 1000);
  const last = Math.min(d.range[1], now);
  const previousBin = trendBins[activeBin];
  const bins=[];
  for(let bucket=first;bucket<d.range[1]&&bucket<=now&&bins.length<122;bucket+=d.trend_step) {
    const point = points.get(bucket) || {up:0,down:0};
    bins.push({start:Math.max(bucket,d.range[0]),end:Math.min(last,bucket+d.trend_step),up:point.up,down:point.down});
  }
  // Each bucket occupies 6px plus a 2px gap; leave unused space on the left.
  $('trendPlot').style.setProperty('--trend-width', Math.max(6,bins.length*8-2)+'px');
  $('chartStart').classList.toggle('hidden',bins.length<24);
  const peak=Math.max(1,...bins.map(r=>r.up+r.down));
  trendBins = bins;
  chart.innerHTML=bins.map((r,i)=>'<span data-bin="'+i+'" style="--bar-height:'+(r.up+r.down ? Math.max(2,(r.up+r.down)/peak*100):1)+'%;--bar-opacity:'+(r.up+r.down?'.8':'.12')+'"></span>').join('');
  if (previousBin) showTrendBin(bins.findIndex(r=>r.start===previousBin.start));
  $('trendUnit').textContent='每 '+Math.round(d.trend_step/60)+' 分钟合计 · 悬停查看';
  $('chartStart').textContent=shortDate(d.range[0]);$('chartEnd').textContent=shortDate(last);
}

function renderConnections(d) {
  $('connectionCount').textContent = d.count + ' 条记录';
  $('connections').innerHTML = table(['进程 / PID', '目标', '路由 / 节点', '上传', '下载', '连接详情'],
    d.connections.map(r => {
      const facts = [
        ['完整路径', r.path || '未识别'], ['识别方式', r.attribution], ['入站类型', r.inbound || '未记录'],
        ['服务', r.service || '未归类'], ['协议', r.network], ['源地址', r.source + ':' + r.sport],
        ['目标 IP', r.ip], ['规则', r.rule], ['代理链', r.chain], ['连接开始', r.started],
        ['首次观察', date(r.first_seen)], ['最后观察', date(r.last_seen)],
        ['状态', r.active ? '最后快照中活跃' : '已结束或暂未观察到'], ['连接 ID', r.id]
      ];
      return cells([
        processName(r) + '<span class="path">PID ' + esc(r.pid || '未记录') + '</span>',
        '<span class="domain">' + esc(r.host || r.ip || '未记录') + (r.dport ? ':' + esc(r.dport) : '') + '</span>',
        esc(r.route) + '<span class="path" title="' + esc(r.node) + '">' + esc(r.node) + '</span>',
        bytes(r.up), bytes(r.down),
        '<details class="connection-details"><summary>详情</summary><dl>'
        + facts.map(([k,v]) => '<dt>' + esc(k) + '</dt><dd>' + esc(v) + '</dd>').join('')
        + '</dl></details>'
      ]);
    }));
  $('pageLabel').textContent = '第 ' + (d.page + 1) + ' / ' + Math.max(1, Math.ceil(d.count / d.page_size))
    + ' 页 · 每页 ' + d.page_size + ' 条' + (d.ranked_at ? ' · 排序于 ' + shortDate(d.ranked_at) : '');
  $('prev').disabled = page === 0;
  $('next').disabled = (page + 1) * d.page_size >= d.count;
}

function renderDaily(d) {
  const rows = dailyService ? d.services : d.rows;
  $('dailyTotal').textContent = bytes(rows.reduce((sum,r) => sum + r.up + r.down, 0));
  $('dailyCoverage').classList.toggle('hidden', !dailyService);
  if (dailyService) {
    $('dailyCoverage').textContent = serviceCoverage(d);
    $('daily').innerHTML = table(['服务', '上传', '下载', '合计'], rows.map(r =>
      '<tr><td>' + esc(r.service) + '</td>' + trafficCells(r) + '</tr>'
    ));
    return;
  }
  $('daily').innerHTML = table(['日期', '进程 / 路径', '路由', '上传', '下载', '合计'], d.rows.map(r => cells([
    esc(r.day), esc(r.process) + '<span class="path" title="' + esc(r.path) + '">' + esc(r.path) + '</span>',
    esc(r.route), bytes(r.up), bytes(r.down), bytes(r.up + r.down)
  ])));
}

function renderResult(data) {
  const render = {overview:renderOverview, connections:renderConnections, daily:renderDaily,
    analysis:renderAnalysis, budget:renderBudget, compare:renderCompare, audit:renderAudit};
  render[view](data);
}

function recentKey(query) {
  const range = $('range').value;
  return JSON.stringify([
    view, page, query.get('route'), query.get('search'), filters, focusRange, range,
    range === 'custom' ? [$('from').value, $('to').value] : new Date().toDateString()
  ]);
}

async function readData(query, signal) {
  const response = await fetch('/api/data?' + query, {signal});
  if (!response.ok) throw Error('读取失败（' + response.status + '），请稍后重试。');
  return response.json();
}

async function refresh(showLoading = true, reuseRanking = false) {
  clearTimeout(refreshTimer);
  const ticket = ++generation;
  if (request) request.abort();
  request = new AbortController();
  const loading = $('loading');
  loading.classList.toggle('hidden', !showLoading);
  if (showLoading) loading.textContent = '正在读取所选时段，完成后更新下方数据…';
  let delay = 10000;
  try {
    const query = params(reuseRanking);
    if (view !== 'budget') displayPeriod(query);
    const longRange = Number(query.get('end')) - Number(query.get('start')) > 86400;
    if (longRange) delay = 60000;
    const key = longRange && (view === 'overview' || view === 'connections') ? recentKey(query) : null;
    const cached = key && recentResults.get(key);
    if (showLoading && cached && Date.now() - cached.at < 300000) {
      renderResult(cached.data);
      loading.textContent = '正在更新 · 当前显示 ' + shortDate(cached.at / 1000) + ' 读取的数据';
    }
    const data = await readData(query, request.signal);
    if (ticket !== generation) return;
    $('error').classList.add('hidden');
    updateState(data);
    renderResult(data);
    if (view === 'budget') {
      // Show the inexpensive daily totals first. The second snapshot includes
      // both the plan and its reference values, calculated together.
      loading.classList.add('hidden');
      query.set('review', '1');
      const reviewed = await readData(query, request.signal);
      if (ticket !== generation) return;
      renderBudget(reviewed);
    }
    if (key) {
      recentResults.delete(key);
      recentResults.set(key, {data, at:data.ranked_at ? data.ranked_at * 1000 : Date.now()});
      if (recentResults.size > 8) recentResults.delete(recentResults.keys().next().value);
    }
  } catch (e) {
    if (e.name !== 'AbortError' && ticket === generation) {
      $('cycleReview').classList.add('hidden');
      showError(e.message);
    }
  } finally {
    if (ticket === generation) {
      request = null;
      loading.classList.add('hidden');
      if (!document.hidden && view === 'overview') {
        refreshTimer = setTimeout(() => refresh(false), delay);
      }
    }
  }
}

function resetFilters() {
  clearTimeout(debounce);
  page = 0;
  pairFilter = null;
  verifyPairs = false;
  paginationRange = null;
  resetPaths();
  updateSelection();
  refresh();
}

for (const id of ['range', 'route', 'from', 'to']) $(id).onchange = resetFilters;
$('search').oninput = () => {
  clearTimeout(debounce);
  debounce = setTimeout(resetFilters, 250);
};
$('clear').onclick = () => {
  filters = {};
  focusRange = null;
  resetFilters();
};
$('refresh').onclick = resetFilters;
$('verifyPairs').onclick = () => {
  verifyPairs = true;
  refresh();
};
$('loadPaths').onclick = $('allRelays').onclick = () => loadPaths();
for (const id of ['dailyProcess', 'dailyService']) {
  $(id).onclick = () => {
    dailyService = id === 'dailyService';
    $('dailyProcess').setAttribute('aria-pressed', String(!dailyService));
    $('dailyService').setAttribute('aria-pressed', String(dailyService));
    setView('daily');
  };
}
$('prev').onclick = $('prevPairs').onclick = () => {
  page = Math.max(0, page - 1);
  refresh(true, true);
};
$('next').onclick = $('nextPairs').onclick = () => {
  page++;
  refresh(true, true);
};
$('export').onclick = () => {
  try { location.href = '/api/export?' + params(true); }
  catch (e) { showError(e.message); }
};
document.querySelectorAll('[data-view]').forEach(b => b.onclick = () => setView(b.dataset.view));
const today = new Date();
today.setMinutes(today.getMinutes() - today.getTimezoneOffset());
$('from').value = $('to').value = today.toISOString().slice(0, 10);

let resumeRequest = false;
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    clearTimeout(refreshTimer);
    if (pathRequest) resetPaths();
    if (request) {
      resumeRequest = true;
      request.abort();
    }
  } else if (view === 'overview' || resumeRequest) {
    resumeRequest = false;
    refresh(true, view === 'connections' && page > 0);
  }
});

setupBudget();
refresh();
