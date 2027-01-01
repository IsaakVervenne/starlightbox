// The foot of the settings window: the source code of this version, and the licences of what it is built from. AGPL-3.0
// (section 13) asks for the first. Nothing at all when the build has no source address (lib/links.js).
import { t } from '../lib/i18n.js';
import { LICENCES_URL, SOURCE_URL, VERSION } from '../lib/links.js';
import './SourceLinks.css';

export default function SourceLinks() {
  if (!SOURCE_URL) return null;
  return (
    <p className="source-links">
      <a href={SOURCE_URL} target="_blank" rel="noreferrer">
        {t('about.source', { version: VERSION })}
      </a>
      <a href={LICENCES_URL} target="_blank" rel="noopener">
        {t('about.licences')}
      </a>
    </p>
  );
}
