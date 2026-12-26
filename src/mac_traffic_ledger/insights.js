'use strict';

function renderAnalysis(data) {
  const events = data.events;
  $('eventCount').textContent = events.length + ' 条事件';
  $('events').innerHTML = table(['事件 / 时段', '进程或目标', '上传', '下载', '合计'],
    events.map((event, i) => {
      const period = minuteSpan(event.start, event.end - 1);
      const path = event.process?.[1];
      return '<tr><td><button class="target-link" data-event="' + i + '" aria-label="查看 '
        + esc(event.title) + ' ' + esc(event.kind) + ' 的连接">' + esc(event.kind) + '</button>'
        + '<span class="event-time">' + esc(period) + '</span></td>'
        + '<td class="event-reason"><span title="' + esc(path) + '">' + esc(event.title) + '</span>'
        + '<p class="caption">' + esc(event.reason) + '</p></td>' + trafficCells(event) + '</tr>';
    }), '选定时段内未发现达到分析阈值的事件。');
  $('events').querySelectorAll('[data-event]').forEach(button => {
    button.onclick = () => {
      const event = events[Number(button.dataset.event)];
      drillDown('connections', event, '事件时段', {process:event.process, host:event.host});
    };
  });
}

function dayCoverage(period) {
  return '有记录 ' + period.days_recorded + ' / ' + period.days_expected + ' 天'
    + (period.ongoing ? ' · 今天尚未结束' : '');
}

function serviceCoverage(d) {
  const first = d.first_service_date;
  const since = first ? '服务汇总自 ' + first + ' 起' + (d.first_day_partial ? '（首日不完整）' : '') : '暂无服务汇总';
  return since + ' · ' + dayCoverage(d) + (d.partial ? ' · 仅计已采集的流量' : '');
}

function renderChanges(id, key, rows, data, empty) {
  const isProcess = key === 'process';
  const label = isProcess ? '进程' : '服务';
  const amount = (row, index, period) => {
    const value = row[period];
    if (!value) return bytes(0);
    const title = '查看 ' + row[key] + (period === 'current' ? ' 本期' : ' 上期') + '的去向';
    return '<button class="target-link" data-index="' + index + '" data-period="' + period
      + '" aria-label="' + esc(title) + '">' + bytes(value) + '</button>';
  };
  $(id).innerHTML = table([label, '本期', '上期', '增减'], rows.map((row,i) =>
    cells([esc(row[key]), amount(row,i,'current'), amount(row,i,'previous'), signedBytes(row.delta)])
  ), empty);
  $(id).querySelectorAll('[data-period]').forEach(button => button.onclick = () => {
    const {index, period} = button.dataset;
    const name = rows[Number(index)][key];
    $('byHost').setAttribute('aria-pressed', 'true');
    $('byService').setAttribute('aria-pressed', 'false');
    drillDown('overview', data[period], period === 'current' ? '对比本期' : '对比上期',
      isProcess ? {process:[name]} : {service:name});
  });
}

function renderCompare(data) {
  const {current, previous} = data;
  const comparable = current.days_recorded && previous.days_recorded;
  for (const key of ['current', 'previous']) {
    const period = data[key];
    const first = day(period.start), last = day(period.end - 1);
    $(key + 'Total').textContent = period.days_recorded ? bytes(period.up + period.down) : '暂无记录';
    $(key + 'Period').textContent = (first === last ? first : first + ' 至 ' + last) + ' · ' + dayCoverage(period);
  }
  const prior = previous.up + previous.down;
  const diff = current.up + current.down - prior;
  $('changeTotal').textContent = comparable ? signedBytes(diff) : '—';
  $('changePercent').textContent = !comparable ? '暂无可比较记录'
    : !prior ? '上期用量为零' : (diff > 0 ? '+' : '') + (diff / prior * 100).toFixed(2) + '%';
  const partial = current.partial || previous.partial;
  $('compareNote').textContent = (partial ? '记录不完整，汇总仅含已采集的流量。' : '')
    + (comparable ? '按增减量的绝对值排列前 10 项。点击本期或上期用量查看去向，明细保留 30 天。' : '');
  renderChanges('compareProcesses', 'process', data.processes, data,
    comparable ? '所选路由暂无进程流量。' : '至少一期缺少记录，暂无可比较记录。');
  const since = data.first_service_date ? '服务汇总自 ' + data.first_service_date + ' 起。' : '';
  renderChanges('compareServices', 'service', data.services, data,
    data.services_partial ? since + '至少一期服务记录不完整，暂不比较。' : '所选路由暂无服务流量。');
}

