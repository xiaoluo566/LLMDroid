const el = id => document.getElementById(id);

const labels = {
  live: '实验进行中', finished: '实验已结束', archive: '历史回看',
  explore: 'DroidBot 动作', maestro: 'MAESTRO 动作', unknown: '历史动作',
  touch: '点击', click: '点击', long_touch: '长按', long_press: '长按',
  scroll: '滑动', swipe: '滑动', set_text: '输入文本', text: '输入文本',
  key: '按键', intent: '启动 / 切换', kill_app: '停止应用', input: '输入框', button: '按钮',
  editable: '输入框', scroller: '滑动区域', clickable: '可点击控件',
  goal_selected: '选择目标', goal_assessed: '目标判定', goal_finished: '目标结束',
  action_proposed: '动作提案', execution_record: '设备执行',
  navigation_result: '到达检查', navigation_anchor_rejected: '入口检查受阻',
  plan_ready: '生成步骤', plan_rejected: '计划校验失败', selection_empty: '候选为空',
  goal_already_satisfied: '目标已满足', selection_rejected: '选目标失败',
  step_assessed: '步骤判定', rule_frozen: '确认验收规则', goal_rule_frozen: '确定目标验收规则',
  goal_verdict_rejected: '目标判定失败', response: '模型输出',
  request_failed: '请求失败', action_rejected: '动作校验失败',
  guidance_choice_rejected: '引导选择被拒绝', goal_preparation_blocked: '目标准备受阻',
  stage_planned: '追加阶段', visual_assessed: '视觉验收', goal_observation_rejected: '证据校验失败',
  follow_up_planned: '规划后续探索', follow_up_skipped: '跳过后续探索', follow_up_finished: '后续探索判定',
};
const state = {
  data: null, selected: null, side: 'after', selectedPage: null,
  marker: null, highlight: null, following: true, playback: null, lastResponse: null,
};
const roleLabels = { Planner: '规划', Data: '数据与动作', Oracle: '验收' };
const verdictLabels = new Map([
  ['PASS', '通过'], ['FAIL', '失败'], ['UNKNOWN', '待确认'], ['BLOCKED', '受阻'], ['SKIPPED', '已跳过'],
]);
const clock = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });

function nameOf(value) {
  const key = String(value || '').toLowerCase();
  return Object.hasOwn(labels, key) ? labels[key] : (value || '观察页面');
}

function timeOf(value) {
  const str = String(value || '');
  if (str.includes('T') && Number.isFinite(Date.parse(str))) return clock.format(new Date(str));
  const match = str.match(/[T_](\d{2}):?(\d{2}):?(\d{2})/);
  return match ? match.slice(1).join(':') : str;
}

function pageName(page) {
  if (page?.activity) return String(page.activity).split('.').pop();
  return page?.label || '设备页面';
}

function imageUrl(value) {
  if (typeof value !== 'string' || !value.startsWith('/image/')) return null;
  const url = new URL(value, window.location.origin);
  return url.origin === window.location.origin && url.pathname.startsWith('/image/') ? url.href : null;
}

function button(text, className, onClick) {
  const control = document.createElement('button');
  control.type = 'button';
  control.className = className;
  control.textContent = text;
  control.addEventListener('click', onClick);
  return control;
}

function tag(text, className = 'tag') {
  const item = document.createElement('span');
  item.className = className;
  item.textContent = text;
  return item;
}

function rows() { return state.data?.rows || []; }
function selectedRow() { return rows().find(row => row.seq === state.selected); }
function markers() { return state.data?.guidance_markers || []; }
function selectedMarker() { return markers().find(marker => marker.seq === state.marker); }

function viewFor(row, side) {
  const exact = row?.[side + '_view'];
  const fallback = state.data?.pages?.[row?.[side]];
  return exact?.image ? { ...fallback, ...exact } : fallback || exact || null;
}

function describedAction(row) {
  const label = row.action?.label;
  const kind = nameOf(row.action?.kind);
  return label && label !== kind ? kind + ' · ' + label : kind;
}

function stopPlayback() {
  if (state.playback !== null) window.clearInterval(state.playback);
  state.playback = null;
}

function choose(row, side = 'after') {
  state.marker = null;
  state.selected = row?.seq ?? null;
  state.side = row && !viewFor(row, side) && viewFor(row, 'before') ? 'before' : side;
  state.selectedPage = null;
  state.highlight = null;
}

function showRow(row) {
  stopPlayback();
  state.following = false;
  choose(row);
  render();
}

