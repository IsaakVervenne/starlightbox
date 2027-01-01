// How the star map keeps up with Immich (api.md §17): what "Status" in the settings says, and when the map itself
// says something. The API sends codes, times and counts only; every sentence is made here.
import { getJson } from './api.js';
import { hasText, localized, number, t } from './i18n.js';

/** How often the page asks while it is visible. A build runs every 15 minutes or so. */
export const ASK_MS = 5 * 60_000;

const moment = localized((l) => new Intl.DateTimeFormat(l, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }));

const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const count = (v) => (Number.isInteger(v) && v >= 0 ? v : 0);

/** An API time as the language writes it, or null. */
function when(value) {
  const at = typeof value === 'string' ? Date.parse(value) : Number.NaN;
  return Number.isNaN(at) ? null : moment().format(at);
}

/**
 * `GET /api/status`. A 401 does not leave the page here: the notice asks in the background, and the next real request
 * goes to the login (api.md §3.1).
 * @throws {ApiError}
 */
export const loadStatus = (options = {}) => getJson('/api/status', { onUnauthenticated: () => {}, ...options });

/** How to give the read rights back: `{ text, command }`. The command is only there in an installation that has it. */
const setupSteps = (answer) =>
  answer?.setupCommand === true
    ? { text: t('status.setup.command'), command: t('first.setupCommand') }
    : { text: t('status.setup.own'), command: null };

/**
 * What "Status" shows for an answer: `rows` of a label and a value, `notes` under them, and the parts of Immich that
 * are `off`, each with what that means. `setup` (setupSteps) is there when a lost right is the reason.
 */
export function statusView(answer) {
  const a = isObject(answer) ? answer : {};
  const build = isObject(a.build) ? a.build : {};
  const rows = [];
  const notes = [];

  const version = typeof a.immich?.version === 'string' ? a.immich.version : null;
  rows.push({ key: 'immich', label: t('status.immich'), value: version ?? t('status.unknown') });
  if (version !== null && a.immich.tested === false) notes.push(t('status.untested'));

  const made = when(a.map?.builtAt);
  if (made !== null) rows.push({ key: 'map', label: t('status.map'), value: made });
  const ended = when(build.ended);
  if (ended !== null && hasText(`status.result.${build.result}`)) {
    rows.push({ key: 'build', label: t('status.build'), value: t(`status.result.${build.result}`, { when: ended }) });
  }
  if (when(build.running) !== null) rows.push({ key: 'running', label: t('status.now'), value: t('status.running') });
  if (isObject(a.map)) rows.push({ key: 'waiting', label: t('status.waiting'), value: number(count(a.map.waiting)) });

  // A run that could not start (paused, too little memory) leaves the reason of the last one that did.
  if (build.result === 'failed' || typeof build.why === 'string') {
    notes.push(t(hasText(`status.why.${build.why}`) ? `status.why.${build.why}` : 'status.why.failed'));
  }
  const off = (Array.isArray(a.off) ? a.off : []).filter((o) => hasText(`status.off.${o?.part}`));
  // Many never gave the right to read the albums, and nothing is wrong then: "Sources" says how to give it.
  const lost = off.filter((o) => o.part !== 'albums' || o.holds === true);
  const noRight = lost.some((o) => o.why === 'right');
  return {
    rows,
    notes,
    off: off.map((o) => ({ part: o.part, text: t(`status.off.${o.part}`), holds: o.holds === true })),
    // One sentence for all of them: a missing right is the only thing the person can repair.
    help: lost.length === 0 || noRight ? null : t('status.help.missing'),
    setup: noRight || build.why === 'setup' ? setupSteps(a) : null,
  };
}

/** The notice on the map for an answer, or null: `{ kind, text, command }`. The text of a kind never changes between
 * two answers, so a screen reader says it once. */
export function noticeOf(answer) {
  const kind = answer?.notice;
  if (typeof kind !== 'string' || !hasText(`notice.${kind}`) || !['setup', 'sources', 'failing', 'held'].includes(kind)) return null;
  const text = t(`notice.${kind}`);
  if (kind !== 'setup') return { kind, text, command: null };
  const setup = setupSteps(answer);
  return { kind, text: `${text} ${setup.text}`, command: setup.command };
}

/**
 * Asks at once and then every ASK_MS while the page is visible. `onAnswer` gets each answer. A failure is silent: the
 * server sleeps, or it has no status (an older one, a demo). Returns the function that stops it.
 */
export function watchStatus(onAnswer, { ask = loadStatus, hidden = () => document.hidden } = {}) {
  let alive = true;
  const once = async () => {
    if (hidden()) return;
    try {
      const answer = await ask();
      if (alive) onAnswer(answer);
    } catch {
      // The next time asks again; what is on screen stays.
    }
  };
  once();
  const timer = setInterval(once, ASK_MS);
  return () => {
    alive = false;
    clearInterval(timer);
  };
}
