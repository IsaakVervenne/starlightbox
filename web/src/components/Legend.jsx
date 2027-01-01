// The legend, in the shell's `right` slot (pages/Cloud.jsx).
// Each row shows the colour, name and count of one value. A click hides a value (again: shows it); Shift-click shows only that
// value (again: shows everything); "Show all" resets. With around a hundred constellations (never folded into "Other",
// contracts.md §4) the rows scroll inside the column and a search field filters them. Muted values (the "nothing"
// values, "Other", a muted constellation) are faint and last, also after a search (contracts.md §10 point 1).
//
// The "People" section filters on one person. `person` is multi-valued (contracts.md §4): a photo matches when any
// of its people is that person, not only its primary person. "Unnamed person" (any unnamed person) and "Nobody
// recognized" are choices too.
//
// What is shown goes to the page as one mask (onMask). The pure part is lib/legendFilter.js.
//
// Two blocks fold in to their heads on their own: the values (search field and rows) and "People". What is
// folded comes from the page (lib/settings.js keeps it), so a reload keeps it. A folded block stays in the DOM
// (hidden), so its search text and its scroll fade survive. The legend's own filter keeps working while folded.
//
// Props (pages/Cloud.jsx gives them):
//   snapshot  { version, immich, manifest, n, sections, indexOfId(uuid) }: the loaded snapshot (snapshot.js)
//   fold      the primary axis' FoldSummary (contracts.md §7). Colours: cloudState.js foldPalette(fold).
//   onMask    (mask: Uint8Array | null) => void: 1 = shown, length n; null shows all.
//   folded    { legend: boolean, people: boolean }: which blocks are folded in; both open when left out.
//   onFold    (block: 'legend' | 'people', folded: boolean) => void; without it there are no fold buttons.
//
// The page drops its mask when the fold's axis or the form's minCount changes, and does not tell the legend. So the
// legend keeps its choice per fold (the axis and its set of values) and hands its mask over
// again after every new fold; the same bytes go as the same array, which the page's reducer ignores (no re-render, no
// camera move). A new axis or a new set of values starts with nothing hidden.
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { foldPalette } from '../lib/cloudState.js';
import { dimension, valueLabel } from '../lib/contracts.js';
import { number, t } from '../lib/i18n.js';
import {
  countsPerValue,
  isOnly,
  legendMask,
  legendRows,
  matches,
  onlyThis,
  personMask,
  personOptions,
  sameMask,
  toggleHidden,
  unnamedFlags,
} from '../lib/legendFilter.js';
import { cssColor } from '../lib/palette.js';
import { Icon } from './Icon.jsx';
import './Legend.css';
import { CollapseButton } from './Panel.jsx';
import { useScrollFade } from './useScrollFade.js';

const OPEN = Object.freeze({ legend: false, people: false });

const NOTHING = new Set();
const NO_DICTIONARY = [];
const NO_PEOPLE = { offsets: new Uint32Array(1), indices: new Uint16Array(0) };

/** The fold a choice belongs to: its axis and its set of values (their order follows the counts, so it is left out). */
const foldKey = (fold) => `${fold.dim}\u0000${[...fold.values].sort().join('\u0000')}`;

/**
 * @param {{ snapshot: object, fold: import('../lib/contracts.js').FoldSummary | null,
 *   onMask: (mask: Uint8Array | null) => void, folded?: { legend: boolean, people: boolean },
 *   onFold?: (block: 'legend' | 'people', folded: boolean) => void }} props
 */