function showMarker(marker, scroll = false) {
  stopPlayback();
  state.following = false;
  const row = rows().find(row => row.seq === marker.row_seq);
  choose(row);
  state.marker = marker.seq;
  render();
  if (scroll) {
    const offset = guidanceOffsets.get(String(marker.seq));
    if (offset !== undefined) el('timeline').scrollTop = offset;
    syncTimelineThumb();
    el('timeline-jumps').querySelector('[aria-current]')?.focus({ preventScroll: true });
  }
}

function step(delta) {
  const list = rows();
  const index = list.findIndex(row => row.seq === state.selected);
  const destination = list[index + delta];
  if (!destination) return false;
  state.following = false;
  choose(destination);
  render();
  return true;
}

function visibleRows() {
  const filter = el('timeline-filter').value;
  if (filter === 'guidance') return [];
  if (filter === 'pages') return rows().filter(row => row.new_pages?.length);
  if (filter === 'controls') return rows().filter(row => row.new_controls?.length);
  return rows();
}

function counts() {
  const controls = new Set();
  for (const row of rows()) {
    for (const control of row.new_controls || []) controls.add(JSON.stringify([control.page_id, control.id]));
  }
  el('page-count').textContent = Object.keys(state.data.pages || {}).length;
  el('control-count').textContent = state.data.captured_controls ? controls.size : '—';
  el('step-count').textContent = rows().filter(row => row.action?.kind).length;
}

const guidanceOffsets = new Map();

function syncTimelineThumb() {
  const timeline = el('timeline');
  const input = el('timeline-scroll');
  input.value = Math.round(Number(input.max) - timeline.scrollTop);
  input.setAttribute('aria-valuetext', (Number(input.max) ? Math.round(100 * Number(input.value) / Number(input.max)) : 0) + '%');
}

function renderTimelineRail() {
  const timeline = el('timeline');
  const rail = el('timeline-rail');
  const jumps = el('timeline-jumps');
  const focused = jumps.contains(document.activeElement) ? document.activeElement.dataset.marker : null;
  const input = el('timeline-scroll');
  rail.hidden = timeline.scrollHeight <= timeline.clientHeight;
  const maximum = timeline.scrollHeight - timeline.clientHeight;
  input.max = Math.max(0, maximum);
  syncTimelineThumb();
  guidanceOffsets.clear();
  const origin = timeline.getBoundingClientRect().top - timeline.scrollTop;
  const marks = new Map(markers().map(marker => [String(marker.seq), marker]));
  const dots = rail.hidden ? [] : [...timeline.querySelectorAll('.guidance-entry')].map(entry => {
    const marker = marks.get(entry.dataset.marker);
    const box = entry.getBoundingClientRect();
    const offset = Math.min(maximum, Math.max(0, box.top - origin + (box.height - timeline.clientHeight) / 2));
    guidanceOffsets.set(entry.dataset.marker, offset);
    const dot = button('', 'timeline-jump', () => showMarker(marker, true));
    dot.dataset.marker = marker.seq;
    dot.style.top = 100 * offset / maximum + '%';
    dot.title = '低增长触发 · ' + timeOf(marker.tag);
    dot.setAttribute('aria-label', dot.title);
    if (marker.seq === state.marker) dot.setAttribute('aria-current', 'step');
    const symbol = tag('', 'guidance-dot');
    symbol.setAttribute('aria-hidden', 'true');
    dot.append(symbol);
    return dot;
  });
  jumps.replaceChildren(...dots);
  dots.find(dot => dot.dataset.marker === focused)?.focus({ preventScroll: true });
}

