// The star map: the snapshot's stars in one of the four v1 forms (*Meaning*, *Clusters*, *Calendar*, *Map*), laid out
// by the cloud Worker and drawn by the scene. One scene per mount, the label layer moved from the scene's onFrame, the
// panels' boxes fed to the label layer and the camera's insets, the scene fed in one order (points, anchors, mask,
// targets, crowd), and the keys 1–4 for the forms.
//
// Where the work runs (contracts.md §7): this thread loads the snapshot (it keeps the columns for the
// tooltip and the detail panel) and posts copies of three files to the Worker, which builds the points, lays them out
// and computes the crowd values, the sizes and the fold. Points never cross; the page colours each star from the
// fold's `valueIndex` (cloudState.js foldPalette, the rule the legend reads too).
//
// The page state is one reducer (lib/cloudState.js). The panel, legend, tooltip, detail panel and search box are five
// independent components in the shell's slots with fixed props; they load captions themselves. The URL keeps the
// panel's settings (cloudState.js paramsOf), so a reload keeps the view.
//
// Settings: the values the page opens with and which side blocks are folded in live in lib/settings.js, saved in
// this browser. The page reads them once, before the reducer starts (the URL still wins, cloudState.js initialState),
// writes the URL against them (paramsOf), and saves every change at once. The settings window is
// components/Settings.jsx; a folded block gives its room back to the names and, when a whole column is folded, to the
// camera (measure below). The search settings apply at once: how the scene draws the hits (setEmphasis' look)
// and which of "Show matches", "Previous" and "Next" the search box offers.
//
// Sources: when the API has the source manager (features.sources), the page asks which stars of this
// snapshot the source rules hide (lib/sources.js) and passes them to the Worker alongside showArchived, so Clusters
// and Calendar re-pack right away and hidden stars leave the fold (mask, legend counts, names) and crowd values.
// `withoutHidden` hides them immediately while the new layout is in flight. After a save in the settings window it asks
// again, so a choice shows at once.
import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react';
import DetailPanel from '../components/DetailPanel.jsx';
import FirstMinutes from '../components/FirstMinutes.jsx';
import { Mark } from '../components/Icon.jsx';
import LagMonitor from '../components/LagMonitor.jsx';
import Legend from '../components/Legend.jsx';
import Notice from '../components/Notice.jsx';
import Panel from '../components/Panel.jsx';
import SearchBox from '../components/SearchBox.jsx';
import Settings from '../components/Settings.jsx';
import Shell from '../components/Shell.jsx';
import Tooltip from '../components/Tooltip.jsx';
import { LabelLayer, countsByKey } from '../components/labelLayer.js';
import { MapBadgeLayer, MapOpenedBar } from '../components/MapClusterOverlay.jsx';
import { ApiError, loadFeatures } from '../lib/api.js';
import {
  EMPTY_META,
  brightnessFactor,
  cloudReducer,
  foldPalette,
  initialState,
  isLegendMaskPending,
  paramsOf,
  peopleMeta,
  photoShowFactor,
  photoSizeFactor,
  publicDispatch,
  starSizeFactor,
  startOf,
  syncSceneAction,
  zoomSpeedFor,
} from '../lib/cloudState.js';
import {
  browserStorage,
  hitSceneLook,
  isDefault,
  readSettings,
  resetSettings,
  withBlock,
  withSection,
  writeSettings,
} from '../lib/settings.js';
import { NO_CONSTELLATION, availableDimensions, formForShortcut, setDictionaries } from '../lib/contracts.js';
import { APP_NAME, localized, pickLanguage, setLanguage, t } from '../lib/i18n.js';
import { sameMask } from '../lib/legendFilter.js';
import { colorFor } from '../lib/palette.js';
import { CloudScene, MAP_MIN_DISTANCE, insetsFromRects } from '../lib/scene/scene.js';
import { shownHits } from '../lib/search.js';
import { hiddenMask, loadHidden, shownWithout, withoutHidden } from '../lib/sources.js';
import { SnapshotError, loadSnapshot, uuidAt } from '../lib/snapshot.js';
import { useLanguage } from '../lib/useLanguage.js';
import { createCloudClient } from '../worker/client.js';
import { LEFT_OUT } from '../worker/handler.js';
import './Cloud.css';

const pct = localized((l) => new Intl.NumberFormat(l, { style: 'percent', maximumFractionDigits: 0 }));

// The URL parameters the page owns (cloudState.js initialState/paramsOf); any other parameter is left as it is.
const URL_KEYS = [
  'form',
  'dims',
  'by',
  'then',
  'order',
  'size',
  'archived',
  'bloom',
  'names',
  'lines',
  'turn',
  'zoom',
  'brightness',
  'starSize',
  'photoShow',
  'photoSize',
];
// Written once the settings rest this long: browsers limit history updates (Safari: 100 in 30 s).
const URL_WRITE_MS = 400;
// After the legend hides or shows values, the camera frames what is left a moment later so a run
// of clicks swings the view once.
const REFRAME_MS = 250;
// Wait briefly for the initial Sources hidden-stars bitset before the first layout request.
const HIDDEN_WAIT_MS = 500;

/**
 * The camera reset (key `R`). After a fly-to (search, "Similar photos": scene.fitTo) the scene's framing target
 * is the fly-to's selection, so scene.resetCamera() would frame that selection again. This reset frames every star
 * that is visible now instead (the archive filter and the legend respected). To frame the fly-to selection instead,
 * set RESET_FRAMES to 'target': this is the one place that decides it.
 * @type {'visible' | 'target'}
 */
export const RESET_FRAMES = 'visible';

function resetView(scene) {
  if (RESET_FRAMES === 'visible') scene.fitVisible({ animate: true });
  else scene.resetCamera();
}

// Dev only: `localStorage['constellation:dev-hold'] = 'loading'` keeps the page in its loading state, to
// look at it; a local load is over before a screenshot can be taken. `import.meta.env.DEV` is
// false in `vite build`, which drops this branch.
const holdLoading = () => {
  if (!import.meta.env.DEV) return false;
  try {
    return window.localStorage.getItem('constellation:dev-hold') === 'loading';
  } catch {
    return false;
  }
};

const prefersReducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;

/** The message for a failed load: the reader's or the API's own, else a general one. */
const messageOf = (err) => (err instanceof SnapshotError || err instanceof ApiError ? err.message : t('cloud.unexpected'));

/** Per-star colours from the fold's value index; a star outside the fold (left out of the layout) takes the grey. */
function colorsOf(fold, palette, n) {
  const colors = new Float32Array(n * 3);
  const grey = colorFor(NO_CONSTELLATION, 0, 1, { muted: true });
  for (let i = 0; i < n; i += 1) colors.set(palette[fold.valueIndex[i]] ?? grey, i * 3);
  return colors;
}

/** Whether two position arrays are the same numbers (a new sizeBy lays out again, but nothing moves). */
function samePositions(a, b) {
  if (!a || !b || a.length !== b.length) return false;
  for (let k = 0; k < a.length; k += 1) if (a[k] !== b[k]) return false;
  return true;
}

/** A key that belongs to a control: typing in a field, or Space/Enter on a button, is not a shortcut. */
function inControl(e) {
  const t = e.target;
  if (!t || typeof t.closest !== 'function') return false;
  // A range input (the slider "Names") takes only arrows, Home, End and Page keys: 1–4 and R still work there.
  return Boolean(t.closest('input:not([type="range"]), textarea, select, [contenteditable=""], [contenteditable="true"]'));
}

/** Boxes of `selector` inside the shell, in CSS px of the shell. Empty slots (a stub that renders nothing) count not. */
function boxesOf(shell, selector) {
  const base = shell.getBoundingClientRect();
  return [...shell.querySelectorAll(selector)]
    .filter((el) => el.childElementCount > 0)
    .map((el) => {
      const r = el.getBoundingClientRect();
      return { x: r.left - base.left, y: r.top - base.top, w: r.width, h: r.height };
    });
}

/**
 * The boxes the camera frames beside (scene.js insetsFromRects): the columns and the detail panel. A column whose
 * panels are all folded in (`data-collapsed`) gives its room back to the cloud; its folded heads stay in the label
 * layer's blocked boxes.
 */
function insetBoxesOf(shell) {
  const base = shell.getBoundingClientRect();
  return [...shell.querySelectorAll('.shell-left, .shell-right, .shell-detail')]
    .filter((el) => el.childElementCount > 0)
    .filter((el) => el.classList.contains('shell-detail') || !el.querySelector('.panel') || el.querySelector('.panel:not([data-collapsed])'))
    .map((el) => {
      const r = el.getBoundingClientRect();
      return { x: r.left - base.left, y: r.top - base.top, w: r.width, h: r.height };
    });
}

/** The page's URL parameters now. */
const urlParams = () => new URLSearchParams(typeof window === 'undefined' ? '' : window.location.search);

/** All visible star indices in the group of a cloud name `key` or star `index`. */
function groupIndicesOf({ fresh, data, mask }, { key = null, index = null }) {
  if (!fresh || !data || !mask) return [];
  const n = data.n;
  const out = [];
  if (fresh.form === 'clusters') {
    const vi = fresh.fold.valueIndex;
    const target = key !== null ? fresh.fold.values.indexOf(key) : index !== null && index >= 0 && index < n ? vi[index] : -1;
    if (target < 0 || target === LEFT_OUT) return [];
    for (let i = 0; i < n; i += 1) if (mask[i] && vi[i] === target) out.push(i);
    return out;
  }
  const col = data.sections.points.constellation;
  let target = -1;
  if (key !== null) target = data.manifest.dictionaries.constellations.findIndex((c) => c.key === key);
  else if (index !== null && index >= 0 && index < n) target = col[index];
  if (target < 0 || target === 0xffff) return [];
  for (let i = 0; i < n; i += 1) if (mask[i] && col[i] === target) out.push(i);
  return out;
}

/** The legend row (its index in the fold) under the pointer or the keyboard focus in `e`, or null. */
const legendRowOf = (el) => {
  const row = el && typeof el.closest === 'function' ? el.closest('.legend [data-legend-row]') : null;
  return row ? Number(row.dataset.legendRow) : null;
};

