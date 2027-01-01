// The control panel: the form, 2D or 3D, the axes, the order and size of the stars, the archive filter, the foldable
// "View" group (star brightness/size, photo threshold/size, reset, names, lines, turn, zoom speed and bloom) and the
// frame rate. Mounted by pages/Cloud.jsx in the shell's `left` slot. What each control offers is decided in
// lib/panelOptions.js (tested); this file only draws it.
//
// Props:
//   state          the page state (lib/cloudState.js)
//   dispatch       takes only cloudState.js PUBLIC_ACTIONS
//   availableDims  the Dimension objects the axis pickers may offer now (contracts.md §5.2 availableDimensions)
//
// Keyboard: every control is a native <button>, <select>, <summary> or <input type="range">, so Tab reaches it and
// Enter or Space works it; sliders take the arrow keys, Home and End. The forms are also on the keys 1–4
// (pages/Cloud.jsx); each form button shows its key.
//
// The 3D/2D buttons sit in the head, first in the tab order, and keep the `cloud-dims` class: a script that takes
// screenshots clicks the second one, and the first Tab lands on the pressed one.
// After them come "Settings" (opens components/Settings.jsx) and the button that folds the panel in to its
// head; the page keeps whether it is folded (lib/settings.js), so a reload keeps it.
//
// Select, Toggle, RangeField and CollapseButton are exported for the settings window and the legend, so
// every control looks the same wherever it is.
import { useRef, useState } from 'react';
import { APP_NAME, t } from '../lib/i18n.js';
import {
  axisAction,
  axisChoices,
  dimsChoices,
  displayChoices,
  formChoices,
  formHint,
  fpsText,
  namesChoices,
  orderChoices,
  sizeChoices,
  zoomChoices,
} from '../lib/panelOptions.js';
import { useScrollFade } from './useScrollFade.js';
import { Icon, Mark } from './Icon.jsx';
import './Panel.css';

/** A labelled native select over `options` ({ value, label }). */
export function Select({ id, label, value, options, onChange }) {
  return (
    <div className="ctl-field ctl-choice">
      <label className="ctl-label" htmlFor={id}>
        {label}
      </label>
      <select id={id} className="select ctl-select" value={value} onChange={(e) => onChange(e.target.value)}>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </div>
  );
}

/** base.css's switch: a button with role="switch", so Enter and Space flip it. */
export function Toggle({ label, checked, onChange, disabled = false, describedBy }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      className="toggle"
      disabled={disabled}
      aria-describedby={describedBy}
      onClick={() => onChange(!checked)}
    >
      <span>{label}</span>
      <span className="toggle-track" aria-hidden="true">
        <span className="toggle-knob" />
      </span>
    </button>
  );
}

/** A labelled native range input with its live value next to the label. */
export function RangeField({ id, className, label, value, min, max, step, text, onChange }) {
  return (
    <div className={className ? `ctl-field ${className}` : 'ctl-field'}>
      <div className="ctl-range-head">
        <label className="ctl-label" htmlFor={id}>
          {label}
        </label>
        <output className="ctl-value num" htmlFor={id}>
          {text}
        </output>
      </div>
      <input
        id={id}
        className="ctl-range"
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        aria-valuetext={text}
        style={{ '--level': `${((value - min) / (max - min)) * 100}%` }}
        onChange={(e) => onChange(Number(e.target.value))}
      />
    </div>
  );
}

/** A chevron: up folds the block in, down opens it again. */
const ChevronIcon = ({ open }) => (
  <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">
    <path d={open ? 'M3 10l5-5 5 5' : 'M3 6l5 5 5-5'} fill="none" stroke="currentColor" strokeWidth="1.6" />
  </svg>
);

/**
 * The square button that folds a block in to its head and opens it again. `controls` is the id of what it
 * hides; aria-expanded says the state, the label says what a press does.
 */
export function CollapseButton({ folded, controls, foldLabel, unfoldLabel, onChange }) {
  const label = folded ? unfoldLabel : foldLabel;
  return (
    <button
      type="button"
      className="btn btn-icon"
      aria-expanded={!folded}
      aria-controls={controls}
      aria-label={label}
      title={label}
      onClick={() => onChange(!folded)}
    >
      <ChevronIcon open={!folded} />
    </button>
  );
}

