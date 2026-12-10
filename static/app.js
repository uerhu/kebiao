'use strict';
/* global renderTimetableImage -- 由 timetable-image.js 提供 */

const state = {
  semester: {}, settings: {}, school: {}, schoolPresets: [],
  courses: [], periods: [], days: [],
};
let editingId = null;
let importPreview = [];

const PALETTE = ['#2f5bea', '#0f8b8d', '#b45309', '#7c3aed', '#be185d',
  '#0e7490', '#4d7c0f', '#c2410c', '#4338ca', '#047857'];
const STATUS_TEXT = {
  pending: '待选', confirmed: '已选中', missed: '未选中', dropped: '已退课',
};
const STATUS_BADGE = { pending: '待选', confirmed: '已选' };

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function colorFor(name) {
  let h = 0;
  for (const ch of String(name || '课')) h = (h * 31 + ch.codePointAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length];
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  let data = {};
  try { data = await res.json(); } catch (_) { /* ignore */ }
  if (!res.ok || data.ok === false) throw new Error(data.error || `请求失败 (${res.status})`);
  return data;
}

/* ---------------- 首次打开须知 ---------------- */

const NOTICE_KEY = 'kebiao.notice.v1';
const NOTICE_SECONDS = 10;
let noticeAccepted = false;
let noticeTimer = null;

function noticeWasAccepted() {
  if (noticeAccepted) return true;
  try { return Boolean(localStorage.getItem(NOTICE_KEY)); } catch (_) { return false; }
}

function initNotice() {
  const modal = $('#modalNotice');
  if (!modal || noticeWasAccepted()) return;
  modal.hidden = false;
  document.body.classList.add('notice-open');

  const body = $('#noticeBody');
  const btn = $('#btnNoticeAccept');
  const progress = $('#noticeProgress');
  const deadline = Date.now() + NOTICE_SECONDS * 1000;
  let bottomReached = false;

  const readBottom = () => {
    if (!bottomReached) {
      const gap = body.scrollHeight - body.scrollTop - body.clientHeight;
      if (gap <= 6) bottomReached = true;
    }
    return bottomReached;
  };

  const renderNotice = () => {
    const left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
    const atBottom = readBottom();
    btn.disabled = !(left === 0 && atBottom);
    if (left > 0 && atBottom) {
      progress.textContent = `已读到底部，还需等待 ${left} 秒`;
    } else if (left > 0) {
      progress.textContent = `请滚动阅读到底部（还需 ${left} 秒）`;
    } else if (!atBottom) {
      progress.textContent = '请滚动阅读到底部';
    } else {
      progress.textContent = '阅读完成，可以继续';
    }
  };

  body.addEventListener('scroll', renderNotice, { passive: true });
  window.addEventListener('resize', renderNotice);
  noticeTimer = setInterval(() => {
    renderNotice();
    if (Date.now() >= deadline) clearInterval(noticeTimer);
  }, 200);
  requestAnimationFrame(() => {
    body.scrollTop = 0;
    body.focus();
    renderNotice();
  });

  btn.addEventListener('click', () => {
    if (btn.disabled) return;
    noticeAccepted = true;
    try {
      localStorage.setItem(NOTICE_KEY, new Date().toISOString());
    } catch (_) { /* 隐私模式下只记住本次会话 */ }
    clearInterval(noticeTimer);
    document.body.classList.remove('notice-open');
    modal.hidden = true;
  });
}

/* ---------------- 加载与渲染 ---------------- */

async function loadState() {
  const data = await api('/api/state');
  Object.assign(state, data);
  render();
}

function render() {
  renderHeader();
  renderUnscheduledHint();
  renderModuleHint();
  renderGrid();
  renderList();
}

/* 跨学科发展模块同一模块只能选一门；这里只提示，不阻止手动改状态。 */
const MODULE_KEY = '跨学科发展模块';

function moduleName(course) {
  return String(course.type || '');
}

function confirmedInSameModule(course) {
  const type = moduleName(course);
  if (!type.includes(MODULE_KEY)) return null;
  return (state.courses || []).find((c) =>
    c.id !== course.id && c.status === 'confirmed' && moduleName(c) === type) || null;
}

function renderModuleHint() {
  const el = $('#moduleHint');
  const groups = {};
  for (const c of state.courses || []) {
    if (c.status !== 'confirmed' || !moduleName(c).includes(MODULE_KEY)) continue;
    const key = moduleName(c);
    if (!groups[key]) groups[key] = [];
    groups[key].push(c);
  }
  const bad = Object.values(groups).filter((list) => list.length > 1);
  if (!bad.length) {
    el.hidden = true;
    return;
  }
  el.hidden = false;
  el.innerHTML = `跨学科发展模块只能选一门，当前同一模块选中了
    <strong>${bad.reduce((n, list) => n + list.length, 0)}</strong> 门：
    ${bad.map((list) => list.map((c) => `「${esc(c.name)}」`).join('、')).join('；')}。
    请在下面课程列表里把多余的改成「未选中」。`;
}

function renderUnscheduledHint() {
  const el = $('#unscheduledHint');
  const courses = (state.courses || []).filter(
    (c) => c.status !== 'dropped' && c.status !== 'missed' && !(c.slots || []).length);
  el.hidden = !courses.length;
  if (!courses.length) return;
  el.innerHTML = `有 <strong>${courses.length}</strong> 门课还没有上课时间
    （刚选完课、教务还没排课时会出现）。等课表公布后重新「抓取我的选课」会自动补上，
    也可以在下面的课程列表里点「编辑」手动安排时间。`;
}

