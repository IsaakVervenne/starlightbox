// Contrast pairs for the *Map* cluster count badges and opened-place bar.
// Checked automatically by web/src/styles/tokens.test.js.
export default [
  { what: 'map cluster badge count on raised surface', fg: '--c-text', bg: '--c-surface-raised', min: 4.5 },
  { what: 'map cluster badge border on page black', fg: '--c-border-strong', bg: '--c-page', min: 3 },
  { what: 'map cluster badge border on raised surface', fg: '--c-border-strong', bg: '--c-surface-raised', min: 3 },
  { what: 'map cluster badge (hovered/hit) text on active fill', fg: '--c-on-text', bg: '--c-on-fill', min: 4.5 },
  { what: 'map opened-place bar text on surface', fg: '--c-text', bg: '--c-surface', min: 4.5 },
  { what: 'map opened-place bar count on surface', fg: '--c-accent', bg: '--c-surface', min: 4.5 },
  { what: 'map opened-place close button border on surface', fg: '--c-border', bg: '--c-surface', min: 3 },
  { what: 'map opened-place close button focus ring on surface', fg: '--c-focus', bg: '--c-surface', min: 3 },
];
