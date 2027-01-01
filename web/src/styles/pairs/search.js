// Contrast pairs of the search box (components/SearchBox.jsx and SearchBox.css), checked by
// styles/tokens.test.js. The search box adds no token: every pair is a use of base tokens, listed here so a later
// change to a token or to the box shows up as a failure of this slice's own pairs.
//
// A pair: { fg, bg, min, max?, what } (see pairs/base.js). The box is a panel on --c-surface (translucent: checked over
// the page black and over a white star); the field's inside is --c-surface-sunk; a hovered button --c-surface-hover.

const TEXT = 4.5; // WCAG 1.4.3, normal text (the box's text is 13 px)
const UI = 3; // WCAG 1.4.11, borders and focus rings

const PANEL = '--c-surface';
const HOVER = '--c-surface-hover';
const SUNK = '--c-surface-sunk';

const pair = (fg, bg, min, what, max) => ({ fg, bg, min, max, what: `search: ${what}` });

export default [
  // Text
  pair('--c-text', SUNK, TEXT, 'the typed query'),
  pair('--c-text-muted', SUNK, TEXT, 'placeholder'),
  pair('--c-text', PANEL, TEXT, '"Search", "Clear", "Try again", the hit count'),
  pair('--c-text', HOVER, TEXT, 'a hovered button'),
  pair('--c-text-muted', PANEL, TEXT, '"Searching…", "Loading model…", the retry countdown'),
  pair('--c-warning', PANEL, TEXT, 'a "not now" message (search_paused, model_*, busy, database_unavailable)'),
  pair('--c-error', PANEL, TEXT, 'an error message'),

  // Controls
  pair('--c-border', PANEL, UI, 'field and button border'),
  pair('--c-border', SUNK, UI, 'field border against its own fill'),
  pair('--c-border-strong', PANEL, UI, 'hovered field border'),
  pair('--c-border-strong', HOVER, UI, 'hovered button border'),
  pair('--c-error', PANEL, UI, 'field border on bad_query'),
  pair('--c-error', SUNK, UI, 'field border on bad_query against its fill'),

  // Focus ring: on the panel strip the offset leaves, and next to the field
  pair('--c-focus', PANEL, UI, 'focus ring'),
  pair('--c-focus', SUNK, UI, 'focus ring next to the field'),

  // "Try again" while it waits for Retry-After: still a control (about 3.5:1), fainter than an enabled one
  pair('--c-text-disabled', PANEL, 3, 'disabled "Try again" text and border', TEXT),
];
