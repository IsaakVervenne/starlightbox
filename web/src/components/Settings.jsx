// The settings window: the values the star map opens with in this browser, and "Defaults" for the built-in
// ones. Opened from "Settings" in the panel's head (components/Panel.jsx); pages/Cloud.jsx owns the settings
// (lib/settings.js) and mounts this once.
//
// What it changes: only the start values. The view on screen stays as it is (the panel changes that), so nothing jumps
// behind the window; "Use current view" copies the view into the start values in one go. Every change is
// saved at once, so Esc, "Close" or a click beside the window never loses one. An address with its own settings (a
// bookmark, a shared link) still wins over these (cloudState.js initialState).
//
// A native <dialog> opened with showModal(): the browser traps the focus inside, makes the rest inert and sends Esc as
// `cancel`. The focus goes back to the button that opened it. The page's own keys (1–4, R, Esc) stay off while it is
// open (pages/Cloud.jsx).
//
// Built to grow: a new group of settings is one more <SettingsGroup> with its own controls, fed from its own section
// of lib/settings.js through `settings` and `onChange`. "Search" is the third: how search hits show, which applies at
// once (also to a search on screen), unlike the start values. "Sources" has its own page: which photos Starlightbox
// leaves out. Its rules live on the server, not in this browser, so it has its own "Save" (components/Sources.jsx); it
// shows only when the API offers it (features.sources).
//
// "Language" changes every text at once; the view on screen stays.
//
// "Status" says how the star map keeps up with Immich (components/Status.jsx). It has nothing to change.
//
// "Sign out" ends the session in this browser (api.md §3.6). It also throws away a draft in "Sources", so with
// one it asks first; when the request fails, the window and the draft stay.
//
// Props:
//   open          boolean
//   onClose       () => void
//   settings      the whole settings object (lib/settings.js cleanSettings)
//   onChange      (section: string, patch: object) => void; the page cleans and saves it (lib/settings.js withSection)
//   onTakeCurrent () => void: the view on screen becomes the start values
//   onReset       () => void: back to the built-in settings, the folded blocks included; the language stays
//   atDefault     boolean: nothing to reset
//   stored        boolean: false when this browser refuses to keep them (private mode, blocked storage)
//   meta          the page state's snapshot meta (cloudState.js peopleMeta): which axes this snapshot offers
//   sources       { hidden, onSaved } when the API has the source manager, else null: Sources.jsx's props
import { useEffect, useRef, useState } from 'react';
import { availableDimensions, axisLabelsFor, FORMS } from '../lib/contracts.js';
import { dimsFor } from '../lib/layouts/index.js';
import { displayChoices, namesChoices, orderChoices, sizeChoices, zoomChoices } from '../lib/panelOptions.js';
import { logout } from '../lib/api.js';
import { AUTO as BROWSER, LANGUAGES, t } from '../lib/i18n.js';
import { DIM_LEVELS, FIT_MODES, MARK_LEVELS } from '../lib/search.js';
import { RangeField, Select, Toggle } from './Panel.jsx';
import { Icon } from './Icon.jsx';
import Sources from './Sources.jsx';
import SourceLinks from './SourceLinks.jsx';
import Status from './Status.jsx';
import './Settings.css';

const AUTO = 'auto';
const NONE = 'none';

const CloseIcon = () => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false">
    <path d="M3 3l10 10M13 3L3 13" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
  </svg>
);

/** A titled group of settings: one column of the window. */
function SettingsGroup({ id, icon, title, children }) {
  return (
    <section className="settings-group" aria-labelledby={id}>
      <h3 className="settings-subtitle icon-label" id={id}>
        <Icon name={icon} size={19} />{title}
      </h3>
      {children}
    </section>
  );
}

/** The axes entry of `start` for one form with `axis` set to `value` (AUTO removes it), empty entries left out. */
function axesWith(axes, formId, axis, value) {
  const entry = { ...(axes[formId] ?? {}) };
  if (value === AUTO) delete entry[axis];
  else entry[axis] = value;
  const out = { ...axes, [formId]: entry };
  if (Object.keys(entry).length === 0) delete out[formId];
  return out;
}

/**
 * How search hits show: each behaviour on its own switch, its strength in a slider under it. The last two
 * switches: hover and click see only the hits, and the hits' photos are larger and in front when zoomed in.
 */