export default function Cloud() {
  // The language: this draws the page and everything in it again when it changes. The names in the scene come
  // from the Worker, so the layout is asked again too; its positions stay the same, so nothing moves.
  const language = useLanguage();
  const [snapshot, setSnapshot] = useState({ status: 'loading', progress: null });
  const [loadAsk, setLoadAsk] = useState(0); // goes up when the first map is there
  // Read once, before the reducer: the start values it opens with.
  const [settings, setSettings] = useState(() => readSettings(browserStorage()));
  const [stored, setStored] = useState(() => browserStorage() !== null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [state, dispatch] = useReducer(cloudReducer, settings.start, (start) => initialState(EMPTY_META, urlParams(), start));
  const [client, setClient] = useState(null);
  const [workerFailed, setWorkerFailed] = useState(false);
  const [layoutState, setLayoutState] = useState({ answer: null, hidden: null });
  const layout = layoutState.answer;
  const [glError, setGlError] = useState(null); // the i18n.js key of what to say
  const [drawn, setDrawn] = useState(false);
  const [warmed, setWarmed] = useState(false);
  const [newPhotos, setNewPhotos] = useState(0);
  const [openedSpotCount, setOpenedSpotCount] = useState(0);
  // The stars the source rules hide: { mask, count, state }, and a counter that asks again after a save.
  const [hidden, setHidden] = useState(null);
  const [hiddenAsk, setHiddenAsk] = useState(0);
  const [hiddenSettledFor, setHiddenSettledFor] = useState(null);
  const canvasHost = useRef(null);
  const labelsRoot = useRef(null);
  const badgesRoot = useRef(null);
  // The scene and the label layer are external systems, made once per mount; React state holds only what renders.
  const sceneRef = useRef(null);
  const labelsRef = useRef(null);
  const badgesRef = useRef(null);

  // ---- The snapshot: loaded once on this thread (production URLs; the dev server answers from the fixture). ----
  useEffect(() => {
    if (holdLoading()) return undefined;
    let alive = true;
    // With it, what this server can do (api.md §7.2), so no control shows that cannot work. On an expired session the
    // snapshot's own 401 goes to the login page.
    Promise.all([
      loadSnapshot({ onProgress: (p) => alive && setSnapshot({ status: 'loading', progress: p }) }),
      loadFeatures({ onUnauthenticated: () => {} }),
    ])
      .then(([data, features]) => {
        if (!alive) return;
        // valueLabel() and isMuted() on this side read the same dictionaries as the Worker (contracts.md §7).
        setDictionaries(data.manifest.dictionaries);
        dispatch({ type: 'setMeta', meta: peopleMeta(data.manifest, data.sections.points) });
        setSnapshot({ status: 'loaded', data, features });
      })
      .catch((err) => {
        if (!alive) return;
        // A warning, not an error: the page handles it and shows its message. The rule names the failed check
        // in English, never a value from the data (snapshot.js).
        console.warn('snapshot:', err?.rule ?? err?.code ?? err);
        setSnapshot({ status: 'error', error: err });
      });
    return () => {
      alive = false;
    };
  }, [loadAsk]);
  const onFirstMap = useCallback(() => {
    setSnapshot({ status: 'loading', progress: null });
    setLoadAsk((k) => k + 1);
  }, []);

  // ---- The Worker: one per snapshot; it builds the points once. ----
  const data = snapshot.status === 'loaded' ? snapshot.data : null;
  const features = snapshot.status === 'loaded' ? snapshot.features : null;
  useEffect(() => {
    if (!data) return undefined;
    const c = createCloudClient();
    let alive = true;
    c.init(data)
      .then((answer) => alive && answer && setClient(c))
      .catch((err) => {
        // dispose() below rejects what is still waiting: that is the unmount, not a failure.
        if (!alive) return;
        console.error('cloud worker:', err?.message ?? err);
        setWorkerFailed(true);
      });
    return () => {
      alive = false;
      setClient(null);
      c.dispose();
    };
  }, [data]);

  // ---- The source rules: which stars of this snapshot they hide, again after every save. ----
  const sourcesOn = Boolean(features?.sources);
  useEffect(() => {
    if (!data || !sourcesOn) return undefined;
    let alive = true;
    const version = data.version;
    const fallback = setTimeout(() => alive && setHiddenSettledFor(version), HIDDEN_WAIT_MS);
    loadHidden(version)
      .then((body) => {
        if (!alive) return;
        const nextMask = hiddenMask(body, data.n);
        // Keep the previous mask reference when the hidden set is unchanged, so a save with no effect on this
        // snapshot does not trigger a redundant Worker layout.
        setHidden((prev) => ({
          mask: prev && sameMask(prev.mask, nextMask) ? prev.mask : nextMask,
          count: body?.count ?? 0,
          state: body?.state ?? null,
        }));
      })
      // Nothing hidden then: the map shows every star, as before the rules (the settings window shows its own error).
      .catch((err) => alive && console.warn('sources:', err?.code ?? err))
      .finally(() => {
        if (!alive) return;
        clearTimeout(fallback);
        setHiddenSettledFor(version);
      });
    return () => {
      alive = false;
      clearTimeout(fallback);
    };
  }, [data, sourcesOn, hiddenAsk]);
  const onSourcesSaved = useCallback(() => setHiddenAsk((k) => k + 1), []);
  const sourcesProps = useMemo(
    () => (sourcesOn ? { hidden, onSaved: onSourcesSaved } : null),
    [sourcesOn, hidden, onSourcesSaved],
  );

  // ---- The snapshot as the slots get it: { version, immich, manifest, n, sections, indexOfId(uuid) }. ----
  const slotSnapshot = useMemo(() => {
    if (!data) return null;
    let byId = null;
    return {
      version: data.version,
      immich: data.immich,
      manifest: data.manifest,
      n: data.n,
      sections: data.sections,
      /** The point index of an asset UUID (canonical lower case), or -1. The table is built on the first call. */
      indexOfId(uuid) {
        if (!byId) {
          byId = new Map();
          for (let i = 0; i < data.n; i += 1) byId.set(uuidAt(data.sections.ids.ids, i), i);
        }
        return byId.get(String(uuid).toLowerCase()) ?? -1;
      },
    };
  }, [data]);

  // ---- The layout: the form, its axes and options. A stale answer is null. ----
  // The legend's mask goes with every layout request (the crowd values count only shown stars); a change of the mask
  // alone asks only for new crowd values (below). `maskSent` is the mask the Worker's last values were computed with.
  const n = data ? data.n : 0;
  const legendMask = state.legendMask && state.legendMask.length === n ? state.legendMask : null;
  const hiddenStars = hidden?.mask && hidden.mask.length === n ? hidden.mask : null;
  // What the crowd values count: the legend's choice without the stars the source rules hide.
  const crowdMask = useMemo(() => shownWithout(legendMask, hiddenStars), [legendMask, hiddenStars]);
  const maskSent = useRef(null);
  const latestMask = useRef(crowdMask);
  useEffect(() => {
    latestMask.current = crowdMask;
  }, [crowdMask]);
  const { form: formId, dims, primary, secondary, orderBy, sizeBy, showArchived } = state;
  const waitingForHidden = Boolean(data && sourcesOn && hiddenSettledFor !== data.version);
  useEffect(() => {
    if (!client || waitingForHidden) return undefined;
    let alive = true;
    const mask = latestMask.current;
    const hiddenForLayout = hiddenStars;
    maskSent.current = mask;
    client
      .layout({ language, form: formId, dims, primary, secondary, orderBy, sizeBy, showArchived, hidden: hiddenForLayout, mask })
      .then((answer) => alive && answer && setLayoutState({ answer, hidden: hiddenForLayout }))
      .catch((err) => {
        if (!alive) return;
        console.error('cloud worker:', err?.message ?? err);
        setWorkerFailed(true);
      });
    return () => {
      alive = false;
    };
  }, [client, waitingForHidden, language, formId, dims, primary, secondary, orderBy, sizeBy, showArchived, hiddenStars]);

  // ---- The scene and the label layer: one per mount (StrictMode mounts twice; each cleans up after itself). ----
  // It is made before the snapshot can arrive (the load is asynchronous), so the feed below always finds it.
  const startDims = useRef(state.dims);
  const startBloom = useRef(state.bloom);
  const startTurn = useRef(state.turn);
  const startZoom = useRef(state.zoom);
  const startBrightness = useRef(state.brightness);
  const startStarSize = useRef(state.starSize);
  const startPhotoShow = useRef(state.photoShow);
  const startPhotoSize = useRef(state.photoSize);
  const startNames = useRef({ names: state.names, lines: state.lines });
  const groupCtxRef = useRef({ fresh: null, data: null, mask: null });
  const selectedRef = useRef(null);
  useEffect(() => {
    const el = canvasHost.current;
    let s;
    let alive = true;
    try {
      const reducedMotion = prefersReducedMotion();
      s = new CloudScene(el, {
        reducedMotion,
        dims: startDims.current,
        bloom: startBloom.current,
        autoRotate: startTurn.current && !reducedMotion,
        zoomSpeed: zoomSpeedFor(startZoom.current),
        brightness: brightnessFactor(startBrightness.current),
        pointScale: starSizeFactor(startStarSize.current),
        photoShow: photoShowFactor(startPhotoShow.current),
        photoSize: photoSizeFactor(startPhotoSize.current),
      });
    } catch (err) {
      console.error('scene:', err?.message ?? err);
      // Reported after the effect, like every other answer of an external system (WebGL refused the context).
      queueMicrotask(() => alive && setGlError('cloud.noWebGL'));
      return () => {
        alive = false;
      };
    }
    const labels = new LabelLayer(labelsRoot.current);
    const badges = new MapBadgeLayer(badgesRoot.current);
    labels.setNames(startNames.current.names, startNames.current.lines);
    sceneRef.current = s;
    labelsRef.current = labels;
    badgesRef.current = badges;
    s.onFrame((sc) => {
      labels.update(sc);
      badges.update(sc);
    });
    s.onFirstFrame(() => alive && setDrawn(true));
    s.onContextLost((lost) => alive && setGlError(lost ? 'cloud.glLost' : null));
    s.onOpenedSpot((count) => alive && setOpenedSpotCount(count));
    // The pointer: 'follow' moves the card with its point; the reducer renders only when something changed.
    s.onHover((index, at) => alive && dispatch({ type: 'hover', index, at }));
    s.onClick((index) => {
      if (!alive) return;
      if (index !== null && s.mapMode) {
        const cl = s.mapClusterFor(index);
        if (cl && cl.count >= 2) {
          if (cl.singleSpot || s.cameraDistance() <= MAP_MIN_DISTANCE * 2.5) {
            s.openMapSpot(cl.members, cl.wx, cl.wy);
          } else {
            s.zoomToMapCluster(cl.members);
          }
          return;
        }
      }
      dispatch({ type: 'select', index });
    });
    // Double-click on a cloud name, star or photo frames that constellation/group; single click stays immediate.
    s.onDoubleClick(({ x, y }) => {
      if (!alive) return;
      const key = labels.hitTest(x, y);
      // On Map a constellation's photos lie all over the world: a double click on a photo or star would fly far
      // out right after its single clicks zoomed in. A double click on a name still frames that constellation.
      if (key === null && s.mapMode) return;
      const members = groupIndicesOf(groupCtxRef.current, key !== null ? { key } : { index: s.pick(x, y) });
      if (members.length > 0) s.fitTo(members);
    });
    s.onFps((fps) => alive && dispatch({ type: 'fps', fps }));
    return () => {
      alive = false;
      labels.clear();
      badges.clear();
      if (labelsRef.current === labels) labelsRef.current = null;
      if (badgesRef.current === badges) badgesRef.current = null;
      if (sceneRef.current === s) sceneRef.current = null;
      s.dispose();
    };
  }, []);

  // ---- The photos that replace the stars close by (scene/photoQuads.js), one set of cells per snapshot. ----
  useEffect(() => {
    const scene = sceneRef.current;
    if (!scene || !data) return undefined;
    scene.setPhotos(data.version);
    return () => scene.setPhotos(null);
  }, [data]);

  // ---- What the scene shows: colours from the fold, the stars laid out and shown by the legend. ----
  const indices = useMemo(() => Uint32Array.from({ length: n }, (_, i) => i), [n]);
  const laidOut = layout && layout.fold.valueIndex.length === n ? layout : null;
  // Fallback while a layout for a newer `hiddenStars` is still in flight; once the Worker already left those
  // stars out of `fold`, `withoutHidden` returns the same fold object unchanged.
  const fresh = useMemo(() => {
    if (!laidOut || !hiddenStars) return laidOut;
    const fold = withoutHidden(laidOut.fold, hiddenStars);
    return fold === laidOut.fold ? laidOut : { ...laidOut, fold };
  }, [laidOut, hiddenStars]);
  const look = useMemo(() => {
    if (!fresh) return null;
    const palette = foldPalette(fresh.fold);
    return {
      colors: colorsOf(fresh.fold, palette, n),
      // A nebula takes the colour of its value where the anchors are the primary axis' values (Clusters, Calendar,
      // Map); *Meaning*'s anchors are the constellations, which match when the colour axis is the constellation.
      anchorColors: new Map(fresh.fold.values.map((v, i) => [v, palette[i]])),
    };
  }, [fresh, n]);
  const { mask, count } = useMemo(() => {
    if (!fresh) return { mask: null, count: null };
    let count = 0;
    const m = new Uint8Array(n);
    const vi = fresh.fold.valueIndex;
    for (let i = 0; i < n; i += 1) {
      if (vi[i] === LEFT_OUT || (legendMask && !legendMask[i])) continue;
      m[i] = 1;
      count++;
    }
    return { mask: m, count };
  }, [fresh, legendMask, n]);
  useEffect(() => {
    groupCtxRef.current = { fresh, data, mask };
  }, [fresh, data, mask]);
  // The shown stars per name on the canvas, so a constellation the legend hides loses its name too. Meaning names the
  // constellations, whatever the colour axis is; Clusters the values of that axis.
  const shownCounts = useMemo(() => {
    if (!fresh || !mask) return null;
    if (fresh.form !== 'meaning') return countsByKey(fresh.fold.values, fresh.fold.valueIndex, mask);
    const keys = data.manifest.dictionaries.constellations.map((c) => c.key);
    return countsByKey(keys, data.sections.points.constellation, mask);
  }, [fresh, mask, data]);

  // Track what Legend handed to onMask during this commit. React runs layout effects for the whole tree
  // before any passive effect, and children's passive effects (Legend) before the parent's (Cloud).
  const legendMaskStateRef = useRef(legendMask);
  const legendCallbackRef = useRef({ seen: false, mask: null });
  const fedThisCommitRef = useRef(false);
  const feedReframedThisCommitRef = useRef(false);
  const reframeTimerRef = useRef(null);
  useLayoutEffect(() => {
    legendMaskStateRef.current = legendMask;
    legendCallbackRef.current.seen = false;
    fedThisCommitRef.current = false;
    feedReframedThisCommitRef.current = false;
  });

  const fed = useRef({ scene: null, form: null, dims: null, positions: null, fresh: null, look: null, indices: null, hidden: null });
  useEffect(() => {
    const scene = sceneRef.current;
    const labels = labelsRef.current;
    if (!scene || !labels || !fresh || !look || !mask) return;
    const maskPending = isLegendMaskPending(legendCallbackRef.current, legendMask);
    const needsFeed =
      fed.current.scene !== scene ||
      fed.current.fresh !== fresh ||
      fed.current.look !== look ||
      fed.current.indices !== indices;
    if (!syncSceneAction({ maskPending, needsFeed, crowdChanged: false }).feed) return;
    scene.setPoints(indices, look.colors, fresh.sizes);
    scene.setAnchors(fresh.anchors, { colors: look.anchorColors });
    scene.setGuides(fresh.guides ?? null);
    scene.setMask(mask);
    const was = fed.current;
    const moved = was.form !== null && (was.form !== fresh.form || was.dims !== fresh.dims);
    const hiddenArrived = was.scene === scene && was.hidden !== layoutState.hidden && fresh === laidOut;
    scene.setOptions({ dims: fresh.dims, mapMode: fresh.form === 'map' });
    // A new sizeBy (or bloom-free option) lays out again with the very same positions: nothing moves or reframes.
    const positionsChanged = !samePositions(was.positions, fresh.positions);
    if (positionsChanged) scene.setTargets(fresh.positions);
    scene.setCrowd(fresh.crowd);
    // Another form or 2D ↔ 3D starts in the new layout's own view, also when the person had moved the camera
    // (one refit for both, so a form that also changes 2D/3D refits once).
    // After saving Sources rules, reframe visible stars once when the new filtered layout arrives even if userMoved.
    let layoutReframed = false;
    if (moved) {
      scene.refit({ animate: true });
      layoutReframed = true;
    } else if (hiddenArrived) {
      scene.fitVisible({ animate: true });
      layoutReframed = true;
    } else if (positionsChanged && !scene.userMoved) {
      layoutReframed = true;
    }
    if (layoutReframed && reframeTimerRef.current !== null) {
      clearTimeout(reframeTimerRef.current);
      reframeTimerRef.current = null;
    }
    fed.current = {
      scene,
      form: fresh.form,
      dims: fresh.dims,
      positions: fresh.positions,
      fresh,
      look,
      indices,
      hidden: fresh === laidOut ? layoutState.hidden : was.hidden,
    };
    fedThisCommitRef.current = true;
    feedReframedThisCommitRef.current = layoutReframed;
    labels.setCounts(false, shownCounts);
    labels.setItems(fresh.anchors, fresh.guides?.labels ?? []);
    labels.update(scene);
    badgesRef.current?.update(scene);
    // Which layout the canvas shows, for a script that waits for it after a key or a click.
    if (canvasHost.current) {
      canvasHost.current.dataset.cloudForm = fresh.form;
      canvasHost.current.dataset.cloudDims = String(fresh.dims);
    }
  }, [fresh, laidOut, layoutState.hidden, look, indices, legendMask, mask, shownCounts]);

  // ---- The legend's mask on its own: hide or show stars, new crowd values, then frame what is left. ----
  useEffect(() => {
    const scene = sceneRef.current;
    if (!scene || !mask || !fed.current.positions) return;
    if (isLegendMaskPending(legendCallbackRef.current, legendMask) || fedThisCommitRef.current) return;
    scene.setMask(mask);
    labelsRef.current?.setCounts(false, shownCounts);
  }, [legendMask, mask, shownCounts]);
  useEffect(() => {
    // The last layout request already carried this mask (or none was fed yet): its crowd values are right.
    const action = syncSceneAction({
      maskPending: isLegendMaskPending(legendCallbackRef.current, legendMaskStateRef.current),
      needsFeed: fedThisCommitRef.current,
      crowdChanged: crowdMask !== maskSent.current,
      feedReframed: feedReframedThisCommitRef.current,
    });
    if (!client || !fed.current.positions || !action.crowd) return undefined;
    maskSent.current = crowdMask;
    let alive = true;
    client
      .crowd(crowdMask)
      .then((answer) => alive && answer && sceneRef.current?.setCrowd(answer.crowd))
      .catch((err) => alive && console.error('cloud worker:', err?.message ?? err));
    if (!action.reframe) {
      return () => {
        alive = false;
      };
    }
    if (reframeTimerRef.current !== null) clearTimeout(reframeTimerRef.current);
    const timer = setTimeout(() => {
      reframeTimerRef.current = null;
      if (sceneRef.current) resetView(sceneRef.current);
    }, REFRAME_MS);
    reframeTimerRef.current = timer;
    return () => {
      alive = false;
      clearTimeout(timer);
      if (reframeTimerRef.current === timer) reframeTimerRef.current = null;
    };
  }, [client, crowdMask]);

  // ---- Emphasis (search hits, "Similar photos"): bright, the rest dimmed; `fit` flies there once. ----
  // Search hits look as the search settings say (darker rest, a marker on each hit); the similar photos keep the
  // scene's own look.
  const emphasis = state.emphasis;
  const flown = useRef(null);
  // The look also says whether hover sees only the hits and whether their photos are drawn larger and in front.
  const hitLook = useMemo(() => hitSceneLook(settings.search), [settings.search]);
  useEffect(() => {
    const scene = sceneRef.current;
    if (!scene || !fresh) return;
    // The card of the hit the person stepped to goes once that hit is no longer a shown search hit (another result
    // without it, a filter, the similar photos, the end of the search). Decided by content, not by a new emphasis:
    // this effect can run after a quick arrow key that already stepped within the new result.
    const f = scene.focused;
    if (f !== null && !(emphasis && emphasis.owner === 'search' && mask && mask[f] === 1 && emphasis.indices.includes(f))) {
      scene.focusHit(null);
    }
    // Again after every layout: new points reset the scene's emphasis. The flight happens once per emphasis.
    scene.setEmphasis(emphasis ? emphasis.indices : null, emphasis && emphasis.owner === 'search' ? hitLook : undefined);
    // A fit frames the stars that are visible now, so hits the archive filter or the legend hide are left
    // out of the flight (none visible: the camera stays).
    if (emphasis && emphasis.fit && flown.current !== emphasis) {
      const visibleHits = shownHits(emphasis.indices, mask);
      if (visibleHits.length > 0) scene.fitTo(visibleHits);
    }
    flown.current = emphasis;
  }, [emphasis, fresh, mask, hitLook]);

  // ---- When "Similar photos" takes the highlight from a search, the search box starts empty again (a new key
  // drops its text, its count and any search still on its way), so it never shows a count of stars it no longer
  // lights or takes the highlight back with a late answer.
  const emphasisOwner = emphasis ? emphasis.owner : null;
  const lastOwner = useRef(null);
  const [searchKey, setSearchKey] = useState(0);
  useEffect(() => {
    if (lastOwner.current === 'search' && emphasisOwner !== null && emphasisOwner !== 'search') setSearchKey((k) => k + 1);
    lastOwner.current = emphasisOwner;
  }, [emphasisOwner]);

  // ---- The pointer: a hidden star is neither hovered nor open. ----
  const shown = (i) => i !== null && i !== undefined && mask !== null && mask[i] === 1;
  const hoverIndex = state.hovered && shown(state.hovered.index) ? state.hovered.index : null;
  const selectedIndex = shown(state.selected) ? state.selected : null;
  useEffect(() => {
    selectedRef.current = selectedIndex;
  }, [selectedIndex]);
  useEffect(() => {
    const scene = sceneRef.current;
    if (scene) scene.highlight(hoverIndex !== null ? hoverIndex : selectedIndex);
  }, [hoverIndex, selectedIndex, mask]);

  // ---- The names: how many show, whether they may move aside with a line, and the one the person points at. ----
  useEffect(() => {
    const labels = labelsRef.current;
    const scene = sceneRef.current;
    if (!labels || !scene) return;
    labels.setNames(state.names, state.lines);
    labels.update(scene);
  }, [state.names, state.lines]);
  // A legend row under the pointer or the keyboard focus names its cloud, like a star of it does.
  const [legendRow, setLegendRow] = useState(null);
  useEffect(() => {
    const shell = canvasHost.current?.closest('.shell');
    if (!shell) return undefined;
    const enter = (e) => setLegendRow(legendRowOf(e.target));
    const leave = (e) => {
      if (legendRowOf(e.relatedTarget) === null) setLegendRow(null);
    };
    shell.addEventListener('pointerover', enter);
    shell.addEventListener('pointerout', leave);
    shell.addEventListener('focusin', enter);
    shell.addEventListener('focusout', leave);
    return () => {
      shell.removeEventListener('pointerover', enter);
      shell.removeEventListener('pointerout', leave);
      shell.removeEventListener('focusin', enter);
      shell.removeEventListener('focusout', leave);
    };
  }, []);
  // The key of the cloud a star belongs to: Meaning names the constellations, Clusters the values of its axis.
  const focusKey = useMemo(() => {
    if (!fresh || (fresh.form !== 'meaning' && fresh.form !== 'clusters')) return null;
    if (legendRow !== null) return fresh.fold.values[legendRow] ?? null;
    if (hoverIndex === null) return null;
    if (fresh.form === 'clusters') return fresh.fold.values[fresh.fold.valueIndex[hoverIndex]] ?? null;
    const c = data.sections.points.constellation[hoverIndex];
    return data.manifest.dictionaries.constellations[c]?.key ?? null;
  }, [fresh, legendRow, hoverIndex, data]);
  useEffect(() => {
    const labels = labelsRef.current;
    const scene = sceneRef.current;
    if (!labels || !scene) return;
    labels.setFocus(focusKey);
    labels.update(scene);
  }, [focusKey]);

  // ---- The turning: only a 3D view turns (the scene), and never with reduced motion. ----
  useEffect(() => {
    sceneRef.current?.setOptions({ autoRotate: state.turn && !prefersReducedMotion() });
  }, [state.turn]);

  // ---- Wheel zoom speed. ----
  useEffect(() => {
    sceneRef.current?.setOptions({ zoomSpeed: zoomSpeedFor(state.zoom) });
  }, [state.zoom]);

  // ---- View tuning sliders. ----
  useEffect(() => {
    sceneRef.current?.setOptions({
      brightness: brightnessFactor(state.brightness),
      pointScale: starSizeFactor(state.starSize),
      photoShow: photoShowFactor(state.photoShow),
      photoSize: photoSizeFactor(state.photoSize),
    });
  }, [state.brightness, state.starSize, state.photoShow, state.photoSize]);

  // ---- The street-level map under *Map*: only when the server has one (api.md §7.2 `features.map`). ----
  useEffect(() => {
    sceneRef.current?.setOptions({ mapTiles: Boolean(features?.map) });
  }, [features]);

  // ---- Bloom: off unless the person turns it on (only setBloom changes it). ----
  useEffect(() => {
    sceneRef.current?.setOptions({ bloom: state.bloom });
  }, [state.bloom]);

  // ---- Keys: 1–4 the forms, R the camera reset, Escape closes the selection and ends the emphasis. ----
  // Not while the settings window is open: its Esc closes the window, and 1–4 or R would change the view behind it.
  const settingsOpenRef = useRef(false);
  useEffect(() => {
    settingsOpenRef.current = settingsOpen;
  }, [settingsOpen]);
  useEffect(() => {
    const onKey = (e) => {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || settingsOpenRef.current) return;
      if (e.key === 'Escape') {
        // A field keeps its own Escape (the search box clears itself); otherwise close the detail panel before an
        // opened map spot.
        if (!inControl(e)) {
          if (selectedRef.current === null && sceneRef.current?.openedSpot) sceneRef.current.closeMapSpot();
          else dispatch({ type: 'escape' });
        }
        return;
      }
      if (inControl(e)) return;
      const f = formForShortcut(e.key);
      if (f) {
        dispatch({ type: 'setForm', form: f.id });
        e.preventDefault();
      } else if (e.key === 'r' || e.key === 'R') {
        if (sceneRef.current) resetView(sceneRef.current);
        e.preventDefault();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  // ---- The settings go back into the address (replace, no history entry), once they rest. Only what differs from the
  // saved start values: a plain address opens those, so a reload keeps the view either way. ----
  const urlKey = new URLSearchParams(paramsOf(state, settings.start)).toString();
  const urlSeen = useRef(false);
  useEffect(() => {
    // The address the page opened with stays as it was until the person changes something.
    if (!urlSeen.current) {
      urlSeen.current = true;
      return undefined;
    }
    const timer = setTimeout(() => {
      const next = urlParams();
      for (const k of URL_KEYS) next.delete(k);
      for (const [k, v] of new URLSearchParams(urlKey)) next.set(k, v);
      const q = next.toString();
      const { pathname, hash } = window.location;
      window.history.replaceState(window.history.state, '', `${pathname}${q ? `?${q}` : ''}${hash}`);
    }, URL_WRITE_MS);
    return () => clearTimeout(timer);
  }, [urlKey]);

  // ---- Startup GPU warmup: paint "Preparing GPU…" first, then allocate the photo texture array and
  // compile the quad shader pipeline before dismissing the loading overlay. ----
  useEffect(() => {
    if (!layout || warmed || glError) return undefined;
    const scene = sceneRef.current;
    if (!scene) return undefined;
    let alive = true;
    const raf = requestAnimationFrame(() => {
      if (!alive) return;
      try {
        scene.warmup();
      } catch (err) {
        console.warn('scene warmup:', err?.message ?? err);
      }
      if (alive) setWarmed(true);
    });
    return () => {
      alive = false;
      cancelAnimationFrame(raf);
    };
  }, [layout, warmed, glError]);

  // ---- Labels stay off the panels, and the camera frames the cloud beside the columns. ----
  // No map yet is no error: the page says how far the first one is, and opens it. The same when the map waits for
  // somebody to say whose photos it shows.
  const noMapYet = snapshot.status === 'error' && ['no_snapshot', 'account_unknown'].includes(snapshot.error?.code);
  const status = glError ? 'nogl' : noMapYet ? 'first' : snapshot.status === 'error' || workerFailed ? 'error' : layout && warmed ? 'ready' : 'loading';
  const hasDetail = selectedIndex !== null;
  const measure = useCallback(() => {
    const shell = canvasHost.current?.closest('.shell');
    const scene = sceneRef.current;
    const labels = labelsRef.current;
    if (!scene || !labels || !shell) return;
    // A folded block is only its head here, so the names may use the room it gave back.
    const blocked = boxesOf(shell, '.shell .panel, .shell-detail');
    labels.setBlocked(blocked);
    badgesRef.current?.setBlocked(blocked);
    const base = shell.getBoundingClientRect();
    scene.setOptions({ insets: insetsFromRects(insetBoxesOf(shell), base.width, base.height) });
    labels.update(scene);
    badgesRef.current?.update(scene);
  }, []);
  useEffect(() => {
    const shell = canvasHost.current?.closest('.shell');
    if (!shell) return undefined;
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(shell);
    for (const el of shell.querySelectorAll('.shell .panel, .shell-detail')) ro.observe(el);
    return () => ro.disconnect();
  }, [measure, status, layout, hasDetail, settings.blocks]);

  // ---- Settings: every change is saved at once; a refusing browser keeps them until the page closes. ----
  const settingsRef = useRef(settings);
  const stateRef = useRef(state);
  useEffect(() => {
    stateRef.current = state;
  }, [state]);
  const saveSettings = useCallback((change) => {
    const next = change(settingsRef.current);
    if (next === settingsRef.current) return;
    settingsRef.current = next;
    setSettings(next);
    setLanguage(pickLanguage(next.general.language));
    setStored(writeSettings(browserStorage(), next));
  }, []);
  const onSettingsChange = useCallback((section, patch) => saveSettings((s) => withSection(s, section, patch)), [saveSettings]);
  const onTakeCurrent = useCallback(
    () => saveSettings((s) => withSection(s, 'start', startOf(stateRef.current, s.start))),
    [saveSettings],
  );
  const onResetSettings = useCallback(() => saveSettings(resetSettings), [saveSettings]);
  const onFoldPanel = useCallback((v) => saveSettings((s) => withBlock(s, 'panel', v)), [saveSettings]);
  const onFoldLegend = useCallback((block, v) => saveSettings((s) => withBlock(s, block, v)), [saveSettings]);
  const onOpenSettings = useCallback(() => setSettingsOpen(true), []);
  const onCloseSettings = useCallback(() => setSettingsOpen(false), []);
  const legendFolded = useMemo(
    () => ({ legend: settings.blocks.legend, people: settings.blocks.people }),
    [settings.blocks.legend, settings.blocks.people],
  );

  // ---- The slots' callbacks: stable, so a slot re-renders only when its own props change. ----
  const panelDispatch = useMemo(() => publicDispatch(dispatch), []);
  const onMask = useCallback((m) => {
    legendCallbackRef.current = { seen: true, mask: m };
    dispatch({ type: 'legendMask', mask: m });
  }, []);
  const onClose = useCallback(() => dispatch({ type: 'select', index: null }), []);
  // One callback per slot, so the reducer knows whose highlight it is: the last action owns it (cloudState 'emphasis').
  const onSearchEmphasis = useCallback(
    (ix, opts) => dispatch({ type: 'emphasis', indices: ix, fit: Boolean(opts?.fit), owner: 'search' }),
    [],
  );
  const onDetailEmphasis = useCallback(
    (ix, opts) => dispatch({ type: 'emphasis', indices: ix, fit: Boolean(opts?.fit), owner: 'detail' }),
    [],
  );
  // "Previous"/"Next": centre on the hit and pin its card, which shows its photo.
  const onSearchStep = useCallback((index) => sceneRef.current?.focusHit(index), []);
  const onCloseOpenedSpot = useCallback(() => sceneRef.current?.closeMapSpot(), []);
  const onNewPhotos = useCallback((count) => setNewPhotos(Number.isInteger(count) && count > 0 ? count : 0), []);
  const availableDims = useMemo(() => availableDimensions(state.meta, { showArchived }), [state.meta, showArchived]);

  const progress = snapshot.status === 'loading' && snapshot.progress?.total ? snapshot.progress.loaded / snapshot.progress.total : null;
  const errorText = snapshot.status === 'error' ? messageOf(snapshot.error) : workerFailed ? t('cloud.worker') : null;
  const ready = status === 'ready' && slotSnapshot !== null;

  return (
    <Shell
      canvas={
        <>
          <div className="cloud-canvas" ref={canvasHost} data-cloud-ready={drawn && warmed ? '' : undefined} />
          {status !== 'ready' && (
            <div className="cloud-status">
              {status === 'loading' && (
                <p className="panel cloud-status-box" role="status">
                  <Mark size={52} />
                  <strong>{APP_NAME}</strong>
                  {t(layout && !warmed ? 'cloud.preparingGpu' : 'cloud.loading')}
                  <span className="cloud-track" aria-hidden="true">
                    <span style={!layout && progress !== null ? { width: `${progress * 100}%` } : undefined} />
                  </span>
                  {!layout && progress !== null && <span className="num muted">{pct().format(progress)}</span>}
                </p>
              )}
              {status === 'first' && <FirstMinutes code={snapshot.error.code} onReady={onFirstMap} />}
              {status === 'error' && (
                <div className="panel cloud-status-box" role="alert">
                  <p className="cloud-status-text">
                    <span className="badge" data-tone="error">
                      {t('cloud.error')}
                    </span>
                    {errorText}
                  </p>
                  <button type="button" className="btn" onClick={() => window.location.reload()}>
                    {t('cloud.retry')}
                  </button>
                </div>
              )}
              {status === 'nogl' && (
                <div className="panel cloud-status-box" role="alert">
                  <p className="cloud-status-text">
                    <span className="badge" data-tone="error">
                      {t('cloud.error')}
                    </span>
                    {t(glError)}
                  </p>
                </div>
              )}
            </div>
          )}
        </>
      }
      top={
        ready ? (
          <SearchBox
            key={searchKey}
            snapshot={slotSnapshot}
            worker={client}
            onEmphasis={onSearchEmphasis}
            onNewPhotos={onNewPhotos}
            visible={mask}
            meaning={features.search}
            look={settings.search}
            onStep={onSearchStep}
          />
        ) : null
      }
      left={
        <Panel
          state={state}
          dispatch={panelDispatch}
          availableDims={availableDims}
          folded={settings.blocks.panel}
          onFold={onFoldPanel}
          onOpenSettings={onOpenSettings}
          count={ready ? count : null}
          onFit={() => sceneRef.current && resetView(sceneRef.current)}
        />
      }
      notice={<Notice version={data ? data.version : null} newPhotos={newPhotos} />}
      right={
        ready ? (
          <Legend
            snapshot={slotSnapshot}
            fold={fresh ? fresh.fold : null}
            onMask={onMask}
            folded={legendFolded}
            onFold={onFoldLegend}
          />
        ) : null
      }
      detail={
        ready && hasDetail ? (
          <DetailPanel
            snapshot={slotSnapshot}
            index={selectedIndex}
            onClose={onClose}
            onEmphasis={onDetailEmphasis}
            onNewPhotos={onNewPhotos}
            emphasisOwned={emphasisOwner === 'detail'}
            visible={mask}
            canFindSimilar={features.similar}
          />
        ) : null
      }
      overlay={
        <>
          <div className="labels" ref={labelsRoot} />
          <div className="map-badges labels" ref={badgesRoot} />
          {ready && openedSpotCount > 0 && <MapOpenedBar count={openedSpotCount} onClose={onCloseOpenedSpot} />}
          {ready && settings.diagnostics.lagLog && (
            <LagMonitor sceneRef={sceneRef} form={state.form} dims={state.dims} />
          )}
          {ready && <Tooltip snapshot={slotSnapshot} index={hoverIndex} at={hoverIndex !== null ? state.hovered.at : null} />}
          <Settings
            open={settingsOpen}
            onClose={onCloseSettings}
            settings={settings}
            onChange={onSettingsChange}
            onTakeCurrent={onTakeCurrent}
            onReset={onResetSettings}
            atDefault={isDefault(settings)}
            stored={stored}
            meta={state.meta}
            sources={sourcesProps}
          />
        </>
      }
    />
  );
}