function renderHeader() {
  const s = state.semester || {};
  const school = state.school || {};
  const start = s.start ? new Date(s.start + 'T00:00:00') : null;
  const startText = start ? `${start.getMonth() + 1}月${start.getDate()}日` : '未设置';
  $('#semesterInfo').textContent =
    `${s.name || '未命名学期'} · 第 1 周 ${startText} · 共 ${s.weeks || 18} 周`;
  document.title = `课表 · ${[school.school, school.campus].filter(Boolean).join(' ') || '本地课表'}`;
  const app = school.loginApp || '喜鹊儿';
  const qingguo = (school.system || 'qingguo') === 'qingguo';
  $('#loginAppName').textContent = /app$/i.test(app) ? app : `${app} App`;
  $('#loginPlatformHint').textContent =
    (school.platform || '').replace(/^https?:\/\//, '').replace(/\/$/, '') || '教务平台';
  $('#qrUnavailable').hidden = qingguo;
}

function unitStart(period) {
  const periods = state.periods || [];
  const idx = periods.findIndex((p) => Number(p.n) === Number(period));
  if (idx <= 0) return idx === 0;
  return (periods[idx].unit || '') !== (periods[idx - 1].unit || '');
}

function maxPeriod() {
  return (state.periods || []).length || 13;
}

function renderGrid() {
  const grid = $('#grid');
  grid.innerHTML = '';
  const periods = state.periods || [];
  const days = state.days || ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

  // 表头
  const corner = document.createElement('div');
  corner.className = 'g-head';
  corner.style.gridColumn = '1';
  corner.style.gridRow = '1';
  grid.appendChild(corner);

  days.forEach((d, i) => {
    const el = document.createElement('div');
    el.className = 'g-head';
    el.style.gridColumn = String(i + 2);
    el.style.gridRow = '1';
    el.innerHTML = `${esc(d)}<span class="d">${i > 4 ? '周末' : ''}</span>`;
    grid.appendChild(el);
  });

  // 背景格
  periods.forEach((p) => {
    const t = document.createElement('div');
    t.className = 'g-time' + (unitStart(p.n) ? ' unit-start' : '');
    t.style.gridColumn = '1';
    t.style.gridRow = String(p.n + 1);
    t.innerHTML = `<b>${p.n}</b><span>${p.start}–${p.end}</span>`;
    grid.appendChild(t);

    for (let d = 1; d <= 7; d++) {
      const c = document.createElement('div');
      c.className = 'g-cell' + (unitStart(p.n) ? ' unit-start' : '') + (d > 5 ? ' weekend' : '');
      c.style.gridColumn = String(d + 1);
      c.style.gridRow = String(p.n + 1);
      c.dataset.day = String(d);
      c.dataset.period = String(p.n);
      grid.appendChild(c);
    }
  });

  // 同一格可能有多门不同周次的课（例如周五 3-5 节前中后段各一门），
  // 按格子分组后纵向排列，避免几门课完全叠在一起。
  const groups = new Map();
  for (const course of state.courses) {
    if (course.status === 'dropped' || course.status === 'missed') continue;
    for (const slot of course.slots || []) {
      const key = `${slot.day}-${slot.from}-${slot.to}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push({ course, slot });
    }
  }

  const makeBlock = ({ course, slot }) => {
    const block = document.createElement('div');
    const cls = course.status === 'confirmed' ? 'confirmed' : 'pending';
    const short = slot.to === slot.from ? ' short' : '';
    block.className = `course ${cls}${short}`;
    block.style.setProperty('--c', colorFor(course.name));
    const weeks = weeksLabel(slot.weeks);
    const location = slot.location || course.location || '';
    const badge = STATUS_BADGE[course.status] || '';
    block.innerHTML = `
      <span class="badge">${badge}</span>
      <span class="name">${esc(course.name)}</span>
      <span class="meta weeks">${esc(weeks)}</span>
      <span class="meta">${esc(course.teacher || '')}</span>
      <span class="meta loc">${esc(location)}</span>`;
    block.title = `${course.name}\n${weeks}\n${course.teacher || ''}\n${location}\n${course.type || ''}`;
    block.addEventListener('click', () => openCourseModal(course));
    return block;
  };

  for (const entries of groups.values()) {
    const first = entries[0].slot;
    if (entries.length === 1) {
      const block = makeBlock(entries[0]);
      block.style.gridColumn = String(first.day + 1);
      block.style.gridRowStart = String(Math.max(1, first.from) + 1);
      block.style.gridRowEnd = String(Math.min(maxPeriod(), first.to) + 2);
      grid.appendChild(block);
      continue;
    }
    const stack = document.createElement('div');
    stack.className = 'course-stack';
    stack.style.gridColumn = String(first.day + 1);
    stack.style.gridRowStart = String(Math.max(1, first.from) + 1);
    stack.style.gridRowEnd = String(Math.min(maxPeriod(), first.to) + 2);
    for (const entry of entries) {
      const block = makeBlock(entry);
      const clash = entries.some((other) => other !== entry
        && (entry.slot.weeks || []).some((w) => (other.slot.weeks || []).includes(w)));
      if (clash) {
        block.classList.add('conflict');
        block.title += '\n⚠ 周次有重叠，这几门课会冲突';
      }
      stack.appendChild(block);
    }
    grid.appendChild(stack);
  }
}

/* ---------------- 空白格拖拽选课 ---------------- */

const drag = { active: false, startDay: 0, startPeriod: 0, rect: null };

function cellAt(x, y) {
  const el = document.elementFromPoint(x, y);
  return el && el.closest ? el.closest('.g-cell') : null;
}

function paintSelection(rect) {
  $$('#grid .g-cell.selecting').forEach((c) => c.classList.remove('selecting'));
  if (!rect) return;
  $$('#grid .g-cell').forEach((c) => {
    const d = Number(c.dataset.day);
    const p = Number(c.dataset.period);
    if (d >= rect.d1 && d <= rect.d2 && p >= rect.p1 && p <= rect.p2) {
      c.classList.add('selecting');
    }
  });
}

function startDrag(cell) {
  drag.active = true;
  drag.startDay = Number(cell.dataset.day);
  drag.startPeriod = Number(cell.dataset.period);
  drag.rect = { d1: drag.startDay, d2: drag.startDay, p1: drag.startPeriod, p2: drag.startPeriod };
  $('#grid').classList.add('dragging');
  paintSelection(drag.rect);
}

function moveDrag(cell) {
  if (!drag.active || !cell || !cell.dataset.day) return;
  const d = Number(cell.dataset.day);
  const p = Number(cell.dataset.period);
  const rect = {
    d1: Math.min(drag.startDay, d), d2: Math.max(drag.startDay, d),
    p1: Math.min(drag.startPeriod, p), p2: Math.max(drag.startPeriod, p),
  };
  const old = drag.rect;
  if (old && rect.d1 === old.d1 && rect.d2 === old.d2 && rect.p1 === old.p1 && rect.p2 === old.p2) return;
  drag.rect = rect;
  paintSelection(rect);
}

function endDrag() {
  if (!drag.active) return;
  drag.active = false;
  $('#grid').classList.remove('dragging');
  const rect = drag.rect;
  drag.rect = null;
  paintSelection(null);
  if (!rect) return;
  const slots = [];
  for (let d = rect.d1; d <= rect.d2; d++) slots.push({ day: d, from: rect.p1, to: rect.p2 });
  // 空白格点一下或拖一段，直接带着时间段打开「添加课程」
  openCourseModal(null, slots);
}

function attachGridDrag() {
  const grid = $('#grid');
  grid.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    const cell = e.target.closest && e.target.closest('.g-cell');
    if (!cell) return;
    e.preventDefault();
    startDrag(cell);
  });
  window.addEventListener('pointermove', (e) => {
    if (!drag.active) return;
    moveDrag(cellAt(e.clientX, e.clientY));
  });
  window.addEventListener('pointerup', () => { if (drag.active) endDrag(); });
  window.addEventListener('pointercancel', () => {
    drag.active = false;
    drag.rect = null;
    $('#grid').classList.remove('dragging');
    paintSelection(null);
  });
}

function weeksLabel(weeks) {
  if (!weeks || !weeks.length) return '全学期';
  const sorted = [...new Set(weeks)].sort((a, b) => a - b);
  if (sorted.length >= 3 && sorted.every((w, i) => i === 0 || w - sorted[i - 1] === 2)) {
    return `${sorted[0]}-${sorted[sorted.length - 1]}周(${sorted[0] % 2 ? '单' : '双'})`;
  }
  const ranges = [];
  let a = sorted[0], b = sorted[0];
  for (const w of sorted.slice(1)) {
    if (w === b + 1) { b = w; continue; }
    ranges.push(a === b ? String(a) : `${a}-${b}`);
    a = b = w;
  }
  ranges.push(a === b ? String(a) : `${a}-${b}`);
  return `${ranges.join(',')}周`;
}

function slotSummary(slot) {
  const days = state.days || [];
  return `${days[slot.day - 1] || ''} ${slot.from}-${slot.to}节 · ${weeksLabel(slot.weeks)}`;
}

function locationSummary(c) {
  const groups = new Map();
  for (const slot of c.slots || []) {
    const loc = (slot.location || '').trim();
    if (!loc) continue;
    if (!groups.has(loc)) groups.set(loc, new Set());
    for (const w of slot.weeks || []) groups.get(loc).add(w);
  }
  if (!groups.size) return esc(c.location || '—');
  return Array.from(groups.entries())
    .map(([loc, weeks]) => `${esc(loc)}<span class="muted">（${esc(weeksLabel([...weeks].sort((a, b) => a - b)))}）</span>`)
    .join('<br>');
}

function renderList() {
  const body = $('#courseBody');
  body.innerHTML = '';
  const courses = state.courses || [];
  const counts = { confirmed: 0, pending: 0, missed: 0, dropped: 0 };
  for (const c of courses) {
    if (counts[c.status] != null) counts[c.status] += 1;
  }
  $('#courseCount').textContent = `共 ${courses.length} 门（已选中 ${counts.confirmed}`
    + ` · 待选 ${counts.pending} · 未选中 ${counts.missed} · 已退课 ${counts.dropped}）`;

  if (!courses.length) {
    body.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center;padding:26px">
      还没有课程。点右上角「导入选课」或「添加课程」。</td></tr>`;
    return;
  }

  for (const c of courses) {
    const tr = document.createElement('tr');
    const slots = (c.slots || []).map(slotSummary).join('<br>') || '<span class="muted">未设置时间</span>';
    tr.innerHTML = `
      <td><strong>${esc(c.name)}</strong><div class="muted" style="font-size:12px">${esc(c.code || '')} ${esc(c.type || '')}</div></td>
      <td>${esc(c.teacher || '—')}</td>
      <td>${slots}</td>
      <td>${locationSummary(c)}</td>
      <td>${esc(c.credit || '—')}</td>
      <td><span class="tag ${c.status}" data-id="${c.id}" data-role="status">${STATUS_TEXT[c.status] || c.status}</span></td>
      <td><div class="row-actions">
        <button class="link-btn" data-edit="${c.id}">编辑</button>
        <button class="link-btn danger" data-del="${c.id}">删除</button>
      </div></td>`;
    body.appendChild(tr);
  }

  body.querySelectorAll('[data-edit]').forEach((b) =>
    b.addEventListener('click', () => openCourseModal(state.courses.find((c) => c.id === b.dataset.edit))));
  body.querySelectorAll('[data-del]').forEach((b) =>
    b.addEventListener('click', () => deleteCourse(b.dataset.del)));
  body.querySelectorAll('[data-role="status"]').forEach((t) =>
    t.addEventListener('click', () => cycleStatus(t.dataset.id)));
}

async function cycleStatus(id) {
  const course = state.courses.find((c) => c.id === id);
  if (!course) return;
  const order = ['pending', 'confirmed', 'missed', 'dropped'];
  const next = order[(order.indexOf(course.status) + 1) % order.length];
  if (next === 'confirmed') {
    const other = confirmedInSameModule(course);
    if (other && !confirm(`跨学科发展模块只能选一门。\n已经选中「${other.name}」，`
      + `仍要把「${course.name}」也标成已选中吗？`)) return;
  }
  course.status = next;
  try {
    await api(`/api/courses/${id}`, { method: 'PUT', body: JSON.stringify({ status: next }) });
    render();
  } catch (e) { toast(e.message, true); }
}

/* ---------------- 课程编辑 ---------------- */

function addSlotRow(day = 1, from = 1, to = 2) {
  const wrap = $('#slots');
  const row = document.createElement('div');
  row.className = 'slot-row';
  row.innerHTML = `
    <select data-f="day">${(state.days || []).map((d, i) =>
      `<option value="${i + 1}" ${i + 1 === day ? 'selected' : ''}>${d}</option>`).join('')}</select>
    <select data-f="from">${(state.periods || []).map((p) =>
      `<option value="${p.n}" ${p.n === from ? 'selected' : ''}>第${p.n}节</option>`).join('')}</select>
    <select data-f="to">${(state.periods || []).map((p) =>
      `<option value="${p.n}" ${p.n === to ? 'selected' : ''}>第${p.n}节</option>`).join('')}</select>
    <button class="icon-btn" title="删除">×</button>`;
  row.querySelector('button').addEventListener('click', () => row.remove());
  wrap.appendChild(row);
}

function openCourseModal(course, prefillSlots) {
  editingId = course ? course.id : null;
  $('#courseModalTitle').textContent = course ? '编辑课程' : '添加课程';
  $('#btnDeleteCourse').hidden = !course;
  $('#f_name').value = course?.name || '';
  $('#f_code').value = course?.code || '';
  $('#f_teacher').value = course?.teacher || '';
  $('#f_location').value = course?.location || '';
  $('#f_credit').value = course?.credit || '';
  $('#f_type').value = course?.type || '';
  $('#f_status').value = course?.status || 'pending';
  $('#f_weeksText').value = course?.weeksText || '';
  $('#f_note').value = course?.note || '';
  $('#slots').innerHTML = '';
  let slots = course?.slots?.length ? course.slots : null;
  if (!slots && prefillSlots?.length) slots = prefillSlots;
  if (!slots) slots = [{ day: 1, from: 1, to: 2 }];
  slots.forEach((s) => addSlotRow(s.day, s.from, s.to));
  $('#modalCourse').hidden = false;
  $('#f_name').focus();
}

function collectCourse() {
  const slots = $$('#slots .slot-row').map((row) => ({
    day: Number(row.querySelector('[data-f="day"]').value),
    from: Number(row.querySelector('[data-f="from"]').value),
    to: Number(row.querySelector('[data-f="to"]').value),
  })).filter((s) => s.day && s.from && s.to);
  return {
    name: $('#f_name').value.trim(),
    code: $('#f_code').value.trim(),
    teacher: $('#f_teacher').value.trim(),
    location: $('#f_location').value.trim(),
    credit: $('#f_credit').value.trim(),
    type: $('#f_type').value.trim(),
    status: $('#f_status').value,
    weeksText: $('#f_weeksText').value.trim(),
    note: $('#f_note').value.trim(),
    slots,
  };
}

async function saveCourse() {
  const payload = collectCourse();
  if (!payload.name) { toast('请填写课程名称', true); return; }
  if (payload.status === 'confirmed') {
    const other = confirmedInSameModule({ ...payload, id: editingId || '' });
    if (other && !confirm(`跨学科发展模块只能选一门。\n已经选中「${other.name}」，`
      + `仍要把「${payload.name}」也标成已选中吗？`)) return;
  }
  try {
    if (editingId) {
      await api(`/api/courses/${editingId}`, { method: 'PUT', body: JSON.stringify(payload) });
      toast('已保存');
    } else {
      await api('/api/courses', { method: 'POST', body: JSON.stringify(payload) });
      toast('已添加');
    }
    $('#modalCourse').hidden = true;
    await loadState();
  } catch (e) { toast(e.message, true); }
}

async function deleteCourse(id) {
  const c = state.courses.find((x) => x.id === id);
  if (!c || !confirm(`删除「${c.name}」？`)) return;
  try {
    await api(`/api/courses/${id}`, { method: 'DELETE' });
    $('#modalCourse').hidden = true;
    toast('已删除');
    await loadState();
  } catch (e) { toast(e.message, true); }
}

/* ---------------- 导入 ---------------- */

function setTab(name) {
  $$('.tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === name));
  $$('.tab-panel').forEach((p) => { p.hidden = p.dataset.panel !== name; });
}

let importTerm = null;

function showPreview(courses, term, expected, fetchedCount) {
  importTerm = term || null;
  importPreview = courses.map((c) => ({ ...c, _checked: true }));
  const box = $('#preview');
  const list = $('#previewList');
  box.hidden = false;
  const recognized = Number.isFinite(fetchedCount) && fetchedCount > 0 ? fetchedCount : courses.length;
  const partial = recognized > courses.length;
  const pending = courses.filter((c) => c.status === 'pending').length;
  const bits = [`识别到 ${recognized} 门课程`];
  if (partial) bits.push(`其中 ${courses.length} 门是新增`);
  if (term && term.name) bits.unshift(term.name);
  bits.push(pending ? `${pending} 门${partial ? '新增课程' : ''}未确认（抽签/待定）` : '均为已选中');
  const noSlot = courses.filter((c) => !(c.slots || []).length).length;
  if (noSlot) bits.push(`${noSlot} 门${partial ? '新增课程' : ''}还没有上课时间`);
  $('#previewCount').textContent = bits.join(' · ');
  const missingHint = $('#previewMissingHint');
  const expectedCount = expected && Number(expected.count) > 0 ? Number(expected.count) : 0;
  if (expectedCount > recognized) {
    missingHint.hidden = false;
    missingHint.innerHTML = `教务统计本学期已选 <strong>${expectedCount}</strong> 门 /
      ${esc(expected.credits || 0)} 学分，这次识别到 <strong>${recognized}</strong> 门。
      还差 ${expectedCount - recognized} 门：可能在其他选课范围、还没排课，或是线上/指定课程，
      导入后可在课程列表里手动补。`;
  } else {
    missingHint.hidden = true;
  }
  const hint = $('#previewTermHint');
  const current = state.semester || {};
  const nameDiff = !!(term && term.name && current.name && term.name !== current.name);
  const startDiff = !!(term && term.start && current.start && term.start !== current.start);
  const diff = nameDiff || startDiff;
  hint.hidden = !diff;
  if (diff) {
    const startText = term.start
      ? `第 1 周周一应为 <strong>${esc(term.start)}</strong>`
      : '请填入该学期第 1 周周一';
    hint.innerHTML = nameDiff
      ? `导入的是 <strong>${esc(term.name)}</strong>，当前课表学期是
        <strong>${esc(current.name)}</strong>。${startText}，否则导出的 ICS 日期会不对。
        <button class="btn small" id="btnPreviewFixTerm">去修改</button>`
      : `当前学期的第 1 周周一是 <strong>${esc(current.start)}</strong>，
        教务按校历应为 <strong>${esc(term.start)}</strong>，导入时会自动更正。
        <button class="btn small" id="btnPreviewFixTerm">手动修改</button>`;
    $('#btnPreviewFixTerm').addEventListener('click', () => {
      $('#s_name').value = term.name || current.name || '';
      if (term.start) $('#s_start').value = term.start;
      $('#modalSemester').hidden = false;
    });
  }
  list.innerHTML = '';
  importPreview.forEach((c, i) => {
    const item = document.createElement('label');
    item.className = 'preview-item';
    const slotText = (c.slots || []).map(slotSummary).join('；') || '未识别到上课时间（选课阶段正常，导入后可在课程列表里补时间）';
    const badge = c._existingId ? '<span class="tag confirmed">补充时间</span>' : '';
    item.innerHTML = `
      <input type="checkbox" checked data-i="${i}">
      <div class="pi-main">
        <div><strong>${esc(c.name)}</strong> ${c.code ? `<span class="muted">${esc(c.code)}</span>` : ''} ${badge}</div>
        <div class="pi-sub">${esc(c.teacher || '')} ${c.location ? '· ' + esc(c.location) : ''}</div>
        <div class="${(c.slots || []).length ? 'pi-sub' : 'pi-warn'}">${esc(slotText)}</div>
      </div>`;
    list.appendChild(item);
  });
  list.querySelectorAll('input[type="checkbox"]').forEach((cb) =>
    cb.addEventListener('change', () => { importPreview[Number(cb.dataset.i)]._checked = cb.checked; }));
}

async function doParse() {
  const text = $('#importText').value.trim();
  if (!text) { toast('先粘贴表格或网页源码', true); return; }
  try {
    hideError();
    const data = await api('/api/import', { method: 'POST', body: JSON.stringify({ text, save: false }) });
    if (!data.courses.length) { showError('没有识别到新课程（可能已存在于列表）。'); return; }
    showPreview(data.courses);
  } catch (e) { showError(e.message); }
}

async function doFetch() {
  const cookie = $('#importCookie').value.trim();
  const url = $('#importUrl').value.trim();
  if (!cookie) { toast('请填写 cookie', true); return; }
  const btn = $('#btnFetch');
  if (btn.disabled) return;
  const label = btn.textContent;
  try {
    hideError();
    btn.disabled = true;
    btn.textContent = '抓取中…';
    const data = await api('/api/fetch', { method: 'POST', body: JSON.stringify({ cookie, url, save: false }) });
    if (!data.courses.length) { showError('页面打开了，但没识别到课程。请改用「粘贴表格」方式。'); return; }
    showPreview(data.courses, data.term, data.expected, data.fetched);
    toast(`抓到 ${data.courses.length} 门课程`);
    revealPreview();
  } catch (e) {
    showError(e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

async function doImportSelected() {
  const picked = importPreview.filter((c) => c._checked);
  if (!picked.length) { toast('没有勾选课程', true); return; }
  try {
    for (const c of picked) {
      const body = { ...c };
      const existingId = body._existingId;
      delete body._existingId;
      if (existingId) {
        await api(`/api/courses/${existingId}`, { method: 'PUT', body: JSON.stringify(body) });
      } else {
        await api('/api/courses', { method: 'POST', body: JSON.stringify(body) });
      }
    }
    let switched = '';
    const current = state.semester || {};
    const nameDiff = !!(importTerm && importTerm.name && importTerm.name !== current.name);
    const startDiff = !!(importTerm && importTerm.start && importTerm.start !== current.start);
    if (nameDiff || startDiff) {
      const patch = {
        name: nameDiff ? importTerm.name : (current.name || importTerm.name || ''),
        weeks: current.weeks || 18,
      };
      if (importTerm.start) {
        patch.start = importTerm.start;
        patch.note = `开学日期 ${importTerm.start}（按校历/教务）`;
      } else {
        patch.note = '该学期开学日期未知，请在「学期设置」里改成第 1 周周一';
      }
      await api('/api/semester', { method: 'POST', body: JSON.stringify(patch) });
      switched = nameDiff
        ? `，学期切换为 ${importTerm.name}`
        : `，开学日期更正为 ${importTerm.start}`;
    }
    toast(`已导入 ${picked.length} 门课程${switched}`);
    $('#modalImport').hidden = true;
    $('#preview').hidden = true;
    await loadState();
  } catch (e) { toast(e.message, true); }
}

function showError(msg) { const el = $('#importError'); el.hidden = false; el.textContent = msg; }
function hideError() { $('#importError').hidden = true; }

/* ---------------- 备份 / 恢复 ---------------- */

let backupData = null;

async function pickBackupFile() {
  const file = $('#backupFile').files && $('#backupFile').files[0];
  backupData = null;
  $('#btnRestore').disabled = true;
  $('#backupState').textContent = '';
  if (!file) return;
  try {
    if (file.size > 5 * 1024 * 1024) throw new Error('文件太大，不像是课表备份');
    const data = JSON.parse(await file.text());
    if (!data || !Array.isArray(data.courses)) throw new Error('不是课表备份文件');
    backupData = data;
    const term = (data.semester && data.semester.name) || '未写学期';
    const when = data.exportedAt ? `（导出于 ${data.exportedAt}）` : '';
    $('#backupState').textContent = `已读取：${term}，${data.courses.length} 门课程${when}`;
    $('#btnRestore').disabled = false;
  } catch (e) {
    toast(`读取失败：${e.message}`, true);
  }
}

async function restoreBackup() {
  if (!backupData) { toast('先选择备份文件', true); return; }
  const mode = $('#backupMode').value;
  if (mode === 'replace' && !confirm('替换会清空当前所有课程，确定用备份完全覆盖？')) return;
  const btn = $('#btnRestore');
  try {
    btn.disabled = true;
    btn.textContent = '导入中…';
    const r = await api('/api/restore', {
      method: 'POST',
      body: JSON.stringify({ mode, data: backupData }),
    });
    toast(mode === 'replace'
      ? `已恢复 ${r.count} 门课程`
      : `已合并 ${r.count} 门课程，现在共 ${r.total} 门`);
    backupData = null;
    $('#backupFile').value = '';
    $('#backupState').textContent = '';
    $('#modalImport').hidden = true;
    await loadState();
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.textContent = '导入备份';
    btn.disabled = !backupData;
  }
}

/* ---------------- 学期设置 ---------------- */

function openSemesterModal() {
  const s = state.semester || {};
  $('#s_name').value = s.name || '';
  $('#s_start').value = s.start || '';
  $('#s_weeks').value = s.weeks || 18;
  $('#s_note').textContent = s.note || '';
  $('#modalSemester').hidden = false;
}

async function saveSemester() {
  try {
    await api('/api/semester', {
      method: 'POST',
      body: JSON.stringify({
        name: $('#s_name').value.trim(),
        start: $('#s_start').value,
        weeks: Number($('#s_weeks').value) || 18,
      }),
    });
    $('#modalSemester').hidden = true;
    toast('学期已更新');
    await loadState();
  } catch (e) { toast(e.message, true); }
}

function periodsToText(periods) {
  return (periods || [])
    .map((p) => [p.n, p.start, p.end, p.unit || ''].join(' ').trimEnd())
    .join('\n');
}

function parsePeriodsText(text) {
  const lines = String(text || '').split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  if (!lines.length) throw new Error('至少要保留一节上课时间');
  const timeRe = /^([01]\d|2[0-3]):[0-5]\d$/;
  const periods = [];
  for (const line of lines) {
    const parts = line.split(/\s+/);
    if (parts.length < 3) throw new Error(`这一行缺少时间：${line}`);
    const n = Number(parts[0]);
    const start = parts[1];
    const end = parts[2];
    const unit = parts.slice(3).join(' ');
    if (!Number.isInteger(n) || n < 1 || n > 20) throw new Error(`节次不对：${line}`);
    if (!timeRe.test(start) || !timeRe.test(end)) throw new Error(`时间要写成 HH:MM：${line}`);
    periods.push({ n, start, end, unit });
  }
  periods.sort((a, b) => a.n - b.n);
  periods.forEach((p, i) => {
    if (p.n !== i + 1) throw new Error('节次必须从 1 开始连续，不能跳号');
  });
  return periods;
}

function fillSchoolFields(profile) {
  const p = profile || {};
  $('#set_schoolName').value = p.school || '';
  $('#set_campus').value = p.campus || '';
  $('#set_platform').value = p.platform || '';
  $('#set_system').value = p.system || 'qingguo';
  $('#set_loginApp').value = p.loginApp || '喜鹊儿';
  const periods = p.periods || [];
  $('#set_periods').value = periodsToText(periods);
  $('#set_periodCount').textContent = String(periods.length || 0);
}

function updateSchoolHint() {
  const system = $('#set_system').value;
  const el = $('#schoolHint');
  el.textContent = system === 'qingguo'
    ? '自动抓取按青果教务接口工作。平台地址要和浏览器里登录的地址一致；扫码默认使用喜鹊儿 App。'
    : '当前系统只支持粘贴表格、网页源码、备份导入和手工添加；扫码和自动抓取不可用。';
}

function openSettingsModal() {
  const school = state.school || {};
  const presets = state.schoolPresets || [];
  const select = $('#set_schoolPreset');
  select.innerHTML = presets.map((p) =>
    `<option value="${esc(p.id)}">${esc(p.school || p.id)}${p.campus ? ' · ' + esc(p.campus) : ''}</option>`
  ).join('') + '<option value="custom">自定义 / 其他学校</option>';
  select.value = presets.some((p) => p.id === school.id) ? school.id : 'custom';
  fillSchoolFields(school);
  updateSchoolHint();

  const ics = (state.settings && state.settings.ics) || {};
  $('#set_calendarName').value = ics.calendarName || '';
  $('#set_reminderMinutes').value = ics.reminderMinutes == null ? 10 : ics.reminderMinutes;
  $('#set_reminderText').value = ics.reminderText || '';
  $('#set_onlyConfirmed').checked = !!ics.onlyConfirmed;
  $('#modalSettings').hidden = false;
}

async function saveSettings() {
  let periods;
  try {
    periods = parsePeriodsText($('#set_periods').value);
  } catch (e) {
    toast(e.message, true);
    return;
  }
  const preset = $('#set_schoolPreset').value;
  const school = {
    ...(state.school || {}),
    id: preset === 'custom' ? 'custom' : preset,
    school: $('#set_schoolName').value.trim(),
    campus: $('#set_campus').value.trim(),
    platform: $('#set_platform').value.trim(),
    system: $('#set_system').value,
    loginApp: $('#set_loginApp').value.trim() || '喜鹊儿',
    periods,
  };
  if (!school.school) {
    toast('请填写学校名称', true);
    return;
  }
  if (school.system === 'qingguo' && !school.platform) {
    toast('青果教务需要填写平台地址', true);
    return;
  }
  const raw = $('#set_reminderMinutes').value.trim();
  const minutes = raw === '' ? 10 : Number(raw);
  try {
    const data = await api('/api/settings', {
      method: 'POST',
      body: JSON.stringify({
        school,
        ics: {
          calendarName: $('#set_calendarName').value.trim(),
          reminderMinutes: Number.isFinite(minutes) ? minutes : 10,
          reminderText: $('#set_reminderText').value.trim(),
          onlyConfirmed: $('#set_onlyConfirmed').checked,
        },
      }),
    });
    const oldPlatform = (state.school || {}).platform || '';
    const platformChanged = oldPlatform !== (data.settings.school.platform || '');
    state.settings = data.settings;
    state.school = data.settings.school;
    $('#modalSettings').hidden = true;
    await loadState();
    toast(platformChanged ? '设置已保存；平台变了，需要重新登录' : '设置已保存');
  } catch (e) { toast(e.message, true); }
}

/* ---------------- 扫码登录 ---------------- */

let qrTimer = null;

async function refreshLogin() {
  try {
    const d = await api('/api/login?check=1');
    const logged = !!d.loggedIn;
    const qingguo = ((state.school || {}).system || 'qingguo') === 'qingguo';
    $('#loginState').hidden = !logged;
    $('#qrFetchRow').hidden = !logged || !qingguo;
    $('#qrStart').hidden = logged || !qingguo;
    if (logged) $('#loginUser').textContent = d.username || '已登录';
  } catch (_) { /* 忽略 */ }
}

async function genQr() {
  try {
    hideError();
    clearInterval(qrTimer);
    const d = await api('/api/login/qr', { method: 'POST', body: '{}' });
    $('#qrImg').innerHTML = d.svg;
    $('#qrWrap').hidden = false;
    $('#qrState').textContent = '等待扫码…';
    pollQr(d.token);
  } catch (e) { showError(e.message); }
}

function pollQr(token) {
  let tries = 0;
  qrTimer = setInterval(async () => {
    tries += 1;
    if (tries > 120) {
      clearInterval(qrTimer);
      $('#qrState').textContent = '二维码已过期，请重新生成';
      return;
    }
    try {
      const s = await api('/api/login/qr/status?token=' + encodeURIComponent(token));
      if (s.status === 'ok') {
        clearInterval(qrTimer);
        $('#qrState').textContent = '登录成功：' + (s.username || '');
        await refreshLogin();
        toast('已登录，可以抓取我的选课了');
      } else if (s.status === 'error') {
        clearInterval(qrTimer);
        $('#qrState').textContent = s.message || '登录失败，请重新生成二维码';
      } else if (s.status === 'expired') {
        clearInterval(qrTimer);
        $('#qrState').textContent = '二维码已过期，请重新生成';
      } else {
        $('#qrState').textContent = '等待手机确认…';
      }
    } catch (_) { /* 网络抖动，继续轮询 */ }
  }, 2000);
}

function revealPreview() {
  const box = $('#preview');
  requestAnimationFrame(() => {
    box.scrollIntoView({ behavior: 'smooth', block: 'start' });
    box.classList.add('flash');
    setTimeout(() => box.classList.remove('flash'), 1000);
  });
}

async function fetchMine() {
  const btn = $('#btnFetchMine');
  if (btn.disabled) return;
  const label = btn.textContent;
  try {
    hideError();
    btn.disabled = true;
    btn.textContent = '抓取中…';
    const data = await api('/api/fetch', { method: 'POST', body: JSON.stringify({ save: false }) });
    if (!data.courses.length) {
      if (data.already) {
        const expectedCount = Number(data.expected && data.expected.count) || 0;
        const got = Number(data.fetched) || Number(data.already);
        if (expectedCount > got) {
          showError(`课表里已有 ${got} 门，教务统计本学期已选 ${expectedCount} 门，`
            + `还差 ${expectedCount - got} 门。可能在其他选课范围、还没排课，或是线上/指定课程，`
            + '可在课程列表里手动补。');
        } else {
          toast(`抓到 ${data.already} 门课程，课表里都已经有了`);
        }
        return;
      }
      showError('已登录，但没在选课页面识别到课程。可能这门课还没选，或教务还没开放。');
      return;
    }
    showPreview(data.courses, data.term, data.expected, data.fetched);
    toast(`抓到 ${data.fetched || data.courses.length} 门课程`);
    revealPreview();
  } catch (e) {
    showError(e.message);
    if (String(e.message).includes('登录')) refreshLogin();
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

async function logout() {
  try {
    await api('/api/login/logout', { method: 'POST', body: '{}' });
    $('#loginState').hidden = true;
    $('#qrFetchRow').hidden = true;
    $('#qrStart').hidden = false;
    $('#qrWrap').hidden = true;
    toast('已退出登录');
  } catch (e) { toast(e.message, true); }
}

/* ---------------- 工具 ---------------- */

let toastTimer = null;
function exportTimetableImage() {
  if (!state.courses.length) {
    toast('还没有课程，先导入或添加', true);
    return;
  }
  try {
    const canvas = renderTimetableImage(state);
    const name = String((state.semester && state.semester.name) || '课表')
      .replace(/[\\/:*?"<>|]/g, '-');
    canvas.toBlob((blob) => {
      if (!blob) {
        toast('生成图片失败，请重试', true);
        return;
      }
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${name}-课表.png`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
      toast('已生成 16:9 课表图片');
    }, 'image/png');
  } catch (e) {
    toast(e.message || '导出图片失败', true);
  }
}

function toast(msg, isError = false) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast' + (isError ? ' error' : '');
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 2600);
}

/* ---------------- 事件绑定 ---------------- */

document.addEventListener('DOMContentLoaded', () => {
  $('#btnAdd').addEventListener('click', () => openCourseModal(null));
  $('#btnImport').addEventListener('click', () => {
    $('#modalImport').hidden = false;
    setTab(((state.school || {}).system || 'qingguo') === 'qingguo' ? 'qr' : 'paste');
    $('#preview').hidden = true;
    hideError();
    refreshLogin();
  });
  $('#btnBackup').addEventListener('click', () => {
    $('#modalImport').hidden = false;
    setTab('backup');
    $('#preview').hidden = true;
    hideError();
  });
  $('#btnSettings').addEventListener('click', openSettingsModal);
  $('#btnSaveSettings').addEventListener('click', saveSettings);
  $('#set_schoolPreset').addEventListener('change', () => {
    const id = $('#set_schoolPreset').value;
    const preset = (state.schoolPresets || []).find((p) => p.id === id);
    if (preset) fillSchoolFields(preset);
    updateSchoolHint();
  });
  $('#set_system').addEventListener('change', updateSchoolHint);
  $('#set_periods').addEventListener('input', () => {
    const count = $('#set_periods').value.split(/\r?\n/).filter((line) => line.trim()).length;
    $('#set_periodCount').textContent = String(count);
  });
  $('#btnBackupDownload').addEventListener('click', () => { window.location.href = '/api/backup'; });
  $('#backupFile').addEventListener('change', pickBackupFile);
  $('#btnRestore').addEventListener('click', restoreBackup);
  $('#btnImage').addEventListener('click', exportTimetableImage);
  $('#btnExport').addEventListener('click', () => { window.location.href = '/api/export.ics'; });
  $('#semesterInfo').addEventListener('click', openSemesterModal);
  attachGridDrag();

  $('#btnAddSlot').addEventListener('click', () => addSlotRow());
  $('#btnSaveCourse').addEventListener('click', saveCourse);
  $('#btnDeleteCourse').addEventListener('click', () => editingId && deleteCourse(editingId));

  $('#btnGenQr').addEventListener('click', genQr);
  $('#btnFetchMine').addEventListener('click', fetchMine);
  $('#btnLogout').addEventListener('click', logout);

  $$('.tab').forEach((t) => t.addEventListener('click', () => setTab(t.dataset.tab)));
  $('#btnParse').addEventListener('click', doParse);
  $('#btnFetch').addEventListener('click', doFetch);
  $('#btnImportSelected').addEventListener('click', doImportSelected);
  $('#btnSelectAll').addEventListener('click', () => {
    const target = !importPreview.every((c) => c._checked);
    $$('#previewList input[type="checkbox"]').forEach((cb, i) => {
      cb.checked = target;
      importPreview[i]._checked = target;
    });
  });

  $('#btnSaveSemester').addEventListener('click', saveSemester);

  // 关闭弹窗
  document.addEventListener('click', (e) => {
    if (e.target.matches('[data-close]')) {
      const modal = e.target.closest('.modal');
      if (modal && modal.id !== 'modalNotice') modal.hidden = true;
    }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (!$('#modalNotice').hidden) return;  // 首次须知必须读完，不能用 Esc 关闭
      $$('.modal').forEach((m) => { m.hidden = true; });
    }
  });

  initNotice();
  loadState()
    .catch((e) => toast(e.message, true))
    .then(() => {
      if (location.hash === '#settings') openSettingsModal();
    });
});