export default function Legend({ snapshot, fold, onMask, folded = OPEN, onFold }) {
  const [pick, setPick] = useState({ key: '', hidden: NOTHING });
  const [personPick, setPersonPick] = useState({ version: null, id: null });
  const [query, setQuery] = useState('');
  const [personQuery, setPersonQuery] = useState('');
  const list = useRef(null);
  const personList = useRef(null);
  const sent = useRef(null);
  const ids = useId();

  const key = fold ? foldKey(fold) : '';
  const hidden = pick.key === key ? pick.hidden : NOTHING;
  const version = snapshot ? snapshot.version : null;
  const person = personPick.version === version ? personPick.id : null;

  const dictionary = snapshot?.manifest?.dictionaries?.people ?? NO_DICTIONARY;
  const people = snapshot?.sections?.people ?? NO_PEOPLE;
  const unnamed = useMemo(() => unnamedFlags(dictionary), [dictionary]);

  // ---- The mask: computed after every change of the fold or the choice, handed over when it means something. ----
  useEffect(() => {
    if (!fold) return;
    const m = legendMask({ fold, hidden, person, people, unnamed });
    if (m === null) {
      if (sent.current !== null) {
        sent.current = null;
        onMask(null);
      }
      return;
    }
    // Again also when the bytes did not change: the page may have dropped the mask (see the top of this file).
    const out = sameMask(m, sent.current) ? sent.current : m;
    sent.current = out;
    onMask(out);
  }, [fold, hidden, person, people, unnamed, onMask]);

  // ---- What the rows show. The names follow the language: a change lays out again (pages/Cloud.jsx), so `fold` is
  // new. ----
  const palette = useMemo(() => (fold ? foldPalette(fold) : []), [fold]);
  const personKeep = useMemo(
    () => (fold && person !== null ? personMask(people, fold.valueIndex.length, person, unnamed) : null),
    [fold, people, person, unnamed],
  );
  const counts = useMemo(() => (fold ? (personKeep ? countsPerValue(fold, personKeep) : fold.counts) : []), [fold, personKeep]);
  const rows = useMemo(
    () => (fold ? legendRows(fold, { labelOf: (v) => valueLabel(fold.dim, v), query }) : []),
    [fold, query],
  );
  const options = useMemo(
    () => (fold && dictionary.length > 0 ? personOptions(dictionary, people, fold.valueIndex, person) : []),
    [fold, dictionary, people, person],
  );
  const shownOptions = useMemo(() => options.filter((o) => matches(o.label, personQuery)), [options, personQuery]);
  useScrollFade(list, 'y', rows.length);
  useScrollFade(personList, 'y', shownOptions.length);

  if (!fold) return null;

  const title = dimension(fold.dim)?.label ?? t('legend.title');
  const filtered = hidden.size > 0 || person !== null;
  const hasPeople = options.length > 0;
  // Folded in as a whole: the page then gives the right column's room back to the cloud (pages/Cloud.jsx measure).
  const allFolded = folded.legend && (folded.people || !hasPeople);
  const hide = (v) => setPick({ key, hidden: toggleHidden(hidden, v) });
  const only = (v) => setPick({ key, hidden: onlyThis(fold.values, hidden, v) });
  const pickPerson = (id) => setPersonPick({ version, id });
  const reset = () => {
    setPick({ key, hidden: NOTHING });
    setPersonPick({ version, id: null });
  };

  return (
    <section className="panel legend" aria-labelledby={`${ids}-title`} data-collapsed={allFolded ? '' : undefined}>
      <div className="panel-head">
        <h2 className="panel-title" id={`${ids}-title`}>
          <Icon name="layers" />{title}
        </h2>
        <div className="legend-head-tools">
          <button type="button" className="btn" onClick={reset} disabled={!filtered}>
            {t('legend.showAll')}
          </button>
          {onFold && (
            <CollapseButton
              folded={folded.legend}
              controls={`${ids}-values ${ids}-rows`}
              foldLabel={t('legend.fold')}
              unfoldLabel={t('legend.unfold')}
              onChange={(v) => onFold('legend', v)}
            />
          )}
        </div>
      </div>
      <div className="legend-tools" id={`${ids}-values`} hidden={folded.legend}>
        <Icon name="search" size={15} />
        <input
          className="field"
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={t('legend.search')}
          aria-label={t('legend.search')}
          aria-describedby={`${ids}-hint`}
          aria-controls={`${ids}-rows`}
        />
        <p className="legend-hint" id={`${ids}-hint`}>
          {t('legend.hintClick')} <span className="legend-nowrap">{t('legend.hintShift')}</span> {t('legend.hintOne')}
        </p>
      </div>
      <ul className="legend-list" id={`${ids}-rows`} ref={list} aria-label={title} hidden={folded.legend}>
        {rows.length === 0 && <li className="legend-empty">{t('legend.noResults')}</li>}
        {rows.map((row) => {
          const off = hidden.has(row.value);
          const count = counts[row.index] ?? 0;
          const solo = hidden.size > 0 && isOnly(fold.values, hidden, row.value);
          return (
            <li key={row.value}>
              <button
                type="button"
                className="legend-row"
                aria-pressed={!off}
                title={t('legend.rowTitle')}
                data-muted={row.muted ? '' : undefined}
                data-off={off ? '' : undefined}
                data-zero={count === 0 ? '' : undefined}
                data-legend-row={row.index}
                onClick={(e) => (e.shiftKey ? only(row.value) : hide(row.value))}
                onKeyDown={(e) => {
                  // Shift+Enter is the keyboard's Shift-click; without preventDefault Enter would also click.
                  if (e.key === 'Enter' && e.shiftKey) {
                    e.preventDefault();
                    only(row.value);
                  }
                }}
              >
                <span className="legend-swatch" style={{ '--swatch': cssColor(palette[row.index] ?? [0, 0, 0]) }} aria-hidden="true" />
                <span className="legend-name">
                  {row.label}
                  {(off || solo) && <span className="sr-only">{` (${t(off ? 'legend.hidden' : 'legend.only')})`}</span>}
                </span>
                <span className="legend-count num">{number(count)}</span>
              </button>
            </li>
          );
        })}
      </ul>
      {hasPeople && (
        <section className="legend-people" aria-labelledby={`${ids}-people`} data-collapsed={folded.people ? '' : undefined}>
          <div className="legend-people-head">
            <h3 className="legend-subtitle icon-label" id={`${ids}-people`}>
              <Icon name="people" />{t('dim.person')}
            </h3>
            {onFold && (
              <CollapseButton
                folded={folded.people}
                controls={`${ids}-people-tools ${ids}-people-list`}
                foldLabel={t('legend.foldPeople')}
                unfoldLabel={t('legend.unfoldPeople')}
                onChange={(v) => onFold('people', v)}
              />
            )}
          </div>
          <div className="legend-tools" id={`${ids}-people-tools`} hidden={folded.people}>
            <Icon name="search" size={15} />
            <input
              className="field"
              type="search"
              value={personQuery}
              onChange={(e) => setPersonQuery(e.target.value)}
              placeholder={t('legend.searchPeople')}
              aria-label={t('legend.searchPeople')}
              aria-controls={`${ids}-people-list`}
            />
          </div>
          <ul
            className="legend-list"
            id={`${ids}-people-list`}
            ref={personList}
            aria-label={t('dim.person')}
            hidden={folded.people}
          >
            <li>
              <button type="button" className="legend-row legend-person" aria-pressed={person === null} onClick={() => pickPerson(null)}>
                <Icon name="check" size={15} />
                <span className="legend-name">{t('legend.everyone')}</span>
              </button>
            </li>
            {shownOptions.length === 0 && <li className="legend-empty">{t('legend.noResults')}</li>}
            {shownOptions.map((o) => (
              <li key={o.id}>
                <button
                  type="button"
                  className="legend-row legend-person"
                  aria-pressed={person === o.id}
                  data-muted={o.named ? undefined : ''}
                  onClick={() => pickPerson(person === o.id ? null : o.id)}
                >
                  <Icon name="check" size={15} />
                  <span className="legend-name">{o.label}</span>
                  <span className="legend-count num">
                    {number(o.count)}
                    <span className="sr-only">{` ${t('legend.photos', { n: o.count })}`}</span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </section>
  );
}