function pairEvidence(pair, index) {
  const period = minuteSpan(pair.start, pair.end - 1);
  const fields = [
    ['连接 ID', r => r.id], ['进程', r => r.process], ['识别方式', r => r.attribution],
    ['入站类型', r => r.inbound], ['目标域名', r => r.host], ['目标 IP', r => r.ip],
    ['出口节点', r => r.node], ['首次观察', r => date(r.first_seen)], ['最后观察', r => date(r.last_seen)],
    ['时段内上传', r => bytes(r.up)], ['时段内下载', r => bytes(r.down)]
  ];
  const evidence = fields.map(([label, read]) =>
    cells([label, esc(read(pair.left) || '未记录'), esc(read(pair.right) || '未记录')]));
  return '<details class="pair"><summary><span class="pair-heading"><span>' + esc(pair.host)
    + '<span class="event-time">' + esc(period) + '</span></span>'
    + '<span class="num">' + bytes(pair.bytes) + '</span></span></summary>'
    + '<p>' + esc(pair.reason) + ' 按分钟核对，上下行分别取两端较小值，合计重合 '
    + bytes(pair.minute_overlap_bytes) + '。</p><div class="table-scroll">'
    + table(['关联证据', '域名连接', 'IP 连接'], evidence) + '</div>'
    + '<button class="target-link" data-pair="' + index + '">查看此时段代理连接</button></details>';
}

let pathRequest;

function resetPaths() {
  pathRequest?.abort();
  $('pathReport').classList.add('hidden');
  $('loadPaths').classList.remove('hidden');
}

async function loadPaths(relayName = '') {
  if (!paginationRange) return;
  const [start, end] = paginationRange;
  const query = new URLSearchParams({view:'explain', start, end, route:'PROXY'});
  if (relayName) query.set('process_name', relayName);
  const request = pathRequest = new AbortController();
  $('loadPaths').classList.add('hidden');
  $('pathReport').classList.remove('hidden');
  $('pathResults').classList.add('hidden');
  $('allRelays').classList.add('hidden');
  $('pathTitle').textContent = '中转路径' + (relayName ? ' · ' + relayName : '');
  $('pathNote').textContent = '正在读取中转路径…';
  try {
    const data = await readData(query, request.signal);
    renderPaths(data, relayName);
    $('pathResults').classList.remove('hidden');
  } catch (error) {
    if (error.name === 'AbortError') return;
    $('pathNote').textContent = error.message;
    $('loadPaths').classList.remove('hidden');
  } finally {
    if (pathRequest === request) pathRequest = null;
  }
}

function renderPaths({paths, services, connections, up, down}, relayName) {
  $('allRelays').classList.toggle('hidden', !relayName);
  $('pathNote').textContent = (relayName ? '同名进程' : '全部中转进程') + '共 ' + connections
    + ' 条代理连接，合计 ' + bytes(up + down) + '。按流量展示前 10 项，展开识别方式查看依据。';
  $('relayPaths').innerHTML = table(['进程 / 识别方式', '入站类型', '路由 / 出口节点', '连接数', '上传', '下载', '合计'],
    paths.map(r => '<tr><td>' + processName(r)
      + '<details class="path-reason"><summary>' + esc(r.attribution) + '</summary><p>' + esc(r.reason)
      + '</p></details></td><td>' + esc(r.inbound || '未记录') + '</td><td>' + esc(r.route)
      + '<span class="path" title="' + esc(r.node) + '">' + esc(r.node || '未记录') + '</span></td>'
      + '<td class="num">' + esc(r.connections) + '</td>' + trafficCells(r) + '</tr>'),
    '所选时段暂无对应的中转连接。');
  $('relayDestinations').classList.toggle('hidden', !services.length);
  $('relayServices').innerHTML = table(['服务', '连接数', '上传', '下载', '合计'], services.map(r =>
    '<tr><td>' + esc(r.service) + '</td><td class="num">' + esc(r.connections) + '</td>' + trafficCells(r) + '</tr>'));
}

function showPairs(filter) {
  pairFilter = filter;
  page = 0;
  refresh();
}

function pairRanking(id, key, label, data, total) {
  $(id).innerHTML = table([label, '配对数', '疑似重复', '占比'], data.map((row, i) =>
    cells(['<button class="target-link" data-row="' + i + '">' + esc(row[key]) + '</button>',
      row.pair_count, bytes(row.suspected_bytes), (row.suspected_bytes / total * 100).toFixed(1) + '%'])));
  $(id).querySelectorAll('[data-row]').forEach(button => button.onclick = () =>
    showPairs({key, value:data[Number(button.dataset.row)][key]}));
}

function renderInner(inner) {
  const check = $('innerCheck');
  check.classList.toggle('over', inner.status === 'misclassified');
  if (!inner.connections) {
    check.textContent = '所选时段没有带 Inner 标记且有流量的记录，无法核对转发归类。';
    return;
  }
  check.textContent = inner.connections + ' 条 Inner 连接，共 ' + bytes(inner.total_bytes) + '。'
    + (inner.status === 'ok' ? '全部归为内部转发，计入代理账单 0.00 MB。' :
      (inner.connections - inner.internal_connections) + ' 条归类异常，其中 '
      + inner.proxy_connections + ' 条计入代理账单，共 ' + bytes(inner.proxy_bytes) + '。');
}

