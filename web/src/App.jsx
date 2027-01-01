import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import Shell from './components/Shell.jsx';
import { LabelLayer } from './components/labelLayer.js';
import { useScrollFade } from './components/useScrollFade.js';
import { localized, number, t } from './lib/i18n.js';
import { useLanguage } from './lib/useLanguage.js';
import Cloud from './pages/Cloud.jsx';

// The star map (pages/Cloud.jsx). `#basis` shows the base layer instead (every class of styles/base.css, the
// label layer and the scroll fade), so a screenshot shows every control at once.
const SPECIMEN_HASH = '#basis';

const subscribeHash = (cb) => {
  window.addEventListener('hashchange', cb);
  return () => window.removeEventListener('hashchange', cb);
};

export default function App() {
  const hash = useSyncExternalStore(subscribeHash, () => window.location.hash);
  if (hash === SPECIMEN_HASH) return <Specimen />;
  return <Cloud />;
}

// Fixed demo content: names of the length and shape real ones have (long, hyphenated), no real data.
const ROWS = Array.from({ length: 80 }, (_, i) => ({ id: i + 1, count: (i * 7919) % 4000 }));
const LABELS = [
  { key: 'a', label: 'Snow-covered mountain ridges at dawn', count: 1840, at: [0.5, 0.42] },
  { key: 'b', label: 'Beach', count: 920, at: [0.62, 0.6] },
  { key: 'c', label: 'Birthday cakes and candles', count: 310, at: [0.4, 0.66] },
  { key: 'd', label: 'Cats', count: 120, at: [0.52, 0.43] },
];
const specimenDay = localized((l) => new Intl.DateTimeFormat(l, { dateStyle: 'long', timeZone: 'UTC' }));
const GUIDES = [
  { text: '2019', align: 'left', at: [0.36, 0.86] },
  { text: '2024', align: 'right', at: [0.64, 0.86] },
];

// Layout of the specimen only; the controls themselves use the classes of styles/base.css.
const S = {
  search: { padding: 'var(--sp-3)' },
  group: { display: 'grid', gap: 'var(--sp-2)', marginBottom: 'var(--sp-5)', fontSize: 'var(--fs-sm)' },
  row: { display: 'flex', flexWrap: 'wrap', gap: 'var(--sp-3)', marginBottom: 'var(--sp-5)' },
  error: { color: 'var(--c-error)', fontSize: 'var(--fs-xs)' },
  list: { display: 'grid', gap: 'var(--sp-1)', fontSize: 'var(--fs-sm)' },
  item: { display: 'flex', justifyContent: 'space-between', gap: 'var(--sp-4)' },
  notice: { display: 'flex', alignItems: 'baseline', gap: 'var(--sp-4)', padding: 'var(--sp-4) var(--sp-5)', fontSize: 'var(--fs-sm)' },
  detail: { display: 'grid', alignContent: 'start', gap: 'var(--sp-4)', padding: 'var(--sp-6)', overflow: 'auto' },
  detailHead: { display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 'var(--sp-5)' },
};