function SearchSettings({ search, onSearch }) {
  return (
    <>
      <p className="settings-hint">{t('settings.searchHint')}</p>
      <Toggle label={t('settings.dim')} checked={search.dim} onChange={(v) => onSearch({ dim: v })} />
      {/* A disabled fieldset disables the slider: its strength means nothing while the switch is off. */}
      <fieldset className="settings-sub" disabled={!search.dim}>
        <RangeField
          id="set-dim"
          label={t('settings.dimLevel')}
          value={search.dimLevel}
          min={0}
          max={DIM_LEVELS.length - 1}
          step={1}
          text={DIM_LEVELS[search.dimLevel].label}
          onChange={(v) => onSearch({ dimLevel: v })}
        />
      </fieldset>
      <Toggle label={t('settings.mark')} checked={search.mark} onChange={(v) => onSearch({ mark: v })} />
      <fieldset className="settings-sub" disabled={!search.mark}>
        <RangeField
          id="set-mark"
          label={t('settings.markLevel')}
          value={search.markLevel}
          min={0}
          max={MARK_LEVELS.length - 1}
          step={1}
          text={MARK_LEVELS[search.markLevel].label}
          onChange={(v) => onSearch({ markLevel: v })}
        />
      </fieldset>
      <Select id="set-fit" label={t('settings.fit')} value={search.fit} options={FIT_MODES} onChange={(v) => onSearch({ fit: v })} />
      <Toggle label={t('settings.step')} checked={search.step} onChange={(v) => onSearch({ step: v })} />
      <Toggle label={t('settings.hitsOnly')} checked={search.hitsOnly} onChange={(v) => onSearch({ hitsOnly: v })} />
      <Toggle label={t('settings.hitPhotos')} checked={search.hitPhotos} onChange={(v) => onSearch({ hitPhotos: v })} />
    </>
  );
}

/** One form's start values: 3D or 2D, and its axes. */
function FormDefaults({ meta, start, onStart }) {
  const options = availableDimensions(meta, { showArchived: start.showArchived }).map((d) => ({ value: d.key, label: d.label }));
  const offered = new Set(options.map((o) => o.value));
  return FORMS.map((f) => {
    const dims = dimsFor(f.id, start.dims[f.id]);
    const labels = axisLabelsFor(f.id, dims);
    const axes = start.axes[f.id] ?? {};
    const primary = offered.has(axes.primary) ? axes.primary : AUTO;
    const secondary = offered.has(axes.secondary) ? axes.secondary : NONE;
    return (
      <div className="settings-form" key={f.id} role="group" aria-labelledby={`set-form-${f.id}`}>
        <div className="settings-form-head">
          <span className="settings-form-name" id={`set-form-${f.id}`}>
            {f.label}
          </span>
          <div className="ctl-seg" role="group" aria-label={t('settings.dims', { form: f.label })}>
            {[3, 2].map((d) => (
              <button
                key={d}
                type="button"
                className="btn"
                aria-pressed={dims === d}
                disabled={!(d === 2 ? f.supports2D : f.supports3D)}
                onClick={() => onStart({ dims: { ...start.dims, [f.id]: d } })}
              >
                {`${d}D`}
              </button>
            ))}
          </div>
        </div>
        <Select
          id={`set-${f.id}-primary`}
          label={labels[0]}
          value={primary}
          options={[{ value: AUTO, label: t('settings.auto') }, ...options]}
          onChange={(v) => onStart({ axes: axesWith(start.axes, f.id, 'primary', v) })}
        />
        {f.axes.includes('secondary') && (
          <Select
            id={`set-${f.id}-secondary`}
            label={labels[1]}
            value={secondary}
            options={[{ value: NONE, label: t('common.none') }, ...options]}
            onChange={(v) => onStart({ axes: axesWith(start.axes, f.id, 'secondary', v) })}
          />
        )}
      </div>
    );
  });
}

const showError = (el) => el?.scrollIntoView({ block: 'nearest' });