function renderAudit(d) {
  $('auditRaw').textContent = bytes(d.raw_bytes);
  $('auditSuspected').textContent = bytes(d.suspected_bytes);
  $('auditEstimate').textContent = bytes(d.estimated_bytes);
  $('auditAttribution').textContent = '中转进程 ' + bytes(d.relay_bytes) + ' · 未知进程 ' + bytes(d.unknown_bytes)
    + '。疑似重复仅供核对，原始账单和套餐预估保持不变。';
  renderCoverage('auditCoverage', d.coverage);
  renderInner(d.inner);
  $('pairBreakdown').classList.toggle('hidden', !d.pair_count);
  if (d.pair_count) {
    const verified = d.minute_overlap_bytes !== null;
    $('verifyPairs').classList.toggle('hidden', verified);
    $('overlapNote').textContent = '共 ' + d.pair_count + ' 对'
      + (verified ? '，同一分钟、同一方向重合 ' + bytes(d.minute_overlap_bytes) : '')
      + '。两张表按同一批配对统计，点击名称筛选下方连接。';
    pairRanking('pairServices', 'service', '目标服务', d.services, d.suspected_bytes);
    pairRanking('pairHosts', 'host', '目标域名 · 前 10', d.hosts, d.suspected_bytes);
  }
  $('pairFilter').classList.toggle('hidden', !pairFilter);
  if (pairFilter) $('pairSelection').textContent = pairFilter.value + ' · 疑似重复 ' + bytes(d.matched_bytes);
  $('clearPairFilter').onclick = () => showPairs(null);
  const count = d.matched_count;
  const offset = page * pairPageSize;
  const span = d.pairs.length === 1 ? (offset + 1) : (offset + 1) + '–' + (offset + d.pairs.length);
  $('pairCount').textContent = '共 ' + count + ' 对'
    + (count > pairPageSize ? ' · 显示第 ' + span + ' 对' : '');
  $('pairPages').classList.toggle('hidden', count <= pairPageSize);
  $('pairPageLabel').textContent = '第 ' + (page + 1) + ' / ' + Math.ceil(count / pairPageSize) + ' 页';
  $('prevPairs').disabled = page === 0;
  $('nextPairs').disabled = offset + pairPageSize >= count;
  $('pairs').innerHTML = d.pairs.map(pairEvidence).join('') || '<p class="empty">未发现符合条件的疑似重复连接。</p>';
  $('pairs').querySelectorAll('[data-pair]').forEach(button => button.onclick = () => {
    $('route').value = 'PROXY';
    drillDown('connections', d.pairs[Number(button.dataset.pair)], '配对时段', {});
  });
}

let plan, legacyPlan;
let activeNodes = [];

function editBudget(settings, title) {
  $('budgetTitle').textContent = title;
  $('quotaInput').value = settings.quota_mb;
  $('dayInput').value = settings.reset_day;
  $('providerInput').value = '';
  $('providerInput').disabled = false;
  $('clearReading').checked = false;
  $('budgetError').classList.add('hidden');
  const names = new Set([...activeNodes, ...Object.keys(settings.rates)]);
  const fields = Array.from(names, name =>
    '<label><span>' + esc(name) + '</span><input type="number" min="0" step="any" required'
    + ' data-node="' + esc(name) + '" value="' + esc(settings.rates[name] ?? 1) + '"></label>'
  );
  $('rateFields').innerHTML = fields.join('') || '<p class="caption">本期暂无节点记录。</p>';
  $('budgetDialog').showModal();
}

async function saveBudget(event) {
  event.preventDefault();
  const rates = [];
  for (const input of $('rateFields').querySelectorAll('[data-node]')) {
    if (input.valueAsNumber !== 1) rates.push([input.dataset.node, input.valueAsNumber]);
  }
  const payload = {
    quota_mb:$('quotaInput').valueAsNumber,
    reset_day:$('dayInput').valueAsNumber,
    rates:Object.fromEntries(rates)
  };
  if ($('clearReading').checked) payload.provider_mb = null;
  else if ($('providerInput').value !== '') payload.provider_mb = $('providerInput').valueAsNumber;
  $('saveBudget').disabled = true;
  $('budgetError').classList.add('hidden');
  try {
    const response = await fetch('/api/budget', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)
    });
    const data = await response.json();
    if (!response.ok) throw Error(data.error);
    renderBudget(data);
    $('budgetDialog').close();
    refresh(false);
  } catch (error) {
    $('budgetError').textContent = '保存失败，请检查设置后重试。' + error.message;
    $('budgetError').classList.remove('hidden');
  } finally {
    $('saveBudget').disabled = false;
  }
}

