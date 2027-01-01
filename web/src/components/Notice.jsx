// The notices at the bottom of the left column: a newer star map on the server, and search or "similar"
// results this star map does not have yet. Each says what to do and has a "Reload" button.
// Mounted by pages/Cloud.jsx in the shell's `notice` slot, which is a role="status" region.
// A third one says that the star map does not follow Immich any more, and what to do: a read right that is gone, or
// builds that go wrong again and again (lib/status.js). It goes away by itself.
//
// The version poll lives here too: api.md §7.2 lets the client ask `/api/current` at most once a minute; when its
// version differs from the one on screen, the page keeps working on its own version until the person reloads.
import { useEffect, useState } from 'react';
import { getJson } from '../lib/api.js';
import { t } from '../lib/i18n.js';
import { noticeOf, watchStatus } from '../lib/status.js';
import './Notice.css';

/** How often the version poll asks `/api/current` (api.md §7.2: at most once a minute). */
export const POLL_MS = 60_000;

// Dev only: `localStorage['constellation:dev-notice'] = 'version' | 'photos' | 'both'` shows the notices without a
// new snapshot or a search, for a look at them. `import.meta.env.DEV` is false in
// `vite build`, which drops this branch.
function devNotice() {
  if (!import.meta.env.DEV) return '';
  try {
    return window.localStorage.getItem('constellation:dev-notice') ?? '';
  } catch {
    return '';
  }
}

/**
 * Whether `/api/current` names another version than `version`, asked every POLL_MS while the page is visible. Stops
 * asking once it has. A failed poll is silent and asks again next time: it is a background check, so it neither
 * shows an error nor sends the person to the login page (the next real request does that, api.md §3.1).
 * @param {string | null} version  the version on screen (null: none loaded, no poll)
 */
export function useNewerVersion(version) {
  const [newer, setNewer] = useState(false);
  useEffect(() => {
    if (!version) return undefined;
    let alive = true;
    let busy = false;
    let timer = null;
    const ask = async () => {
      if (busy || (typeof document !== 'undefined' && document.hidden)) return;
      busy = true;
      try {
        const current = await getJson('/api/current', { onUnauthenticated: () => {} });
        if (alive && typeof current?.version === 'string' && current.version !== version) {
          setNewer(true);
          // The notice stays until the person reloads; asking again would only repeat the answer.
          clearInterval(timer);
        }
      } catch {
        // Not reachable now (the server sleeps, or an update restarts the API): the next poll asks again.
      } finally {
        busy = false;
      }
    };
    timer = setInterval(ask, POLL_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [version]);
  return newer;
}

/**
 * @param {{ version: string | null, newPhotos: number }} props  `newPhotos`: how many results the last search or
 *   "similar" had that this star map does not (DetailPanel and SearchBox report it through the page)
 */
export default function Notice({ version, newPhotos }) {
  const polled = useNewerVersion(version);
  const dev = devNotice();
  const newer = polled || dev === 'version' || dev === 'both';
  const photos = newPhotos > 0 ? newPhotos : dev === 'photos' || dev === 'both' ? 12 : 0;
  const reload = () => window.location.reload();
  const [status, setStatus] = useState(null);
  const shown = version !== null;
  useEffect(() => (shown ? watchStatus(setStatus) : undefined), [shown]);
  const behind = noticeOf(status);
  return (
    <>
      {behind && (
        <p className="panel notice" data-notice={behind.kind}>
          <span className="notice-text">
            {behind.text}
            {behind.command && <code className="notice-command">{behind.command}</code>}
          </span>
        </p>
      )}
      {newer && (
        <p className="panel notice" data-notice="version">
          <span className="notice-text">{t('notice.newVersion')}</span>
          <button type="button" className="btn" onClick={reload}>
            {t('notice.reload')}
          </button>
        </p>
      )}
      {/* Not with a notice that new photos stay away: a reload would not bring them. */}
      {photos > 0 && !behind && (
        <p className="panel notice" data-notice="photos">
          <span className="notice-text num">{t('notice.newPhotos', { n: photos })}</span>
          <button type="button" className="btn" onClick={reload}>
            {t('notice.reload')}
          </button>
        </p>
      )}
    </>
  );
}
