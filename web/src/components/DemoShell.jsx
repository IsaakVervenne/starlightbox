// Takes the place of Shell.jsx in the demo (vite.config.js staticDemo): the same regions, plus the label that says
// these are not somebody's photos. The label is a `.panel` in the shell, so the names on the map stay out of its way.
import { useEffect, useState } from 'react';
import { getJson } from '../lib/api.js';
import { t } from '../lib/i18n.js';
import { SEARCHES } from '../lib/staticSource.js';
import Shell from './Shell.jsx';
import './DemoShell.css';

/** Types `query` in the search box and sends it, as a person would: the box keeps its own state. */
function searchFor(query) {
  const field = document.querySelector('.search-field');
  if (!field) return;
  // React listens to the native setter, not to a value it set itself.
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(field, query);
  field.dispatchEvent(new Event('input', { bubbles: true }));
  field.form.requestSubmit();
}

function DemoLabel({ ready }) {
  const [searches, setSearches] = useState([]);
  useEffect(() => {
    let alive = true;
    getJson(SEARCHES).then(
      (list) => alive && setSearches(list),
      (err) => console.warn('searches:', err?.code ?? err),
    );
    return () => {
      alive = false;
    };
  }, []);
  return (
    <aside className="panel demo-label">
      <strong>{t('demo.label')}</strong>
      <a href="credits.html" target="_blank" rel="noopener">
        {t('demo.credits')}
      </a>
      {ready && searches.length > 0 && (
        <label>
          {t('demo.search')}
          {/* Always back on its first line, so the same search can be chosen again. */}
          <select className="select" value="" onChange={(e) => searchFor(e.target.value)}>
            <option value="" disabled>
              {t('demo.choose', { n: searches.length })}
            </option>
            {searches.map((q) => (
              <option key={q}>{q}</option>
            ))}
          </select>
        </label>
      )}
    </aside>
  );
}

export default function DemoShell({ overlay, ...slots }) {
  return (
    <Shell
      {...slots}
      overlay={
        <>
          {overlay}
          <DemoLabel ready={Boolean(slots.top)} />
        </>
      }
    />
  );
}
