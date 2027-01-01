// Contrast pairs of the control panel (components/Panel.jsx and Panel.css), checked by
// styles/tokens.test.js. The panel adds no token: every pair below is a use of base tokens the panel makes, listed
// here so a later change to a token or to the panel shows up as a failure of this slice's own pairs.
//
// A pair: { fg, bg, min, max?, what } (see pairs/base.js). The panel sits on --c-surface (translucent: checked over the
// page black and over a white star); a hovered button on --c-surface-hover; a select's inside is --c-surface-sunk.

const TEXT = 4.5; // WCAG 1.4.3, normal text (the panel's largest text is 15 px)
const UI = 3; // WCAG 1.4.11, borders, focus rings, the toggle

const PANEL = '--c-surface';
const HOVER = '--c-surface-hover';
const SUNK = '--c-surface-sunk';
const ON = '--c-on-fill';

const pair = (fg, bg, min, what, max) => ({ fg, bg, min, max, what: `panel: ${what}` });

export default [
  // Text
  pair('--c-text', PANEL, TEXT, 'title, form names, toggle labels, frame rate'),
  pair('--c-text', HOVER, TEXT, 'form name on a hovered button'),
  pair('--c-text', SUNK, TEXT, 'the chosen value in a select'),
  pair('--c-text-muted', PANEL, TEXT, 'field labels, form hint, 2D and "Rotate" notes, shortcut key, "Frame rate"'),
  pair('--c-text', PANEL, TEXT, 'the word of the slider "Names" ("Normal") and "View" summary'),
  pair('--c-text', HOVER, TEXT, 'hovered "View" summary'),
  pair('--c-text-muted', HOVER, TEXT, 'shortcut key on a hovered form button, "View" marker'),
  pair('--c-on-text', ON, TEXT, 'name and shortcut key of the pressed form, the pressed 3D/2D button'),

  // Controls: borders, the select arrow, the toggle
  pair('--c-border', PANEL, UI, 'button, select and toggle border'),
  pair('--c-border', SUNK, UI, 'select border against its own fill'),
  pair('--c-border-strong', HOVER, UI, 'hovered button border'),
  pair('--c-border-strong', PANEL, UI, 'hovered select and toggle border'),
  pair('--c-text-muted', SUNK, UI, 'select arrow'),
  pair('--c-text-muted', PANEL, UI, 'knob of an off toggle ("Show archive", "Lines", "Glow")'),
  pair('--c-border', PANEL, UI, 'track of the slider "Names"'),
  pair('--c-border-strong', PANEL, UI, 'hovered track of the slider "Names"'),
  pair(ON, PANEL, UI, 'knob of the slider "Names"'),
  pair(ON, PANEL, UI, 'on toggle and pressed button against the panel'),
  pair('--c-on-text', ON, UI, 'knob of an on toggle'),

  // Focus ring: on the panel strip the offset leaves, and against a pressed form or 3D/2D button
  pair('--c-focus', PANEL, UI, 'focus ring'),
  pair('--c-focus', ON, UI, 'focus ring next to a pressed button'),
  pair('--c-focus', SUNK, UI, 'focus ring next to a select'),

  // Disabled 3D on Map, "Rotate" in 2D, "Lines" on "None": still a control (about 3.5:1), fainter than an enabled one
  pair('--c-text-disabled', PANEL, 3, 'disabled 3D button text and border, disabled toggle', TEXT),
];