function renderTimeline() {
  const list = visibleRows();
  const timeline = el('timeline');
  const focusedSequence = timeline.contains(document.activeElement) ? document.activeElement.dataset.entry : null;
  const scrollTop = timeline.scrollTop;
  let focusTarget = null;
  const fragment = document.createDocumentFragment();
  const filter = el('timeline-filter').value;
  const flags = filter === 'all' || filter === 'guidance' ? markers() : [];
  const flagsByRow = new Map();
  for (const marker of flags) {
    if (!flagsByRow.has(marker.row_seq)) flagsByRow.set(marker.row_seq, []);
    flagsByRow.get(marker.row_seq).push(marker);
  }
  const addFlag = marker => {
    const li = document.createElement('li');
    const entry = button('', 'timeline-entry guidance-entry', () => showMarker(marker));
    entry.dataset.entry = 'guidance-' + marker.seq;
    entry.dataset.marker = marker.seq;
    if (entry.dataset.entry === focusedSequence) focusTarget = entry;
    if (marker.seq === state.marker) entry.setAttribute('aria-current', 'step');
    const meta = tag('', 'timeline-meta');
    const dot = tag('', 'guidance-dot');
    dot.setAttribute('aria-hidden', 'true');
    const title = tag('', 'guidance-title');
    title.append(dot, '低增长 · 模型引导');
    meta.append(title, tag(timeOf(marker.tag), 'time'));
    entry.append(meta);
    if (Number.isInteger(marker.candidate_count)) {
      entry.append(tag(marker.candidate_count + ' 个候选', 'marker-caption'));
    }
    li.append(entry);
    fragment.append(li);
  };
  if (filter === 'guidance') {
    [...flags].reverse().forEach(addFlag);
  } else {
    [...(flagsByRow.get(null) || [])].reverse().forEach(addFlag);
  }
  for (const row of [...list].reverse()) {
    [...(flagsByRow.get(row.seq) || [])].reverse().forEach(addFlag);
    const li = document.createElement('li');
    const entry = button('', 'timeline-entry', () => showRow(row));
    entry.dataset.seq = row.seq;
    entry.dataset.entry = 'action-' + row.seq;
    if (entry.dataset.entry === focusedSequence) focusTarget = entry;
    if (row.seq === state.selected && state.marker === null) entry.setAttribute('aria-current', 'step');
    const meta = tag('', 'timeline-meta');
    meta.append(tag('#' + row.seq, 'row-number'), tag(timeOf(row.tag), 'time'));
    const heading = tag(describedAction(row), 'timeline-name');
    const badges = tag('', 'badges');
    if (row.new_pages?.length) badges.append(tag('+' + row.new_pages.length + ' 页面', 'tag page-tag'));
    if (row.new_controls?.length) badges.append(tag('+' + row.new_controls.length + ' 控件', 'tag control-tag'));
    if (row.action?.first_operated) badges.append(tag('首次操作', 'tag action-tag'));
    entry.append(meta, heading, badges);
    li.append(entry);
    fragment.append(li);
  }
  timeline.replaceChildren(fragment);
  renderTimelineRail();
  timeline.scrollTop = state.following ? 0 : scrollTop;
  syncTimelineThumb();
  focusTarget?.focus({ preventScroll: true });
  el('timeline-empty').hidden = list.length > 0 || flags.length > 0;
  el('timeline-empty').textContent = filter === 'guidance' ? '这批实验暂无低增长触发记录。'
    : rows().length ? '当前筛选暂无记录。' : '等待实验记录。';
}

function addBounds(target, bounds, width, height, className) {
  if (!Array.isArray(bounds) || bounds.length !== 4 || !bounds.every(Number.isFinite) ||
      !(width > 0) || !(height > 0)) return;
  const [left, top, right, bottom] = bounds;
  const clamp = (position, dimension) => Math.max(0, Math.min(100, 100 * position / dimension));
  const x = clamp(left, width);
  const y = clamp(top, height);
  const w = clamp(right, width) - x;
  const h = clamp(bottom, height) - y;
  if (w <= 0 || h <= 0) return;
  const outline = document.createElement('span');
  outline.className = className;
  Object.assign(outline.style, { left: x + '%', top: y + '%', width: w + '%', height: h + '%' });
  target.append(outline);
}

function screenView(row) {
  if (!state.selectedPage) return viewFor(row, state.side);
  if (state.selectedPage === row[state.side]) return viewFor(row, state.side);
  return state.data.pages[state.selectedPage] || null;
}

function renderBounds() {
  const overlay = el('overlays');
  overlay.replaceChildren();
  const row = selectedRow();
  const page = row && screenView(row);
  if (!page) return;
  const image = el('screenshot');
  // The report may store physical display dimensions; the screenshot is what bounds overlay.
  const width = image.naturalWidth || page.width;
  const height = image.naturalHeight || page.height;
  for (const control of row.new_controls || []) {
    const observation = control.observation || control.side;
    if (control.page_id !== page.id || (observation && observation !== state.side)) continue;
    const highlighted = state.highlight === control.id ? ' selected' : '';
    addBounds(overlay, control.bounds, width, height, 'outline discovery' + highlighted);
  }
  if (state.side === 'before' && page.id === row.before) {
    addBounds(overlay, row.action?.bounds, width, height, 'outline action');
  }
}

