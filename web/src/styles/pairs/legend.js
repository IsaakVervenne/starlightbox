// Contrast pairs of the legend: every colour pair components/Legend.css puts next to each other, checked by
// styles/tokens.test.js. The legend sits on --c-surface (a translucent panel over the stars); a hovered row is
// --c-surface-hover; the search fields are base.css .field on --c-surface-sunk (their pairs are in base.js).

const TEXT = 4.5; // WCAG 1.4.3, normal text
const UI = 3; // WCAG 1.4.11, the swatch ring and the focus ring

const ROW_SURFACES = ['--c-surface', '--c-surface-hover'];
const on = (fg, bgs, min, what) => bgs.map((bg) => ({ fg, bg, min, what: `${what} on ${bg}` }));

export default [
  // Row text: a value, a faint value (muted, hidden, no photo of the picked person), the count, the hint, "No
  // results".
  ...on('--c-text', ROW_SURFACES, TEXT, 'legend row name'),
  ...on('--c-text-muted', ROW_SURFACES, TEXT, 'faint legend row, count, hint and empty text'),
  // The swatch's ring carries the 3:1 for any data colour inside it (a muted grey is darker than the panel allows).
  ...on('--c-text-muted', ROW_SURFACES, UI, 'legend swatch ring'),
  // A check mark distinguishes the picked person even while hovering another row.
  ...on('--c-accent', ['--c-surface-hover'], TEXT, 'picked name, count and check mark'),
  ...on('--c-focus', ROW_SURFACES, UI, 'focus ring inside a legend row'),
];
