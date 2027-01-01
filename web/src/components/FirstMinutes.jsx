// What the page shows until there is a first star map: what the builder is doing, how many photos, and what to do
// when it waits for the person. It opens the map by itself. Mounted by pages/Cloud.jsx when `/api/current` says
// `no_snapshot` or `account_unknown`.
import { useEffect, useRef, useState } from 'react';
import { APP_NAME, t } from '../lib/i18n.js';
import { firstMinutes, watchProgress } from '../lib/firstMinutes.js';
import { Mark } from './Icon.jsx';
import './FirstMinutes.css';

/**
 * @param {{ code: string, onReady: () => void }} props  `code`: why `/api/current` has no map; `onReady`: called once,
 *   when the server has one
 */
export default function FirstMinutes({ code, onReady }) {
  const [state, setState] = useState({ answer: null, error: null });
  const ready = useRef(onReady);
  useEffect(() => {
    ready.current = onReady;
  }, [onReady]);
  useEffect(
    () =>
      watchProgress({
        onAnswer: (answer) => setState({ answer, error: null }),
        // The last answer stays: the app restarts, or the network is away for a moment.
        onError: (error) => setState((s) => ({ ...s, error })),
        onReady: () => ready.current(),
      }),
    [],
  );
  const { text, more, command, needsYou } = firstMinutes(state.answer, code);
  return (
    <div className="panel cloud-status-box first-minutes" role="status" data-stage={state.answer?.stage ?? undefined}>
      <Mark size={52} />
      <strong>{APP_NAME}</strong>
      <p className="first-text">
        {needsYou && (
          <span className="badge" data-tone="warning">
            {t('first.needsYou')}
          </span>
        )}
        {text}
      </p>
      {command && <code className="first-command">{command}</code>}
      {more && <p className="first-more num">{more}</p>}
      {!needsYou && (
        <span className="cloud-track" aria-hidden="true">
          <span />
        </span>
      )}
      <p className="first-hint muted">{state.error ? state.error.message : t('first.opens')}</p>
    </div>
  );
}
