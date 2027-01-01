// Contrast pairs of the detail panel: every colour pair components/DetailPanel.css puts next to each
// other, checked by styles/tokens.test.js. The panel fills the opaque detail column (--c-surface-raised); a hovered
// button is --c-surface-hover. The picture's box (--c-surface-sunk) holds no text: only the thumbhash and the preview.

const TEXT = 4.5; // WCAG 1.4.3, normal text
const UI = 3; // WCAG 1.4.11, borders, markers and the focus ring

const BUTTON_SURFACES = ['--c-surface-raised', '--c-surface-hover'];
const on = (fg, bgs, min, what) => bgs.map((bg) => ({ fg, bg, min, what: `${what} on ${bg}` }));

export default [
  // Text on the panel
  { fg: '--c-text', bg: '--c-surface-raised', min: TEXT, what: 'detail title, date, caption, place and people' },
  { fg: '--c-text-muted', bg: '--c-surface-raised', min: TEXT, what: 'detail row labels, "No caption." and the status line' },
  { fg: '--c-error', bg: '--c-surface-raised', min: TEXT, what: 'detail error message next to "Similar photos"' },
  // Buttons: the close button, "Open in Immich" (a link drawn as .btn) and "Similar photos"
  ...on('--c-text', BUTTON_SURFACES, TEXT, 'detail button text'),
  ...on('--c-border', ['--c-surface-raised'], UI, 'detail button border'),
  ...on('--c-border-strong', ['--c-surface-hover', '--c-surface-raised'], UI, 'hovered detail button border'),
  // The focus ring: the offset leaves a strip of the panel between ring and button
  ...on('--c-focus', BUTTON_SURFACES, UI, 'focus ring of a detail button'),
  // Badges: video, favourite, archived, exact copies
  { fg: '--c-on-text', bg: '--c-on-fill', min: TEXT, what: 'detail badge text' },
  { fg: '--c-on-fill', bg: '--c-surface-raised', min: UI, what: 'detail badge against the panel' },
];
