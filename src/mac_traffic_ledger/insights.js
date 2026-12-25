'use strict';

function renderAnalysis(data) {
  const events = data.events;
  $('eventCount').textContent = events.length + ' 条事件';
  $('events').innerHTML = table(['事件 / 时段', '进程或目标', '上传', '下载', '合计'],
    events.map((event, i) => {
      const period = shortDate(event.start) + ' 至 ' + shortDate(event.end - 1);
      const path = event.process?.[1];
      return '<tr><td><button class="target-link" data-event="' + i + '" aria-label="查看 '
        + esc(event.title) + ' ' + esc(event.kind) + ' 的连接">' + esc(event.kind) + '</button>'
        + '<span class="event-time">' + esc(period) + '</span></td>'
        + '<td class="event-reason"><span title="' + esc(path) + '">' + esc(event.title) + '</span>'
        + '<p class="caption">' + esc(event.reason) + '</p></td>' + trafficCells(event) + '</tr>';
    }), '选定时段内未发现达到分析阈值的事件。');
  $('events').querySelectorAll('[data-event]').forEach(button => {
    button.onclick = () => showEvent(events[Number(button.dataset.event)]);
  });
}

let plan = {quota_mb:300000, reset_day:1, rates:{}};
let activeNodes = [];

function budgetParams() {
  return new URLSearchParams({
    view:'budget', quota_mb:plan.quota_mb, reset_day:plan.reset_day, rates:JSON.stringify(plan.rates)
  });
}

function setupBudget() {
  try {
    const saved = localStorage.getItem('ledger-budget');
    if (saved) plan = JSON.parse(saved);
  } catch (_) {}
  $('refreshBudget').onclick = () => refresh();
  $('cancelBudget').onclick = () => $('budgetDialog').close();
  $('editBudget').onclick = () => {
    $('quotaInput').value = plan.quota_mb;
    $('dayInput').value = plan.reset_day;
    const names = new Set([...activeNodes, ...Object.keys(plan.rates)]);
    const fields = Array.from(names, name =>
      '<label><span>' + esc(name) + '</span><input type="number" min="0" step="any" required'
      + ' data-node="' + esc(name) + '" value="' + esc(plan.rates[name] ?? 1) + '"></label>'
    );
    $('rateFields').innerHTML = fields.join('') || '<p class="caption">本期暂无节点记录。</p>';
    $('budgetDialog').showModal();
  };
  $('budgetForm').onsubmit = event => {
    event.preventDefault();
    const rates = [];
    for (const input of $('rateFields').querySelectorAll('[data-node]')) {
      if (input.valueAsNumber !== 1) rates.push([input.dataset.node, input.valueAsNumber]);
    }
    plan = {
      quota_mb:$('quotaInput').valueAsNumber,
      reset_day:$('dayInput').valueAsNumber,
      rates:Object.fromEntries(rates)
    };
    try {
      localStorage.setItem('ledger-budget', JSON.stringify(plan));
      $('storageNote').classList.add('hidden');
    } catch (_) {
      $('storageNote').classList.remove('hidden');
    }
    $('budgetDialog').close();
    refresh();
  };
}

function renderBudget(data) {
  activeNodes = data.nodes.map(row => row.node);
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
