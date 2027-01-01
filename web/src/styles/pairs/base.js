// Contrast pairs of the base layer: every colour pair that styles/base.css, styles/labels.css and
// components/Shell.css put next to each other, checked by styles/tokens.test.js.
//
// A pair: { fg, bg, min, max?, what }. fg and bg name tokens of tokens.css; `min` is the lowest WCAG ratio, `max`
// (optional) the highest, for a colour that must stay faint (disabled). A translucent bg is checked over the page
// black and over a white star, and the lower ratio counts. A later slice adds a file of its own next to this one.

const TEXT = 4.5; // WCAG 1.4.3, normal text
const UI = 3; // WCAG 1.4.11, borders, focus rings, markers

// Every surface text can sit on (the bare canvas is not one: text over the stars sits on a panel).
const SURFACES = ['--c-page', '--c-surface', '--c-surface-raised', '--c-surface-sunk', '--c-surface-hover'];
// Surfaces a control can sit on.
const CONTROL_SURFACES = ['--c-surface', '--c-surface-raised', '--c-surface-hover'];

const on = (fg, bgs, min, what, max) => bgs.map((bg) => ({ fg, bg, min, max, what: `${what} on ${bg}` }));

export default [
  // Text
  ...on('--c-text', SURFACES, TEXT, 'text'),
  ...on('--c-text-muted', SURFACES, TEXT, 'muted text and placeholder'),
  ...on('--c-accent', SURFACES, TEXT, 'link'),
  ...on('--c-error', SURFACES, TEXT, 'error text'),
  ...on('--c-warning', SURFACES, TEXT, 'warning text'),
  { fg: '--c-on-text', bg: '--c-on-fill', min: TEXT, what: 'pressed button and badge text' },
  { fg: '--c-on-text', bg: '--c-error', min: TEXT, what: 'error badge text' },
  { fg: '--c-on-text', bg: '--c-warning', min: TEXT, what: 'warning badge text' },

  ...on('--c-accent', CONTROL_SURFACES, UI, 'icons and slider fill'),
  ...on('--c-on-fill', ['--c-surface-sunk'], UI, 'slider thumb inside its edge'),
  ...on('--c-text-muted', ['--c-label-bg'], TEXT, 'street map attribution'),
  ...on('--c-on-fill', ['--c-divider'], UI, 'loading progress against track'),

  // Labels on the canvas (styles/labels.css)
  { fg: '--c-text', bg: '--c-label-bg', min: TEXT, what: 'cluster label' },
  { fg: '--c-accent', bg: '--c-label-bg', min: TEXT, what: 'count on a cluster label' },
  { fg: '--c-label-guide', bg: '--c-label-bg', min: TEXT, what: 'guide label' },

  // Borders of controls: buttons, toggles on a panel; fields and selects have their sunk fill inside
  ...on('--c-border', [...CONTROL_SURFACES, '--c-surface-sunk'], UI, 'control border'),
  ...on('--c-border-strong', [...CONTROL_SURFACES, '--c-surface-sunk'], UI, 'hovered control border'),
  ...on('--c-error', ['--c-surface', '--c-surface-raised', '--c-surface-sunk'], UI, 'invalid field border'),
  { fg: '--c-text-muted', bg: '--c-surface-sunk', min: UI, what: 'select arrow' },

  // Toggle: the knob against its track, the "on" track against the panel
  ...on('--c-text-muted', CONTROL_SURFACES, UI, 'knob of an off toggle'),
  { fg: '--c-on-text', bg: '--c-on-fill', min: UI, what: 'knob of an on toggle' },
  ...on('--c-on-fill', CONTROL_SURFACES, UI, 'on toggle and pressed button'),

  // Status markers (badges) against the panel they sit on
  ...on('--c-error', CONTROL_SURFACES, UI, 'error marker'),
  ...on('--c-warning', CONTROL_SURFACES, UI, 'warning marker'),

  // Focus ring: against the surface on both sides of it (the offset leaves a strip of it), and against a pressed
  // or on control's fill, in case a component drops the offset.
  ...on('--c-focus', [...SURFACES], UI, 'focus ring'),
  { fg: '--c-focus', bg: '--c-on-fill', min: UI, what: 'focus ring on a pressed or on control' },

  // Disabled: exempt from the ratios, but still recognisable as a control: about 3.5:1, and fainter than enabled.
  ...on('--c-text-disabled', [...CONTROL_SURFACES, '--c-surface-sunk'], 3, 'disabled text and border', TEXT),
];
