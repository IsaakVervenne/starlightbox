// The page before there is a first star map (api.md §16): asks the API how far the build is and says so.
import { getJson } from './api.js';
import { hasText, t } from './i18n.js';

/** How often the page asks while it is visible. The answer is one small file on the server. */
export const ASK_MS = 3000;

// Stages where nothing happens until the person does something: the page says what, and shows no moving bar.
const NEEDS_YOU = new Set(['setup', 'version', 'key', 'address', 'account', 'sources', 'low_memory', 'killed', 'failed']);

const count = (v) => (Number.isInteger(v) && v >= 0 ? v : null);

/**
 * What the page says for an answer of `GET /api/progress`: `text`, an optional second line `more`, an optional
 * `command` to type, and whether it `needsYou`. A stage this build does not know, or none (the builder runs elsewhere),
 * gives the text of `code`, the error of `/api/current`. Read again at every render, so it follows the language.
 */
export function firstMinutes(answer, code = 'no_snapshot') {
  const stage = answer?.stage;
  if (typeof stage !== 'string' || !hasText(`first.stage.${stage}`)) {
    return { text: t(`error.${code}`), more: null, command: null, needsYou: code === 'account_unknown' };
  }
  const photos = count(answer.photos);
  const waiting = count(answer.waiting);
  const tables = Array.isArray(answer.tables) ? answer.tables.filter((name) => typeof name === 'string') : [];
  let more = null;
  if (stage === 'mapping' && photos !== null) more = t('first.photos', { n: photos });
  if (stage === 'embeddings' && waiting !== null) more = t('first.waiting', { n: waiting });
  if (stage === 'version' && typeof answer.version === 'string') more = t('first.version', { version: answer.version });
  if (stage === 'setup' && tables.length > 0) more = t('first.tables', { tables: tables.join(', ') });
  return {
    text: t(`first.stage.${stage}`),
    more,
    command: stage === 'setup' ? t('first.setupCommand') : null,
    needsYou: NEEDS_YOU.has(stage),
  };
}

/**
 * Asks every ASK_MS until the map is there, then calls `onReady` once. `onAnswer` gets each answer, `onError` each
 * failure; it goes on asking after one, because the app can restart meanwhile. Returns the function that stops it.
 */
export function watchProgress({ onAnswer, onReady, onError, ask = () => getJson('/api/progress'), hidden = () => document.hidden }) {
  let alive = true;
  let timer = null;
  const again = () => {
    if (alive) timer = setTimeout(once, ASK_MS);
  };
  async function once() {
    if (hidden()) return again();
    try {
      const answer = await ask();
      if (!alive) return undefined;
      if (answer?.ready === true) return onReady();
      onAnswer(answer);
    } catch (err) {
      if (alive) onError(err);
    }
    return again();
  }
  once();
  return () => {
    alive = false;
    clearTimeout(timer);
  };
}