function setupBudget() {
  try {
    const saved = localStorage.getItem('ledger-budget');
    if (saved) legacyPlan = JSON.parse(saved);
  } catch (_) {}
  $('refreshBudget').onclick = () => refresh();
  $('cancelBudget').onclick = () => $('budgetDialog').close();
  $('editBudget').onclick = () => editBudget(plan, '套餐设置');
  $('importBudget').onclick = () => editBudget(legacyPlan, '导入旧套餐设置');
  $('recordUsage').onclick = () => {
    editBudget(plan, '录入服务商用量');
    $('providerInput').focus();
  };
  $('clearReading').onchange = () => { $('providerInput').disabled = $('clearReading').checked; };
  $('budgetForm').onsubmit = saveBudget;
}

function renderReview(review) {
  $('cycleReview').classList.remove('hidden');
  $('reviewPairs').disabled = !review;
  $('reviewFigures').classList.toggle('hidden', !review?.pair_count);
  $('reviewCoverage').classList.toggle('hidden', !review?.coverage.partial);
  if (!review) {
    $('reviewNote').textContent = '正在按分钟核对本期旧连接…';
    return;
  }
  $('reviewPairs').onclick = () => drillDown('audit', review, '本期套餐', {});
  renderCoverage('reviewCoverage', review.coverage);
  $('reviewNote').textContent = review.pair_count
    ? '本期明细中有 ' + review.pair_count + ' 对疑似重复连接。以下假设保留域名端，按 IP 端节点倍率扣除同分钟、同方向的重合部分。仅供参考。'
    : '本期保留的明细中未匹配到疑似重复的旧连接。';
  $('cycleOverlap').textContent = bytes(review.minute_overlap_bytes);
  $('adjustedCost').textContent = bytes(review.estimated);
  $('adjustedLabel').textContent = review.remaining < 0 ? '扣除后超出额度' : '扣除后剩余额度';
  $('adjustedBalance').textContent = bytes(Math.abs(review.remaining));
  $('adjustedBalance').classList.toggle('over', review.remaining < 0);
}

function renderBudget(data) {
  renderReview(data.review);
  plan = data.settings;
  activeNodes = data.nodes.map(row => row.node);
  $('editBudget').disabled = $('recordUsage').disabled = false;
  $('storageNote').classList.toggle('hidden', !legacyPlan || data.settings_source !== 'defaults');
  const reading = data.reading;
  $('reading').classList.toggle('hidden', !reading);
  $('clearReadingLabel').classList.toggle('hidden', !reading);
  $('readingTime').textContent = reading ? '录入时间 ' + date(reading.as_of) + ' · 本期最近一次对账'
    : '录入服务商显示的本期已用量，与此刻的本机预估计费核对。';
  if (reading) {
    $('providerAmount').textContent = bytes(reading.provider);
    $('localAmount').textContent = bytes(reading.local);
    $('readingDifference').textContent = signedBytes(reading.difference);
  }
  $('cycle').textContent = day(data.start) + ' 至 ' + day(data.end - 1)
    + ' · 每月 ' + data.reset_day + ' 日重置' + (data.reset_day > 28 ? '（短月取月末）' : '');
  $('actual').textContent = bytes(data.actual);
  $('estimated').textContent = bytes(data.estimated);
  $('balanceLabel').textContent = data.remaining < 0 ? '超出额度' : '剩余额度';
  $('balance').textContent = bytes(Math.abs(data.remaining));
  $('balance').classList.toggle('over', data.remaining < 0);
  const quota = data.quota_mb * 1e6;
  const percent = data.estimated / quota * 100;
  $('usedPercent').textContent = '已用 ' + percent.toFixed(2) + '%';
  $('quotaText').textContent = '本期额度 ' + bytes(quota);
  $('usageBar').value = Math.min(100, percent);
  $('allowance').textContent = '剩余 ' + data.days_left + ' 天（含今天），日均可用 ' + bytes(data.daily_allowance);
  $('forecast').textContent = data.forecast === null ? '暂无周期预测' : '预计本期计费 ' + bytes(data.forecast);
  $('forecast').classList.toggle('over', data.forecast > quota);
  const notes = [];
  if (data.partial) notes.push('本期记录不完整，已用量仅含已采集的数据。');
  if (data.uncovered) notes.push('缺少节点记录的 ' + bytes(data.uncovered) + ' 按 1 倍估算。');
  $('coverage').textContent = notes.join(' ');
  $('nodes').innerHTML = table(['节点', '实际流量', '倍率', '预估计费'], data.nodes.map(row =>
    cells([esc(row.node), bytes(row.total), esc(row.rate) + '×', bytes(row.estimated)])
  ), '本期暂无代理节点记录。');
}
