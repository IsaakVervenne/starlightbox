// Calendar: a real calendar, using UTC calendar fields (contracts.md §2) and locale from i18n.js.
// More than MAX_EMPTY_YEARS empty years in a row share one lower, marked row. A row per year (oldest at the top), a cell per
// month, and inside each cell a small month page: a column per week, a row per weekday (Monday at
// the top), so every day has a slot of its own. A day's points share its slot, grouped by the
// primary axis (their colour) and then in `orderBy` order, on a little lattice inside the slot.
// Flat by default. In 3D the years stand on a stair, the oldest at the back and the newest in
// front, so seen side-on the calendar is as deep as half its width; with a single year the months
// make the stair instead (January at the back). Each month box and label sits at its own depth.
//
// The colour legend explains the values, so the anchors carry hideLabel; the guides draw a box per
// month from the first month with data to the last (no empty boxes before or after), the year left
// of each row (the first and last year of a gap row, with a dashed line across it) and the month
// names above the top row (not under the bottom one).
import { localized } from '../i18n.js';
import { R, DEPTH, emptyLayout, foldAxes, groupIndices, guideBuilder, centroidAnchors, fitInside, stairZ } from './common.js';
import { pointOrder } from '../contracts.js';

const LEFT = -0.84 * R; // room on the left for the year labels
const RIGHT = 0.92 * R;
const SPAN_Y = 1.5 * R;
/** A month page: 6 week columns (a month touches at most 6 weeks) × 7 weekday rows. */
export const WEEKS = 6;
export const WEEKDAYS = 7;
const PAD = 0.07; // share of a month cell left empty around its page
const ROW_GAP = 0.1; // share of a year row left between rows
const LIFT = 0.06 * R; // the whole calendar sits a little high
/** How much taller than wide a day slot may be: tall month cells use the height of the view. */
const SLOT_ASPECT = 2.2;

/** More empty years in a row than this become one gap row. */
export const MAX_EMPTY_YEARS = 3;
/** The height of a gap row, as a share of a year row. */
const GAP_HEIGHT = 0.6;
const GAP_DASHES = 60; // dashes across a gap row

/**
 * The rows from the first to the last year with photos, oldest first: a row per year ({ from, to } the same year), also
 * for an empty one, but one row for each run of more than MAX_EMPTY_YEARS empty years ({ from, to, gap: true }).
 * @param {Iterable<number>} years  the years that have photos, in any order
 * @returns {{ from: number, to: number, gap: boolean }[]}
 */
export function yearRows(years) {
  const rows = [];
  let last = null;
  for (const y of [...new Set(years)].sort((a, b) => a - b)) {
    if (last !== null) {
      if (y - last - 1 > MAX_EMPTY_YEARS) rows.push({ from: last + 1, to: y - 1, gap: true });
      else for (let e = last + 1; e < y; e += 1) rows.push({ from: e, to: e, gap: false });
    }
    rows.push({ from: y, to: y, gap: false });
    last = y;
  }
  return rows;
}

/** The month (1..12) of a point. */
const monthOf = (p) => Number(String(p.month).slice(5, 7)) || 1;

/**
 * Where the slot of a day is in its month page: week column 0..5 and weekday row 0..6. The first
 * of the month's weekday follows from the point's own weekday and day (both UTC calendar fields), so
 * no Date arithmetic can slip into another zone.
 */
export function daySlot(p) {
  const day = Math.min(31, Math.max(1, Number(p.dayOfMonth) || 1));
  const wd = ((Number(p.weekday) || 0) % 7 + 7) % 7;
  const firstWd = (((wd - (day - 1)) % 7) + 7) % 7;
  return { week: Math.min(WEEKS - 1, Math.floor((day - 1 + firstWd) / 7)), weekday: wd };
}

const monthName = localized((l) => new Intl.DateTimeFormat(l, { month: 'short', timeZone: 'UTC' }));

/**
 * A month's name in three letters in the current language ('Sep', not the 'Sept' of en-GB; 'mrt'),
 * so the twelve labels line up as a row.
 */
export function monthLabel(month) {
  const name = monthName().format(Date.UTC(2024, month - 1, 15)).replace(/\.$/, '');
  return [...name].slice(0, 3).join('');
}