/**
 * @param {{ state: object, dispatch: (action: object) => void,
 *   availableDims: import('../lib/contracts.js').Dimension[], folded?: boolean,
 *   onFold?: (folded: boolean) => void, onOpenSettings?: () => void, onFit: () => void, count: number | null }} props
 */
export default function Panel({ state, dispatch, availableDims, folded = false, onFold, onOpenSettings, onFit, count }) {
  const body = useRef(null);
  const [displayOpen, setDisplayOpen] = useState(false);
  const forms = formChoices(state);
  const { buttons: dimsButtons, reason } = dimsChoices(state);
  const axes = axisChoices(state, availableDims);
  const fps = fpsText(state.fps);
  const names = namesChoices(state);
  const zoom = zoomChoices(state);
  const display = displayChoices(state);
  // The body's height changes with the form and when "View" opens or closes.
  useScrollFade(body, 'y', `${state.form}|${axes.length}|${reason}|${names.turn.reason}|${displayOpen}|${folded}`);

  return (
    <section className="panel ctl" aria-labelledby="cloud-title" data-collapsed={folded ? '' : undefined}>
      <div className="panel-head">
        <h1 className="panel-title" id="cloud-title">
          <Mark />
          {APP_NAME}
        </h1>
        <div className="ctl-head-tools">
          <div
            className="ctl-seg cloud-dims"
            role="group"
            aria-label={t('panel.dims')}
            aria-describedby={reason && !folded ? 'ctl-dims-why' : undefined}
          >
            {dimsButtons.map((b) => (
              <button
                key={b.dims}
                type="button"
                className="btn"
                aria-pressed={b.pressed}
                disabled={b.disabled}
                onClick={() => dispatch({ type: 'setDims', dims: b.dims })}
              >
                {b.label}
              </button>
            ))}
          </div>
          {onOpenSettings && (
            <button
              type="button"
              className="btn btn-icon ctl-settings"
              aria-haspopup="dialog"
              aria-label={t('settings.title')}
              title={t('settings.title')}
              onClick={onOpenSettings}
            >
              <Icon name="settings" size={19} />
            </button>
          )}
          {onFold && (
            <CollapseButton
              folded={folded}
              controls="ctl-body"
              foldLabel={t('panel.fold')}
              unfoldLabel={t('panel.unfold')}
              onChange={onFold}
            />
          )}
        </div>
      </div>
      {/* Folded in, the body stays in the DOM (hidden), so "View" keeps its open state and the sliders their focus order. */}
      <div className="panel-body ctl-body" id="ctl-body" ref={body} hidden={folded}>
        {reason && (
          <p className="ctl-note muted" id="ctl-dims-why">
            {reason}
          </p>
        )}
        <div className="ctl-group" role="group" aria-labelledby="ctl-form-label" aria-describedby="ctl-form-hint">
          <span className="sr-only" id="ctl-form-label">
            {t('view.form')}
          </span>
          <div className="ctl-forms">
            {forms.map((f) => (
              <button
                key={f.id}
                type="button"
                className="btn ctl-form"
                aria-pressed={f.pressed}
                aria-keyshortcuts={f.shortcut}
                title={t('panel.shortcut', { key: f.shortcut })}
                onClick={() => dispatch({ type: 'setForm', form: f.id })}
              >
                <Icon name={f.id} />
                <span>{f.label}</span>
                <kbd className="ctl-key" aria-hidden="true">
                  {f.shortcut}
                </kbd>
              </button>
            ))}
          </div>
          <p className="ctl-hint muted" id="ctl-form-hint">
            {formHint(state)}
          </p>
        </div>
        {axes.map((a) => (
          <Select
            key={a.axis}
            id={`ctl-${a.axis}`}
            label={t(a.axis === 'secondary' ? 'panel.subgroup' : state.form === 'clusters' ? 'panel.group' : 'panel.colour')}
            value={a.value}
            options={a.options}
            onChange={(v) => dispatch(axisAction(a.axis, v))}
          />
        ))}
        <Select
          id="ctl-order"
          label={t('view.order')}
          value={state.orderBy}
          options={orderChoices()}
          onChange={(v) => dispatch({ type: 'setOrderBy', orderBy: v })}
        />
        <Select
          id="ctl-size"
          label={t('view.size')}
          value={state.sizeBy}
          options={sizeChoices()}
          onChange={(v) => dispatch({ type: 'setSizeBy', sizeBy: v })}
        />
        <div className="ctl-toggles">
          <Toggle
            label={t('view.archive')}
            checked={state.showArchived}
            onChange={(v) => dispatch({ type: 'setShowArchived', showArchived: v })}
          />
          {/* Foldable "View" group: view tuning sliders, reset, and display switches. */}
          <details className="ctl-display" onToggle={(e) => setDisplayOpen(e.currentTarget.open)}>
            <summary className="ctl-display-head">
              <span className="icon-label"><Icon name="view" />{t('view.title')}</span>
              <ChevronIcon open={displayOpen} />
            </summary>
            <div className="ctl-display-body">
              <RangeField
                id="ctl-brightness"
                label={t('view.brightness')}
                {...display.brightness}
                onChange={(v) => dispatch({ type: 'setBrightness', brightness: v })}
              />
              <RangeField
                id="ctl-star-size"
                label={t('view.starSize')}
                {...display.starSize}
                onChange={(v) => dispatch({ type: 'setStarSize', starSize: v })}
              />
              <RangeField
                id="ctl-photo-show"
                label={t('view.photoShow')}
                {...display.photoShow}
                onChange={(v) => dispatch({ type: 'setPhotoShow', photoShow: v })}
              />
              <RangeField
                id="ctl-photo-size"
                label={t('view.photoSize')}
                {...display.photoSize}
                onChange={(v) => dispatch({ type: 'setPhotoSize', photoSize: v })}
              />
              <button
                type="button"
                className="btn ctl-reset"
                disabled={display.atDefault}
                onClick={() => dispatch({ type: 'resetDisplay' })}
              >
                {t('view.reset')}
              </button>
              <div className="ctl-display-more">
                {/* How many cloud names show: the view follows while the slider moves. */}
                <RangeField
                  id="ctl-names"
                  className="ctl-names"
                  label={t('view.names')}
                  value={names.level}
                  min={0}
                  max={names.max}
                  step={1}
                  text={names.text}
                  onChange={(v) => dispatch({ type: 'setNames', names: v })}
                />
                <Toggle
                  label={t('view.lines')}
                  checked={names.lines.checked}
                  disabled={names.lines.disabled}
                  onChange={(v) => dispatch({ type: 'setLines', lines: v })}
                />
                <Toggle
                  label={t('view.turn')}
                  checked={names.turn.checked}
                  disabled={names.turn.disabled}
                  describedBy={names.turn.reason ? 'ctl-turn-why' : undefined}
                  onChange={(v) => dispatch({ type: 'setTurn', turn: v })}
                />
                {names.turn.reason && (
                  <p className="ctl-note muted" id="ctl-turn-why">
                    {names.turn.reason}
                  </p>
                )}
                {/* How fast the wheel zooms toward the pointer. */}
                <RangeField
                  id="ctl-zoom"
                  className="ctl-zoom"
                  label={t('view.zoom')}
                  value={zoom.level}
                  min={0}
                  max={zoom.max}
                  step={1}
                  text={zoom.text}
                  onChange={(v) => dispatch({ type: 'setZoom', zoom: v })}
                />
                <Toggle label={t('view.bloom')} checked={state.bloom} onChange={(v) => dispatch({ type: 'setBloom', bloom: v })} />
              </div>
            </div>
          </details>
        </div>
      </div>
      {!folded && count !== null && (
        <div className="panel-foot ctl-foot">
          <span className="num">{t('panel.stars', { n: count })}</span>
          <span className="muted num" title={t('panel.fps')} data-fps={fps}>
            {t('panel.fpsValue', { fps: fps ?? '…' })}
          </span>
          <button type="button" className="btn ctl-fit" onClick={onFit} title={t('panel.fitTitle')} aria-keyshortcuts="R">
            <Icon name="fit" size={15} />{t('panel.fit')}<kbd className="ctl-key" aria-hidden="true">R</kbd>
          </button>
        </div>
      )}
    </section>
  );
}