function Specimen() {
  useLanguage();
  const [detail, setDetail] = useState(false);
  const [toggles, setToggles] = useState({ names: true, counts: false });
  const [pressed, setPressed] = useState('meaning');
  const bodyRef = useRef(null);
  const overlayRef = useRef(null);
  useScrollFade(bodyRef);

  // The label layer on a still scene: fixed anchors, the panels' boxes blocked, as pages/Cloud.jsx blocks them on the
  // canvas.
  useEffect(() => {
    const root = overlayRef.current;
    if (!root) return undefined;
    const layer = new LabelLayer(root);
    layer.setItems(LABELS, GUIDES);
    layer.setCounts(true, null);
    const place = () => {
      const base = root.getBoundingClientRect();
      const box = (r) => ({ x: r.left - base.left, y: r.top - base.top, w: r.width, h: r.height });
      const panels = document.querySelectorAll('.shell .panel, .shell-detail');
      layer.setBlocked([...panels].map((el) => box(el.getBoundingClientRect())));
      const point = ([fx, fy]) => ({ x: fx * base.width, y: fy * base.height, visible: true });
      layer.update({
        width: base.width,
        height: base.height,
        highlighted: null,
        projectAnchors: () => LABELS.map((l) => ({ key: l.key, ...point(l.at) })),
        projectGuideLabels: () => GUIDES.map((g) => point(g.at)),
      });
    };
    place();
    window.addEventListener('resize', place);
    return () => {
      window.removeEventListener('resize', place);
      layer.clear();
    };
  }, [detail]);

  const toggle = (key, label, disabled = false) => (
    <button
      type="button"
      role="switch"
      className="toggle"
      aria-checked={toggles[key] ?? false}
      disabled={disabled}
      onClick={() => setToggles((t) => ({ ...t, [key]: !t[key] }))}
    >
      {label}
      <span className="toggle-track">
        <span className="toggle-knob" />
      </span>
    </button>
  );

  return (
    <Shell
      top={
        <div className="panel" style={S.search}>
          <input className="field" type="search" placeholder={t('specimen.placeholder')} aria-label={t('specimen.search')} />
        </div>
      }
      left={
        <section className="panel" aria-labelledby="specimen-title">
          <div className="panel-head">
            <h1 className="panel-title" id="specimen-title">
              {t('specimen.title')}
            </h1>
            <span className="badge" title={t('specimen.filters')}>
              3
            </span>
          </div>
          <div className="panel-body" ref={bodyRef}>
            <div style={S.group}>
              {toggle('names', t('specimen.names'))}
              {toggle('counts', t('specimen.counts'))}
              {toggle('archive', t('specimen.archive'), true)}
            </div>
            <label style={S.group}>
              <span className="muted">{t('view.form')}</span>
              <select className="select" defaultValue="meaning">
                <option value="meaning">{t('form.meaning')}</option>
                <option value="map">{t('form.map')}</option>
                <option value="calendar">{t('form.calendar')}</option>
                <option value="clusters">{t('specimen.byPerson')}</option>
              </select>
            </label>
            <div style={S.row}>
              {['meaning', 'map', 'calendar'].map((f) => (
                <button key={f} type="button" className="btn" aria-pressed={pressed === f} onClick={() => setPressed(f)}>
                  {t(`form.${f}`)}
                </button>
              ))}
            </div>
            <label style={S.group}>
              <span className="muted">{t('specimen.yearFrom')}</span>
              <input className="field" defaultValue="20x9" aria-invalid="true" aria-describedby="specimen-err" />
              <span style={S.error} id="specimen-err">
                {t('specimen.yearError')}
              </span>
            </label>
            <ul style={S.list}>
              {ROWS.map((r) => (
                <li key={r.id} style={S.item}>
                  <span>{t('value.unnamedConstellation', { id: r.id })}</span>
                  <span className="num muted">{number(r.count)}</span>
                </li>
              ))}
            </ul>
          </div>
          <div className="panel-foot">
            <button type="button" className="btn" onClick={() => setDetail((d) => !d)}>
              {t(detail ? 'specimen.close' : 'specimen.open')}
            </button>
            <button type="button" className="btn" disabled>
              {t('specimen.reset')}
            </button>
          </div>
        </section>
      }
      notice={
        <>
          <p className="panel" style={S.notice}>
            <span className="badge" data-tone="warning">
              {t('specimen.warning')}
            </span>
            {t('specimen.paused')}
          </p>
          <p className="panel" style={S.notice}>
            <span className="badge" data-tone="error">
              {t('cloud.error')}
            </span>
            {t('specimen.failed')}
          </p>
        </>
      }
      right={
        <section className="panel" aria-labelledby="specimen-legend">
          <div className="panel-head">
            <h2 className="panel-title" id="specimen-legend">
              {t('legend.title')}
            </h2>
          </div>
          <ul className="panel-body" style={S.list}>
            {LABELS.map((l) => (
              <li key={l.key} style={S.item}>
                <span>{l.label}</span>
                <span className="num muted">{number(l.count)}</span>
              </li>
            ))}
          </ul>
        </section>
      }
      detail={
        detail && (
          <div style={S.detail}>
            <div style={S.detailHead}>
              <h2 className="panel-title">Snow-covered mountain ridges at dawn</h2>
              <button type="button" className="btn" onClick={() => setDetail(false)}>
                {t('common.close')}
              </button>
            </div>
            <p className="muted num">{specimenDay().format(Date.UTC(2026, 0, 14))}, 09:30</p>
            <p>
              {t('specimen.noCaption')} <a href={SPECIMEN_HASH}>{t('detail.open')}</a>.
            </p>
          </div>
        )
      }
      overlay={<div className="labels" ref={overlayRef} />}
    />
  );
}