function renderScreen(row) {
  for (const side of ['before', 'after']) {
    const element = el('side-' + side);
    element.disabled = !viewFor(row, side);
    element.setAttribute('aria-pressed', String(state.side === side));
  }
  const page = row && screenView(row);
  el('screen-detail').textContent = page
    ? [pageName(page), state.marker !== null && '触发附近'].filter(Boolean).join(' · ')
    : '选择一条记录查看截图';
  const image = el('screenshot');
  const source = imageUrl(page?.image);
  el('screen-frame').hidden = !source;
  el('screen-empty').hidden = Boolean(source);
  el('screen-empty-detail').textContent = row ? '这条记录没有对应的截图。' : '实验记录到第一个页面后，截图会出现在这里。';
  if (source && image.src !== source) image.src = source;
  if (!source) image.removeAttribute('src');
  renderBounds();
}

function inspectPage(row, pageId, side, highlight = null) {
  stopPlayback();
  state.following = false;
  state.side = side || (pageId === row.after ? 'after' : 'before');
  state.selectedPage = pageId;
  state.highlight = highlight;
  render();
}

function renderDetail(row, marker) {
  el('details-title').textContent = marker ? '引导详情' : '本步详情';
  if (marker) {
    el('step-details').hidden = true;
    el('details-empty').hidden = true;
    el('step-number').textContent = timeOf(marker.tag);
    return;
  }
  el('step-details').hidden = !row;
  el('details-empty').hidden = Boolean(row);
  el('step-number').textContent = row ? '#' + row.seq : '—';
  if (!row) return;
  el('phase').textContent = nameOf(row.phase || 'unknown');
  el('phase').dataset.phase = row.phase || 'unknown';
  el('action-title').textContent = describedAction(row);
  el('action-time').textContent = [timeOf(row.tag), row.action?.first_operated && '首次操作'].filter(Boolean).join(' · ');
  const newPages = row.new_pages || [];
  el('new-pages-block').hidden = !newPages.length;
  const pageItems = newPages.map(id => {
    const item = document.createElement('li');
    item.append(button(pageName(state.data.pages[id]), 'detail-button', () => inspectPage(row, id)));
    return item;
  });
  el('new-pages').replaceChildren(...pageItems);
  const controls = row.new_controls || [];
  el('controls-empty').hidden = controls.length > 0;
  el('controls-empty').textContent = state.data.captured_controls ? '本步没有首次发现的控件。' : '这批实验未采集首次发现的控件。';
  const controlItems = controls.map(control => {
    const item = document.createElement('li');
    const entry = button('', 'detail-button', () => inspectPage(row, control.page_id,
      control.observation || control.side, control.id));
    entry.append(tag(control.label || '未命名控件', 'detail-name'), tag(nameOf(control.kind), 'detail-kind'));
    if (control.id === state.highlight) entry.setAttribute('aria-current', 'true');
    item.append(entry);
    return item;
  });
  el('new-controls').replaceChildren(...controlItems);
}

function renderAgents(row, marker) {
  el('agent-panel').hidden = !row && !marker;
  if (!row && !marker) return;
  const events = (marker || row).agent_events || {};
  el('agent-context').textContent = marker
    ? (marker.summary || '覆盖增长停滞后的引导窗口，含同轮候补。')
    : '与当前动作关联的输出。目标上下文会标明。';
  const cards = Object.entries(roleLabels).map(([role, label]) => {
    const card = document.createElement('section');
    card.className = 'agent-card';
    card.dataset.role = role;
    const title = document.createElement('h4');
    title.append(role, tag(label, 'agent-role'));
    card.append(title);
    const records = events[role] || [];
    if (!records.length) {
      const empty = tag(marker ? '此引导暂无输出' : '此动作暂无输出', 'muted agent-empty');
      card.append(empty);
      return card;
    }
    const list = document.createElement('ol');
    list.className = 'agent-events';
    for (const record of records) {
      const item = document.createElement('li');
      const heading = tag('', 'agent-event-heading');
      heading.append(tag(nameOf(record.event)));
      if (record.follow_up_step === 1 || record.follow_up_step === 2) {
        heading.append(tag(`后续探索第 ${record.follow_up_step} 步`, 'muted agent-scope'));
      }
      if (record.status) {
        const status = tag(verdictLabels.get(record.status) || record.status, 'agent-verdict');
        status.dataset.status = record.status;
        heading.append(status);
      }
      if (!marker && record.scope === 'goal') heading.append(tag('目标上下文', 'muted agent-scope'));
      if (record.tag) heading.append(tag(timeOf(record.tag), 'muted agent-time'));
      item.append(heading);
      if (record.summary) item.append(tag(record.summary, 'agent-summary'));
      list.append(item);
    }
    card.append(list);
    return card;
  });
  el('agent-outputs').replaceChildren(...cards);
}

