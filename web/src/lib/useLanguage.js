import { useSyncExternalStore } from 'react';
import { language, onLanguage } from './i18n.js';

/** The language on screen; the component draws again when it changes. pages/Cloud.jsx and what it holds follow it. */
export const useLanguage = () => useSyncExternalStore(onLanguage, language);
