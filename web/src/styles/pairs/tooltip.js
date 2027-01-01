// Contrast pairs of the hover card: every colour pair components/Tooltip.css puts next to each other,
// checked by styles/tokens.test.js. The card is opaque (--c-surface-raised), so no pair depends on the stars under it.
// The picture's box (--c-surface-sunk) holds no text: only the thumbhash, cell or thumbnail.

const TEXT = 4.5; // WCAG 1.4.3, normal text
const UI = 3; // WCAG 1.4.11, markers

export default [
  { fg: '--c-text', bg: '--c-surface-raised', min: TEXT, what: 'tooltip caption, date and people' },
  { fg: '--c-text-muted', bg: '--c-surface-raised', min: TEXT, what: 'tooltip place and "Loading caption…"' },
  { fg: '--c-on-text', bg: '--c-on-fill', min: TEXT, what: 'tooltip badge text (video, favourite, archived, copies)' },
  { fg: '--c-on-fill', bg: '--c-surface-raised', min: UI, what: 'tooltip badge against the card' },
];
