'use strict';

/*
 * 生成一张 16:9 的课表图片（1920×1080，2 倍像素密度）。
 *
 * 样式和网页端课表保持一致：
 * - 左侧节次/时间列，顶部星期表头，完整网格线；
 * - 课程块用课程色描边 + 10% 浅色填充，不显示“已选/待选”状态；
 * - 未选中、已退课不显示；
 * - 同一时段不同周次的课在格子里纵向排开，和网页的 .course-stack 一致。
 */
function renderTimetableImage(data, options) {
  const opts = options || {};
  const W = opts.width || 1920;
  const H = opts.height || 1080;
  const SCALE = opts.scale || 2;

  const canvas = document.createElement('canvas');
  canvas.width = W * SCALE;
  canvas.height = H * SCALE;
  const ctx = canvas.getContext('2d');
  ctx.scale(SCALE, SCALE);
  ctx.textBaseline = 'middle';

  const FONT = '"WenQuanYi Zen Hei", "Noto Sans CJK SC", "Source Han Sans SC", sans-serif';
  const font = (size, weight) => `${weight || '400'} ${size}px ${FONT}`;

  // 和 static/app.js 的 PALETTE 保持一致
  const PALETTE = ['#2f5bea', '#0f8b8d', '#b45309', '#7c3aed', '#be185d',
    '#0e7490', '#4d7c0f', '#c2410c', '#4338ca', '#047857'];

  const INK = '#1c2230';
  const MUTED = '#6b7280';
  const META = '#4b5563';
  const LINE = '#e5e7eb';
  const LINE_STRONG = '#dfe4ee';
  const HEAD_BG = '#fbfcfe';
  const WEEKEND_BG = '#fcfcfd';
  const CARD_BG = '#ffffff';
  const PAGE_BG = '#f5f6f8';

  const days = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
  const periods = (data.periods && data.periods.length) ? data.periods : [];
  const courses = (data.courses || []).filter(
    (c) => c.status !== 'dropped' && c.status !== 'missed');

  function colorFor(name) {
    let h = 0;
    for (const ch of String(name || '课')) h = (h * 31 + ch.codePointAt(0)) >>> 0;
    return PALETTE[h % PALETTE.length];
  }

  function mixWhite(hex, ratio) {
    const n = parseInt(String(hex).slice(1), 16);
    const r = (n >> 16) & 255;
    const g = (n >> 8) & 255;
    const b = n & 255;
    const mix = (c) => Math.round(c * (1 - ratio) + 255 * ratio);
    return `rgb(${mix(r)},${mix(g)},${mix(b)})`;
  }

  function roundRect(x, y, w, h, r) {
    const rad = Math.max(0, Math.min(r, w / 2, h / 2));
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.arcTo(x + w, y, x + w, y + h, rad);
    ctx.arcTo(x + w, y + h, x, y + h, rad);
    ctx.arcTo(x, y + h, x, y, rad);
    ctx.arcTo(x, y, x + w, y, rad);
    ctx.closePath();
  }

  function ellipsize(text, maxWidth) {
    const str = String(text || '');
    if (ctx.measureText(str).width <= maxWidth) return str;
    const chars = Array.from(str);
    let out = '';
    for (const ch of chars) {
      if (ctx.measureText(out + ch + '…').width > maxWidth) break;
      out += ch;
    }
    return (out || chars[0] || '') + '…';
  }

  function wrapLines(text, maxWidth, maxLines) {
    const chars = Array.from(String(text || '').trim());
    const lines = [];
    let i = 0;
    while (i < chars.length && lines.length < maxLines) {
      let line = '';
      while (i < chars.length) {
        const next = line + chars[i];
        if (line && ctx.measureText(next).width > maxWidth) break;
        line = next;
        i += 1;
      }
      lines.push(line);
    }
    if (i < chars.length && lines.length) {
      lines[lines.length - 1] = ellipsize(
        lines[lines.length - 1] + chars.slice(i).join(''), maxWidth);
    }
    return lines;
  }

  const M = 36;
  const HEAD_H = 64;
  const TIME_W = 96;
  const cardX = M;
  const cardY = M;
  const cardW = W - M * 2;
  const cardH = H - M * 2;
  const gridLeft = cardX + TIME_W;
  const gridTop = cardY + HEAD_H;
  const gridRight = cardX + cardW;
  const gridBottom = cardY + cardH;
  const dayW = (gridRight - gridLeft) / 7;
  const rowH = (gridBottom - gridTop) / Math.max(periods.length, 1);

  // 页面底色 + 白色课表卡片
  ctx.fillStyle = PAGE_BG;
  ctx.fillRect(0, 0, W, H);

  roundRect(cardX, cardY, cardW, cardH, 12);
  ctx.fillStyle = CARD_BG;
  ctx.fill();

  ctx.save();
  roundRect(cardX, cardY, cardW, cardH, 12);
  ctx.clip();

  // 表头、左侧时间列、周末底色
  ctx.fillStyle = HEAD_BG;
  ctx.fillRect(cardX, cardY, cardW, HEAD_H);
  ctx.fillRect(cardX, gridTop, TIME_W, gridBottom - gridTop);

  ctx.fillStyle = WEEKEND_BG;
  ctx.fillRect(gridLeft + dayW * 5, gridTop, dayW * 2, gridBottom - gridTop);

  // 网格线
  function hLine(y, x1, x2, width, color) {
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.beginPath();
    ctx.moveTo(x1, y);
    ctx.lineTo(x2, y);
    ctx.stroke();
  }

  function vLine(x, y1, y2) {
    ctx.strokeStyle = LINE;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x, y1);
    ctx.lineTo(x, y2);
    ctx.stroke();
  }

  // 星期之间的竖线；最右侧用卡片边框
  for (let d = 0; d < 7; d += 1) {
    vLine(gridLeft + d * dayW, gridTop, gridBottom);
  }

  const unitStarts = new Set();
  for (let i = 0; i < periods.length; i += 1) {
    const unit = periods[i].unit || '';
    const prev = i > 0 ? (periods[i - 1].unit || '') : null;
    if (i === 0 || unit !== prev) unitStarts.add(Number(periods[i].n));
  }
  for (let i = 0; i < periods.length; i += 1) {
    const p = periods[i];
    const y = gridTop + i * rowH;
    const strong = unitStarts.has(Number(p.n));
    hLine(y, gridLeft, gridRight, strong ? 2 : 1, strong ? LINE_STRONG : LINE);
    hLine(y, cardX, gridLeft, strong ? 2 : 1, strong ? LINE_STRONG : LINE);
  }
  // 表头底边
  hLine(gridTop, cardX, gridRight, 2, LINE_STRONG);

  // 星期表头
  ctx.textAlign = 'center';
  for (let d = 0; d < 7; d += 1) {
    const cx = gridLeft + d * dayW + dayW / 2;
    const weekend = d >= 5;
    ctx.fillStyle = INK;
    ctx.font = font(19, '600');
    ctx.fillText(days[d], cx, cardY + HEAD_H / 2 - (weekend ? 7 : 0));
    if (weekend) {
      ctx.fillStyle = MUTED;
      ctx.font = font(12);
      ctx.fillText('周末', cx, cardY + HEAD_H / 2 + 13);
    }
  }

  // 左侧节次 + 时间
  for (const p of periods) {
    const idx = periods.findIndex((x) => Number(x.n) === Number(p.n));
    if (idx < 0) continue;
    const y = gridTop + idx * rowH + rowH / 2;
    ctx.textAlign = 'center';
    ctx.fillStyle = INK;
    ctx.font = font(17, '600');
    ctx.fillText(String(p.n), cardX + TIME_W / 2, y - 9);
    ctx.fillStyle = MUTED;
    ctx.font = font(12.5);
    ctx.fillText(`${p.start}–${p.end}`, cardX + TIME_W / 2, y + 11);
  }

  // 按“星期 + 起止节次”分组；同组不同周次的课纵向排开
  const groups = new Map();
  for (const course of courses) {
    for (const slot of course.slots || []) {
      const day = Number(slot.day);
      const from = Math.max(1, Math.min(periods.length, Number(slot.from)));
      const to = Math.max(from, Math.min(periods.length, Number(slot.to)));
      if (!(day >= 1 && day <= 7) || !periods.length) continue;
      const key = `${day}-${from}-${to}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push({ course, slot, day, from, to });
    }
  }

  function drawCourseBlock(course, slot, x, y, w, h, stacked) {
    if (w <= 4 || h <= 4) return;
    const color = colorFor(course.name);
    const fill = mixWhite(color, 0.9);
    const radius = 8;

    roundRect(x, y, w, h, radius);
    ctx.fillStyle = fill;
    ctx.fill();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.stroke();

    ctx.save();
    roundRect(x, y, w, h, radius);
    ctx.clip();

    const padX = w < 100 ? 6 : 10;
    const padY = 6;

    // 字号随格子大小变化；窄格自动缩小
    const short = stacked || h < 62;
    let nameFont = 16.5;
    if (stacked) nameFont = Math.max(13, Math.min(16.5, h * 0.44));
    else if (h >= 200) nameFont = 23;
    else if (h >= 140) nameFont = 21;
    else if (h >= 90) nameFont = 19;
    if (w < 120) nameFont = Math.min(nameFont, 15.5);
    if (h < 50) nameFont = Math.min(nameFont, 14.5);
    const metaFont = Math.max(11, Math.min(15.5, nameFont * 0.75));
    const nameLH = Math.round(nameFont * 1.25);
    const metaLH = Math.round(metaFont * 1.4);

    const weeks = weekLabel(slot.weeks);
    const teacher = course.teacher || '';
    const location = slot.location || course.location || '';

    const metas = [];
    if (weeks) metas.push(weeks);
    if (!short && h >= 92 && teacher) metas.push(teacher);
    if (!short && h >= 128 && location) metas.push(location);

    const nameMaxW = Math.max(24, w - padX * 2);
    const maxNameLines = Math.max(
      1, Math.min(short ? 2 : 4,
        Math.floor((h - padY * 2 - metas.length * metaLH) / nameLH)));

    ctx.font = font(nameFont, '600');
    const nameLines = wrapLines(course.name, nameMaxW, maxNameLines);

    let cursor = y + padY;
    ctx.textAlign = 'left';
    ctx.fillStyle = INK;
    ctx.font = font(nameFont, '600');
    for (const line of nameLines) {
      ctx.fillText(line, x + padX, cursor + nameLH / 2);
      cursor += nameLH;
    }

    ctx.fillStyle = META;
    ctx.font = font(metaFont);
    for (const text of metas) {
      ctx.fillText(ellipsize(text, w - padX * 2), x + padX, cursor + metaLH / 2);
      cursor += metaLH;
    }

    ctx.restore();
  }

  for (const entries of groups.values()) {
    const { day, from, to } = entries[0];
    const x = gridLeft + (day - 1) * dayW + 4;
    const w = dayW - 8;
    const y = gridTop + (from - 1) * rowH + 4;
    const h = (to - from + 1) * rowH - 8;
    if (entries.length === 1) {
      drawCourseBlock(entries[0].course, entries[0].slot, x, y, w, h, false);
      continue;
    }
    const gap = 4;
    const blockH = (h - gap * (entries.length - 1)) / entries.length;
    entries.forEach((entry, i) => {
      drawCourseBlock(entry.course, entry.slot, x, y + i * (blockH + gap), w, blockH, true);
    });
  }

  ctx.restore();

  // 卡片边框
  roundRect(cardX + 0.5, cardY + 0.5, cardW - 1, cardH - 1, 12);
  ctx.strokeStyle = LINE;
  ctx.lineWidth = 1;
  ctx.stroke();

  return canvas;
}

function weekLabel(weeks) {
  if (!weeks || !weeks.length) return '全学期';
  const sorted = Array.from(new Set(weeks)).sort((a, b) => a - b);
  if (sorted.length >= 3 && sorted.every((w, i) => i === 0 || w - sorted[i - 1] === 2)) {
    return `${sorted[0]}-${sorted[sorted.length - 1]}周(${sorted[0] % 2 ? '单' : '双'})`;
  }
  const ranges = [];
  let a = sorted[0];
  let b = sorted[0];
  for (const w of sorted.slice(1)) {
    if (w === b + 1) { b = w; continue; }
    ranges.push(a === b ? String(a) : `${a}-${b}`);
    a = b = w;
  }
  ranges.push(a === b ? String(a) : `${a}-${b}`);
  return `${ranges.join(',')}周`;
}

window.renderTimetableImage = renderTimetableImage;
