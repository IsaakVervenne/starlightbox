// "Sources": the source manager in the settings window (components/Settings.jsx). Here a person chooses which photos
// Starlightbox leaves out: folders (Immich's paths, as a tree with counts), albums, people, periods and types. The
// rules live on the server (api.md §13, docs/specs/sources.md); lib/sources.js holds the pure parts.
//
// The window mounts the block while it is open, so each opening reads the rules and the choices again (another tab or
// a build may have changed them). It keeps the changes as a draft and saves them
// with "Save" (unlike the start values, a save changes what the star map shows, so it is one deliberate step). After
// a save the page asks which stars of the snapshot on screen the rules hide and hides them at once (pages/Cloud.jsx);
// their places stay empty until the next build lays the map out without them.
//
// Folder paths, album and person names come from the API for this browser only. Nothing here logs them.
//
// Props:
//   hidden   { state, count } | null: what /api/hidden said for the snapshot on screen (the page's)
//   onSaved  (saved) => void: the rules were saved; the page asks for the hidden stars again
//   onDraft  (dirty) => void: whether there are changes that are not saved (a stable function); false when it unmounts
import { useEffect, useId, useMemo, useState } from 'react';
import { locale, number, t } from '../lib/i18n.js';
import {
  TYPES,
  cleanRules,
  coveringFolder,
  emptyRules,
  folderTree,
  hiddenText,
  loadSources,
  openAtStart,
  ruleCount,
  sameRules,
  saveSources,
  stateText,
  toggled,
  unseenRules,
  validPeriod,
  withFolder,
} from '../lib/sources.js';
import './Sources.css';

/** Above this many people the list gets a search field. */
const FIND_FROM = 12;

function Count({ value }) {
  return <span className="sources-count num">{number(value ?? 0)}</span>;
}

/** One checkbox row: a label, its count (null: none), and a title for a disabled row. */
function Check({ label, count, checked, disabled = false, title, onChange }) {
  return (
    <label className="sources-check" data-disabled={disabled || undefined} title={title}>
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="sources-label">{label}</span>
      {count !== null && <Count value={count} />}
    </label>
  );
}

/** One row for all the saved rules of a kind that no list shows (`unseenRules`); it stays until the save. */
function Unseen({ kind, rules, draft, onChange }) {
  if (rules.length === 0) return null;
  return (
    <Check
      label={t(`sources.unseen.${kind}`, { n: rules.length })}
      count={null}
      checked={rules.some((r) => draft.includes(r))}
      onChange={(on) => onChange(rules.reduce((list, r) => toggled(list, r, on), draft))}
    />
  );
}

/** A folder and, when open, its subfolders. A folder under an excluded one shows as excluded and cannot change. */
function FolderNode({ node, folders, open, onOpen, onToggle, depth }) {
  const covering = coveringFolder(node.path, folders);
  const own = covering === node.path;
  const isOpen = open.has(node.path);
  const hasChildren = node.children.length > 0;
  return (
    <li className="sources-node" style={{ '--depth': depth }}>
      <div className="sources-node-row">
        {hasChildren ? (
          <button
            type="button"
            className="btn btn-icon sources-twist"
            aria-expanded={isOpen}
            aria-label={t(isOpen ? 'sources.collapse' : 'sources.expand', { name: node.name })}
            onClick={() => onOpen(node.path, !isOpen)}
          >
            <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" focusable="false">
              <path d={isOpen ? 'M4 6l4 4 4-4' : 'M6 4l4 4-4 4'} stroke="currentColor" strokeWidth="1.6" fill="none" />
            </svg>
          </button>
        ) : (
          <span className="sources-twist-space" />
        )}
        <Check
          label={node.name}
          count={node.count}
          checked={covering !== null}
          disabled={covering !== null && !own}
          title={covering !== null && !own ? t('sources.coveredBy') : node.path}
          onChange={(on) => onToggle(node.path, on)}
        />
      </div>
      {hasChildren && isOpen && (
        <ul className="sources-tree">
          {node.children.map((child) => (
            <FolderNode key={child.path} node={child} folders={folders} open={open} onOpen={onOpen} onToggle={onToggle} depth={depth + 1} />
          ))}
        </ul>
      )}
    </li>
  );
}

function Section({ id, title, count, children }) {
  return (
    <section className="sources-section" aria-labelledby={id}>
      <h4 className="sources-title" id={id}>
        {title}
        {count > 0 && <span className="badge sources-badge">{count}</span>}
      </h4>
      {children}
    </section>
  );
}