/** "Sign out". `hasDraft`: "Sources" holds unsaved changes, so ask before leaving the page. */
function Logout({ hasDraft }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const onLogout = async () => {
    if (hasDraft && !window.confirm(t('settings.logoutDraft'))) return;
    setBusy(true);
    setError(null);
    try {
      await logout(); // the login page loads next: the button stays off until then
    } catch (err) {
      console.warn('logout:', err?.code ?? err);
      setError(err);
      setBusy(false);
    }
  };
  return (
    <>
      <button type="button" className="btn settings-logout" disabled={busy} onClick={onLogout}>
        {t(busy ? 'settings.loggingOut' : 'settings.logout')}
      </button>
      {error && (
        // In a low window the text falls under the fold: bring it into view once.
        <p className="settings-error" role="alert" ref={showError}>
          {t('settings.logoutFailed', { why: error.message ?? String(error) })}
        </p>
      )}
    </>
  );
}

export default function Settings({
  open,
  onClose,
  settings,
  onChange,
  onTakeCurrent,
  onReset,
  atDefault,
  stored,
  meta,
  sources = null,
}) {
  const [showSources, setShowSources] = useState(false);
  const managing = Boolean(sources && showSources);
  const [hasDraft, setHasDraft] = useState(false); // unsaved changes in "Sources" (Sources.jsx keeps the draft itself)
  const ref = useRef(null);
  const opener = useRef(null);
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  }, [onClose]);

  // Open and close the native dialog with the prop; the focus goes back to the button that opened it.
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) {
      opener.current = document.activeElement;
      d.showModal();
    } else if (!open && d.open) {
      d.close();
      const back = opener.current;
      opener.current = null;
      if (back && back.isConnected && typeof back.focus === 'function') back.focus();
    }
  }, [open]);

  // Esc arrives as `cancel`: the page decides (it sets `open` to false), so the prop and the dialog never disagree.
  useEffect(() => {
    const d = ref.current;
    if (!d) return undefined;
    const onCancel = (e) => {
      e.preventDefault();
      close.current();
    };
    d.addEventListener('cancel', onCancel);
    return () => d.removeEventListener('cancel', onCancel);
  }, []);

  const start = settings.start;
  const onStart = (patch) => onChange('start', patch);
  const display = displayChoices(start);
  // "Rotate" is a start value here, for whatever form opens: never disabled (the panel disables it in 2D).
  const names = namesChoices({ ...start, dims: 3 });
  const zoom = zoomChoices(start);

  return (
    <dialog
      ref={ref}
      className="settings"
      onClose={() => setShowSources(false)}
      aria-labelledby="set-title"
      aria-describedby={managing ? undefined : 'set-intro'}
      // A click on the backdrop lands on the dialog itself (the box fills it): it closes like Esc.
      onClick={(e) => e.target === e.currentTarget && onClose()}
    >
      <div className="settings-box">
        <div className="panel-head settings-head">
          <h2 className="panel-title" id="set-title">
            {t('settings.title')}
          </h2>
          {sources && (
            <div className="settings-nav" role="group" aria-label={t('settings.title')}>
              <button type="button" className="btn" aria-pressed={!managing} onClick={() => setShowSources(false)}>
                <Icon name="view" />{t('settings.general')}
              </button>
              <button type="button" className="btn" aria-pressed={managing} onClick={() => setShowSources(true)}>
                <Icon name="sources" />{t('settings.sources')}
              </button>
            </div>
          )}
          <button type="button" className="btn btn-icon settings-close" onClick={onClose} aria-label={t('common.close')} title={t('common.closeHint')}>
            <CloseIcon />
          </button>
        </div>
        <div className="settings-body" hidden={managing}>
          <div className="settings-top">
            <p className="settings-intro" id="set-intro">
              {t('settings.intro')}
            </p>
            {/* On the intro's line: a group of its own would push "Session" out of the window. */}
            <Select
              id="set-language-choice"
              label={t('settings.language')}
              value={settings.general.language}
              options={[
                { value: BROWSER, label: t('settings.languageAuto') },
                // Each language by its own name, so the one who reads only that one finds it.
                ...Object.entries(LANGUAGES).map(([value, { name }]) => ({ value, label: name })),
              ]}
              onChange={(v) => onChange('general', { language: v })}
            />
          </div>
          <div className="settings-columns">
            {/* The shortest column: "Session" fits here without making the window scroll. */}
            <div className="settings-stack">
              <SettingsGroup id="set-forms" icon="layers" title={t('settings.forms')}>
                <Select id="set-form" label={t('view.form')} value={start.form} options={FORMS.map((f) => ({ value: f.id, label: f.label }))} onChange={(v) => onStart({ form: v })} />
                <FormDefaults meta={meta} start={start} onStart={onStart} />
              </SettingsGroup>
              <SettingsGroup id="set-session" icon="people" title={t('settings.session')}>
                {/* Mounted per opening, so an old error does not greet the next one. */}
                {open && <Logout hasDraft={hasDraft} />}
              </SettingsGroup>
              <SettingsGroup id="set-status" icon="photo" title={t('status.title')}>
                {open && <Status />}
              </SettingsGroup>
            </div>
            <SettingsGroup id="set-view" icon="view" title={t('view.title')}>
              <Select id="set-order" label={t('view.order')} value={start.orderBy} options={orderChoices()} onChange={(v) => onStart({ orderBy: v })} />
              <Select id="set-size" label={t('view.size')} value={start.sizeBy} options={sizeChoices()} onChange={(v) => onStart({ sizeBy: v })} />
              <Toggle label={t('view.archive')} checked={start.showArchived} onChange={(v) => onStart({ showArchived: v })} />
              <RangeField
                id="set-brightness"
                label={t('view.brightness')}
                {...display.brightness}
                onChange={(v) => onStart({ brightness: v })}
              />
              <RangeField id="set-star-size" label={t('view.starSize')} {...display.starSize} onChange={(v) => onStart({ starSize: v })} />
              <RangeField id="set-photo-show" label={t('view.photoShow')} {...display.photoShow} onChange={(v) => onStart({ photoShow: v })} />
              <RangeField id="set-photo-size" label={t('view.photoSize')} {...display.photoSize} onChange={(v) => onStart({ photoSize: v })} />
              <RangeField
                id="set-names"
                label={t('view.names')}
                value={names.level}
                min={0}
                max={names.max}
                step={1}
                text={names.text}
                onChange={(v) => onStart({ names: v })}
              />
              <Toggle
                label={t('view.lines')}
                checked={start.lines}
                disabled={names.lines.disabled}
                onChange={(v) => onStart({ lines: v })}
              />
              <Toggle label={t('view.turn')} checked={start.turn} onChange={(v) => onStart({ turn: v })} />
              <RangeField
                id="set-zoom"
                label={t('view.zoom')}
                value={zoom.level}
                min={0}
                max={zoom.max}
                step={1}
                text={zoom.text}
                onChange={(v) => onStart({ zoom: v })}
              />
              <Toggle label={t('view.bloom')} checked={start.bloom} onChange={(v) => onStart({ bloom: v })} />
            </SettingsGroup>
            <div className="settings-stack">
              <SettingsGroup id="set-search" icon="search" title={t('settings.search')}>
                <SearchSettings search={settings.search} onSearch={(patch) => onChange('search', patch)} />
              </SettingsGroup>
              <SettingsGroup id="set-diagnostics" icon="pulse" title={t('settings.diagnostics')}>
                <p className="settings-hint">{t('settings.diagnosticsHint')}</p>
                <Toggle
                  label={t('settings.lagLog')}
                  checked={settings.diagnostics.lagLog}
                  onChange={(v) => onChange('diagnostics', { lagLog: v })}
                />
              </SettingsGroup>
            </div>
          </div>
        </div>
        {/* Keep unsaved source choices while switching pages. Only closing the dialog discards the draft. */}
        {sources && (
          <div className="settings-body" hidden={!managing}>
            {open && <Sources hidden={sources.hidden} onSaved={sources.onSaved} onDraft={setHasDraft} />}
          </div>
        )}
        <div className="panel-foot settings-foot" hidden={managing}>
          <button type="button" className="btn btn-primary" onClick={onTakeCurrent}>
            {t('settings.takeCurrent')}
          </button>
          <button type="button" className="btn settings-reset" onClick={onReset} disabled={atDefault}>
            {t('view.reset')}
          </button>
          <p className="settings-status" role="status">
            {t(stored ? 'settings.stored' : 'settings.notStored')}
          </p>
          <SourceLinks />
        </div>
      </div>
    </dialog>
  );
}
