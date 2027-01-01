// Contrast pairs of the settings window (components/Settings.jsx and Settings.css), checked by
// styles/tokens.test.js. The window adds no token: it is opaque --c-surface-raised (like the detail panel) and uses the
// panel's controls, so every pair is a use of base tokens on that surface, listed here so a later change to a token or
// to the window shows up as a failure of this slice's own pairs. The fold buttons of the side blocks sit on
// --c-surface and are the plain .btn of styles/pairs/panel.js and legend.js.
//
// A pair: { fg, bg, min, max?, what } (see pairs/base.js).

const TEXT = 4.5; // WCAG 1.4.3, normal text (the window's text is 12–15 px)
const UI = 3; // WCAG 1.4.11, borders, the slider, the toggle and focus rings

const RAISED = '--c-surface-raised';
const HOVER = '--c-surface-hover';
const SUNK = '--c-surface-sunk';
const ON = '--c-on-fill';

const pair = (fg, bg, min, what, max) => ({ fg, bg, min, max, what: `settings: ${what}` });

export default [
  // Text
  pair('--c-text', RAISED, TEXT, 'title, group titles, form names, toggle labels, slider values'),
  pair('--c-text-muted', RAISED, TEXT, 'intro, field labels, the status line'),
  pair('--c-text', HOVER, TEXT, 'text of a hovered button'),
  pair('--c-text', SUNK, TEXT, 'the chosen value in a select'),
  pair('--c-on-text', ON, TEXT, 'the pressed 3D/2D button'),

  // Controls
  pair('--c-border', RAISED, UI, 'button, select, toggle border and slider track'),
  pair('--c-border-strong', RAISED, UI, 'hovered select, toggle and slider track'),
  pair('--c-border-strong', HOVER, UI, 'hovered button border'),
  pair('--c-text-muted', SUNK, UI, 'select arrow'),
  pair('--c-text-muted', RAISED, UI, 'knob of an off toggle'),
  pair(ON, RAISED, UI, 'slider knob, on toggle and pressed button against the window'),
  pair('--c-on-text', ON, UI, 'knob of an on toggle'),

  // Focus ring
  pair('--c-focus', RAISED, UI, 'focus ring'),
  pair('--c-focus', ON, UI, 'focus ring next to a pressed button'),

  // Disabled 3D for Map, "Lines" when "Names" is "None", "Defaults" with nothing to reset
  pair('--c-text-disabled', RAISED, 3, 'disabled button text and border, disabled toggle', TEXT),
];
