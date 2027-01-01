import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './styles/base.css';
import App from './App.jsx';
import { watchSession } from './lib/api.js';
import { APP_NAME, pickLanguage, setLanguage } from './lib/i18n.js';
import { browserStorage, readSettings } from './lib/settings.js';

watchSession();

// Before the first text is drawn, so the page never shows another language first.
document.title = APP_NAME;
setLanguage(pickLanguage(readSettings(browserStorage()).general.language));

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
