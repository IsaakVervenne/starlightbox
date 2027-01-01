// "Status" in the settings window (api.md §17): Immich's version, when the star map was made, how the last build
// ended, how many photos wait, and what Immich does not give now. lib/status.js makes the sentences. The window mounts
// it while it is open, so each opening asks again.
import { useEffect, useState } from 'react';
import { t } from '../lib/i18n.js';
import { loadStatus, statusView } from '../lib/status.js';
import './Status.css';

export default function Status() {
  const [state, setState] = useState({ answer: null, error: null });
  useEffect(() => {
    let alive = true;
    loadStatus()
      .then((answer) => alive && setState({ answer, error: null }))
      .catch((error) => alive && setState({ answer: null, error }));
    return () => {
      alive = false;
    };
  }, []);
  if (state.error) return <p className="settings-hint">{t('status.none')}</p>;
  if (!state.answer) return <p className="settings-hint">{t('status.loading')}</p>;
  const { rows, notes, off, help, setup } = statusView(state.answer);
  return (
    <div className="status" data-status>
      <dl className="status-rows">
        {rows.map(({ key, label, value }) => (
          <div key={key} data-row={key}>
            <dt>{label}</dt>
            <dd className="num">{value}</dd>
          </div>
        ))}
      </dl>
      {notes.map((text) => (
        <p key={text}>{text}</p>
      ))}
      {off.length > 0 && (
        <>
          <p>{t('status.offIntro')}</p>
          <ul className="status-off">
            {off.map(({ part, text, holds }) => (
              <li key={part}>
                {text}
                {holds && ` ${t('status.holds')}`}
              </li>
            ))}
          </ul>
          {help && <p>{help}</p>}
        </>
      )}
      {setup && <p>{setup.text}</p>}
      {setup?.command && <code className="status-command">{setup.command}</code>}
    </div>
  );
}