export default function Sources({ hidden, onSaved, onDraft }) {
  const uid = useId();
  const [loaded, setLoaded] = useState({ status: 'loading' });
  const [draft, setDraft] = useState(emptyRules);
  const [openFolders, setOpenFolders] = useState(() => new Set());
  const [find, setFind] = useState('');
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState(null);
  const [attempt, setAttempt] = useState(0);

  // Read once per mount (each opening of the window) and again after "Try again".
  useEffect(() => {
    let alive = true;
    loadSources()
      .then((body) => {
        if (!alive) return;
        setLoaded({ status: 'ready', body });
        setDraft(body.exclude);
        setOpenFolders(openAtStart(folderTree(body.choices.folders), body.exclude?.folders));
      })
      .catch((err) => {
        if (!alive) return;
        console.warn('sources:', err?.code ?? err);
        setLoaded({ status: 'error', error: err });
      });
    return () => {
      alive = false;
    };
  }, [attempt]);

  const body = loaded.status === 'ready' ? loaded.body : null;
  const choices = body?.choices ?? null;
  const tree = useMemo(() => folderTree(choices?.folders), [choices]);
  const people = useMemo(() => {
    const all = choices?.people ?? [];
    const q = find.trim().toLocaleLowerCase(locale());
    return q ? all.filter((p) => p.name.toLocaleLowerCase(locale()).includes(q) || draft.people.includes(p.key)) : all;
  }, [choices, find, draft.people]);

  const dirty = body !== null && !sameRules(draft, body.exclude);
  useEffect(() => {
    onDraft?.(dirty);
    return () => onDraft?.(false);
  }, [dirty, onDraft]);

  if (loaded.status === 'loading') {
    return (
      <p className="settings-hint" role="status">
        {t('sources.loading')}
      </p>
    );
  }
  if (loaded.status === 'error') {
    return (
      <div className="sources-error" role="alert">
        <p>{loaded.error?.message ?? String(loaded.error)}</p>
        <button
          type="button"
          className="btn"
          onClick={() => {
            setLoaded({ status: 'loading' });
            setAttempt((a) => a + 1);
          }}
        >
          {t('sources.retry')}
        </button>
      </div>
    );
  }

  const periodsOk = draft.periods.every(validPeriod);
  const change = (patch) => {
    setDraft((d) => ({ ...d, ...patch }));
    setMessage(null);
  };
  const onOpenFolder = (path, on) =>
    setOpenFolders((s) => {
      const next = new Set(s);
      if (on) next.add(path);
      else next.delete(path);
      return next;
    });
  const save = async () => {
    setSaving(true);
    setMessage(null);
    try {
      const saved = await saveSources(body.revision, draft);
      setLoaded({ status: 'ready', body: { ...body, ...saved } });
      setDraft(saved.exclude);
      setMessage({ tone: 'ok' });
      onSaved?.(saved);
    } catch (err) {
      console.warn('sources:', err?.code ?? err);
      setMessage({ tone: 'error', error: err });
    } finally {
      setSaving(false);
    }
  };

  const dates = choices.dates ?? {};
  const unseen = unseenRules(body.exclude, choices);
  const said = message && (message.tone === 'ok' ? t('sources.saved') : (message.error?.message ?? String(message.error)));
  const status = [stateText(body.state, ruleCount(body.exclude)), hiddenText(hidden)].filter(Boolean).join(' ');

  return (
    <div className="sources">
      <p className="settings-hint">{t('sources.intro')}</p>
      <div className="sources-grid">
        <Section id={`${uid}-folders`} title={t('sources.folders')} count={draft.folders.length}>
          {tree.length === 0 ? (
            <p className="settings-hint">{t('sources.noFolders')}</p>
          ) : (
            <ul className="sources-tree sources-scroll" aria-labelledby={`${uid}-folders`}>
              {tree.map((node) => (
                <FolderNode
                  key={node.path}
                  node={node}
                  folders={draft.folders}
                  open={openFolders}
                  onOpen={onOpenFolder}
                  onToggle={(path, on) => change({ folders: withFolder(draft.folders, path, on) })}
                  depth={0}
                />
              ))}
            </ul>
          )}
          {choices.foldersTruncated && <p className="settings-hint">{t('sources.foldersCut')}</p>}
        </Section>

        <Section id={`${uid}-people`} title={t('dim.person')} count={draft.people.length}>
          {(choices.people ?? []).length > FIND_FROM && (
            <input
              type="search"
              className="field sources-find"
              placeholder={t('sources.findPerson')}
              aria-label={t('sources.findPerson')}
              value={find}
              onChange={(e) => setFind(e.target.value)}
            />
          )}
          {(choices.people ?? []).length === 0 ? (
            <p className="settings-hint">{t('sources.noPeople')}</p>
          ) : (
            <div className="sources-list sources-scroll">
              {people.map((p) => (
                <Check
                  key={p.key}
                  label={p.name}
                  count={p.count}
                  checked={draft.people.includes(p.key)}
                  onChange={(on) => change({ people: toggled(draft.people, p.key, on) })}
                />
              ))}
            </div>
          )}
          <Unseen kind="people" rules={unseen.people} draft={draft.people} onChange={(list) => change({ people: list })} />
        </Section>

        <div className="sources-column">
          <Section id={`${uid}-types`} title={t('sources.types')} count={draft.types.length}>
            <div className="sources-list">
              {TYPES.map((type) => (
                <Check
                  key={type.key}
                  label={type.label}
                  count={choices.types?.[type.key]}
                  checked={draft.types.includes(type.key)}
                  onChange={(on) => change({ types: toggled(draft.types, type.key, on) })}
                />
              ))}
            </div>
          </Section>

          <Section id={`${uid}-periods`} title={t('sources.periods')} count={draft.periods.length}>
            {dates.first && dates.last && <p className="settings-hint">{t('sources.range', { first: dates.first, last: dates.last })}</p>}
            {draft.periods.length === 0 && <p className="settings-hint">{t('sources.noPeriods')}</p>}
            {draft.periods.map((p, k) => {
              const set = (patch) => change({ periods: draft.periods.map((q, j) => (j === k ? { ...q, ...patch } : q)) });
              return (
                // A period has no id: its place in the list is its identity while it is edited.
                <div className="sources-period" key={k} data-invalid={validPeriod(p) ? undefined : ''}>
                  <label className="sources-date">
                    <span>{t('sources.from')}</span>
                    <input type="date" className="field" value={p.from} min={dates.first ?? undefined} max={dates.last ?? undefined} onChange={(e) => set({ from: e.target.value })} />
                  </label>
                  <label className="sources-date">
                    <span>{t('sources.to')}</span>
                    <input type="date" className="field" value={p.to} min={dates.first ?? undefined} max={dates.last ?? undefined} onChange={(e) => set({ to: e.target.value })} />
                  </label>
                  <button
                    type="button"
                    className="btn btn-icon"
                    aria-label={t('sources.removePeriod')}
                    title={t('sources.removePeriod')}
                    onClick={() => change({ periods: draft.periods.filter((_, j) => j !== k) })}
                  >
                    <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" focusable="false">
                      <path d="M3 3l10 10M13 3L3 13" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
                    </svg>
                  </button>
                </div>
              );
            })}
            {!periodsOk && <p className="sources-warn">{t('sources.badPeriod')}</p>}
            <button
              type="button"
              className="btn sources-add"
              onClick={() => change({ periods: [...draft.periods, { from: dates.last ?? '', to: dates.last ?? '' }] })}
            >
              {t('sources.addPeriod')}
            </button>
          </Section>

          <Section id={`${uid}-albums`} title={t('sources.albums')} count={draft.albums.length}>
            {choices.albums === null ? (
              <p className="settings-hint">{t('sources.noAlbumGrant')}</p>
            ) : choices.albums.length === 0 ? (
              <p className="settings-hint">{t('sources.noAlbums')}</p>
            ) : (
              <div className="sources-list sources-scroll">
                {choices.albums.map((a) => (
                  <Check
                    key={a.id}
                    label={a.name}
                    count={a.count}
                    checked={draft.albums.includes(a.id)}
                    onChange={(on) => change({ albums: toggled(draft.albums, a.id, on) })}
                  />
                ))}
              </div>
            )}
            <Unseen kind="albums" rules={unseen.albums} draft={draft.albums} onChange={(list) => change({ albums: list })} />
          </Section>
        </div>
      </div>

      <div className="sources-foot">
        {/* A damaged file can be saved as it is shown (an earlier copy, or nothing left out): that writes a good one again. */}
        <button
          type="button"
          className="btn btn-primary sources-save"
          disabled={(!dirty && body.state !== 'corrupt' && body.state !== 'restored') || !periodsOk || saving}
          onClick={save}
        >
          {t(saving ? 'sources.saving' : 'sources.save')}
        </button>
        <button type="button" className="btn" disabled={!dirty || saving} onClick={() => change(cleanRules(body.exclude))}>
          {t('sources.undo')}
        </button>
        <p className="sources-status" role="status" data-tone={message?.tone}>
          {said ?? (dirty ? t('sources.unsaved') : status)}
          {message?.tone === 'ok' && status ? ` ${status}` : ''}
        </p>
      </div>
    </div>
  );
}