function renderGoals() {
  const events = state.data.goal_events || [];
  el('goals').hidden = !events.length;
  el('goal-count').textContent = events.length + ' 条';
  const items = [...events].reverse().map(event => {
    const item = document.createElement('li');
    item.append(tag(String(event.role || 'MAESTRO') + ' · ' + nameOf(event.event), 'goal-title'));
    if (event.summary) item.append(tag(event.summary, 'muted goal-summary'));
    return item;
  });
  el('goal-events').replaceChildren(...items);
}

function render() {
  if (!state.data) return;
  const row = selectedRow();
  const total = rows().length;
  const index = rows().indexOf(row);
  const follow = el('follow');
  follow.disabled = !total;
  follow.textContent = state.following ? (state.data.mode === 'live' ? '暂停跟随' : '已定位最新') : '回到最新';
  follow.setAttribute('aria-pressed', String(state.following));
  el('previous').disabled = index <= 0;
  el('next').disabled = index < 0 || index >= total - 1;
  el('play').disabled = total < 2;
  el('play').textContent = state.playback === null ? '播放' : '暂停';
  el('archive-note').hidden = state.data.mode !== 'archive' || state.data.captured_controls;
  el('connection').dataset.mode = state.data.mode;
  el('connection').textContent = nameOf(state.data.mode);
  if (state.data.run_name) el('run-name').textContent = state.data.run_name;
  counts();
  renderTimeline();
  renderScreen(row);
  const marker = selectedMarker();
  renderDetail(row, marker);
  renderAgents(row, marker);
  renderGoals();
}

el('timeline-filter').addEventListener('change', renderTimeline);
el('timeline').addEventListener('scroll', syncTimelineThumb, { passive: true });
el('timeline-scroll').addEventListener('input', event => {
  stopPlayback();
  state.following = false;
  const input = event.currentTarget;
  el('timeline').scrollTop = Number(input.max) - Number(input.value);
  syncTimelineThumb();
});
el('timeline-scroll').addEventListener('change', render);
window.addEventListener('resize', renderTimelineRail);
el('screenshot').addEventListener('load', renderBounds);
el('screenshot').addEventListener('error', () => {
  if (!el('screenshot').getAttribute('src')) return;
  el('screen-frame').hidden = true;
  el('screen-empty').hidden = false;
  el('screen-empty-detail').textContent = '暂时无法读取这张截图。';
});
for (const side of ['before', 'after']) {
  el('side-' + side).addEventListener('click', () => {
    stopPlayback();
    state.following = false;
    state.side = side;
    state.selectedPage = null;
    state.highlight = null;
    render();
  });
}
el('follow').addEventListener('click', () => {
  stopPlayback();
  state.following = state.data.mode !== 'live' || !state.following;
  if (state.following) choose(rows().at(-1));
  render();
});
el('previous').addEventListener('click', () => { stopPlayback(); step(-1); });
el('next').addEventListener('click', () => { stopPlayback(); step(1); });
el('play').addEventListener('click', () => {
  if (state.playback !== null) {
    stopPlayback();
  } else {
    state.following = false;
    if (state.selected === rows().at(-1)?.seq) choose(rows()[0]);
    state.playback = window.setInterval(() => {
      if (!step(1)) {
        stopPlayback();
        render();
      }
    }, 1200);
  }
  render();
});

async function refresh() {
  try {
    const response = await fetch('/api/run', { cache: 'no-store' });
    if (!response.ok) throw new Error('Run unavailable');
    const body = await response.text();
    el('connect-error').hidden = true;
    if (body !== state.lastResponse) {
      const data = JSON.parse(body);
      const firstRows = !rows().length && data.rows.length > 0;
      const oldLatest = rows().at(-1)?.seq;
      state.data = data;
      state.lastResponse = body;
      const latest = rows().at(-1);
      const marker = selectedMarker();
      const startAtOldest = firstRows && data.mode !== 'live' && !marker;
      if (startAtOldest) state.following = false;
      if (marker && marker.row_seq !== state.selected) {
        state.selected = marker.row_seq;
      } else if (!marker && (!selectedRow() || (state.following && latest?.seq !== oldLatest))) {
        choose(data.mode === 'live' ? latest : (state.following ? latest : rows()[0]));
      }
      render();
      if (startAtOldest) {
        const timeline = el('timeline');
        timeline.scrollTop = timeline.scrollHeight - timeline.clientHeight;
        syncTimelineThumb();
      }
    } else {
      el('connection').dataset.mode = state.data.mode;
      el('connection').textContent = nameOf(state.data.mode);
    }
  } catch {
    el('connection').dataset.mode = 'error';
    el('connection').textContent = '读取中断';
    el('connect-error').hidden = false;
  } finally {
    window.setTimeout(refresh, 1500);
  }
}
refresh();