/** @type {import('../contracts.js').Layout} */
export function calendar(points, opts) {
  const n = points.length;
  if (!n) return emptyLayout(true);
  const { P } = foldAxes(points, opts);
  const seed = opts.seed ?? 1;

  // The years with data, and the first and last month with data, as year × 12 + month.
  const years = new Set();
  let m0 = Infinity;
  let m1 = -Infinity;
  for (const p of points) {
    const y = Number(p.year);
    if (Number.isFinite(y)) {
      years.add(y);
      const ym = y * 12 + monthOf(p);
      m0 = Math.min(m0, ym);
      m1 = Math.max(m1, ym);
    }
  }
  if (!years.size) {
    years.add(2000);
    m0 = 2000 * 12 + 1;
    m1 = 2000 * 12 + 12;
  }
  const yearRow = yearRows(years);
  const nRows = yearRow.length;
  const rowOf = new Map(yearRow.map((r, k) => [r.from, k]));
  const rowOfPoint = (p) => rowOf.get(Number(p.year)) ?? 0;
  // How far down each row starts, in year rows; the stars, the boxes and the labels all read it (cellBox).
  const starts = [0];
  for (const r of yearRow) starts.push(starts[starts.length - 1] + (r.gap ? GAP_HEIGHT : 1));
  const nHigh = starts[nRows];
  const flat = opts.dims !== 3;
  /** The depth of a month cell (year row, month 1..12): the years on a stair, or the months for one year. */
  const zOf = (row, month) => (flat ? 0 : nRows > 1 ? stairZ(row, nRows) : DEPTH * ((month - 1) / 11 - 0.5));

  // Cell geometry: the width is fixed by 12 months; a slot is taller than wide, as tall as the years can be while they
  // fit in SPAN_Y.
  const cw = (RIGHT - LEFT) / 12;
  const slotW = (cw * (1 - 2 * PAD)) / WEEKS;
  const slotH = Math.min(slotW * SLOT_ASPECT, (SPAN_Y / nHigh) * (1 - ROW_GAP) / WEEKDAYS);
  const pageH = slotH * WEEKDAYS;
  const rowH = pageH / (1 - ROW_GAP);
  const top = (rowH * nHigh) / 2 + LIFT;
  /** The month cell of (year row, month 1..12): its box. */
  const cellBox = (row, month) => {
    const x0 = LEFT + (month - 1) * cw;
    const yTop = top - starts[row] * rowH - (rowH - pageH) / 2;
    return { x0, x1: x0 + cw, yTop, yBottom: yTop - pageH };
  };

  // The points of each day, by primary value then order.
  const cmp = pointOrder(opts.orderBy, seed);
  const byDay = new Map();
  for (let k = 0; k < n; k += 1) {
    const p = points[k];
    const key = p.ymd || `${p.year}-${monthOf(p)}-${p.dayOfMonth}`;
    let list = byDay.get(key);
    if (!list) byDay.set(key, (list = []));
    list.push(k);
  }

  const positions = new Float32Array(n * 3);
  for (const list of byDay.values()) {
    list.sort((a, b) => P.indexOf(points[a]) - P.indexOf(points[b]) || cmp(points[a], points[b]));
    const p0 = points[list[0]];
    const box = cellBox(rowOfPoint(p0), monthOf(p0));
    const { week, weekday } = daySlot(p0);
    const z = zOf(rowOfPoint(p0), monthOf(p0));
    const sx = box.x0 + cw * PAD + week * slotW;
    const sy = box.yTop - weekday * slotH;
    // A small lattice inside the slot (85 % of it): one point in the middle, more in rows.
    const c = list.length;
    const cols = Math.max(1, Math.ceil(Math.sqrt((c * slotW) / slotH)));
    const rows = Math.ceil(c / cols);
    list.forEach((k, s) => {
      const col = s % cols;
      const row = Math.floor(s / cols);
      positions[k * 3] = sx + slotW * (0.075 + (0.85 * (col + 0.5)) / cols);
      positions[k * 3 + 1] = sy - slotH * (0.075 + (0.85 * (row + 0.5)) / rows);
      positions[k * 3 + 2] = z;
    });
  }

  const anchors = centroidAnchors(P, groupIndices(points, P, opts.orderBy, seed), positions).map((a) => ({
    ...a,
    hideLabel: true,
  }));

  // A box per month, the year left of each row, the month names above the top row.
  const gb = guideBuilder();
  /** The label left of row r, at height y. */
  const rowLabel = (r, text, y) => {
    // In 3D the year ends just left of its row (align 'right'), so once the camera turns the label
    // layer flips it away from the row (scene.js projectAnchors `flip`); centred on its spot, seen
    // side-on it lay over its own year's dots. 2D keeps the centred label.
    if (flat) gb.label(text, [LEFT - 0.05 * R, y, 0]);
    else gb.label(text, [LEFT - 0.02 * R, y, zOf(r, 1)], 'right');
  };
  for (let r = 0; r < nRows; r += 1) {
    const { from, to, gap } = yearRow[r];
    if (gap) {
      const y = top - (starts[r] + GAP_HEIGHT / 2) * rowH;
      const dash = (RIGHT - LEFT) / GAP_DASHES;
      for (let k = 0; k < GAP_DASHES; k += 1) gb.line([LEFT + (k + 0.25) * dash, y, zOf(r, 1)], [LEFT + (k + 0.75) * dash, y, zOf(r, 1)]);
      rowLabel(r, `${from}–${to}`, y);
      continue;
    }
    for (let m = 1; m <= 12; m += 1) {
      const ym = from * 12 + m;
      if (ym < m0 || ym > m1) continue;
      const b = cellBox(r, m);
      const x0 = b.x0 + cw * PAD * 0.5;
      const x1 = b.x1 - cw * PAD * 0.5;
      const yt = b.yTop + slotH * 0.25;
      const yb = b.yBottom - slotH * 0.25;
      const z = zOf(r, m);
      gb.polyline([
        [x0, yt, z],
        [x1, yt, z],
        [x1, yb, z],
        [x0, yb, z],
        [x0, yt, z],
      ]);
    }
    const b = cellBox(r, 1);
    rowLabel(r, String(from), (b.yTop + b.yBottom) / 2);
  }
  const labelY = cellBox(0, 1).yTop + slotH * 0.25 + 0.045 * R;
  for (let m = 1; m <= 12; m += 1) gb.label(monthLabel(m), [LEFT + (m - 0.5) * cw, labelY, zOf(0, m)]);
  return fitInside({ positions, anchors, guides: gb.done() });
}
