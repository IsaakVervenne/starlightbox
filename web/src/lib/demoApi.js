// Takes the place of api.js in the demo (vite.config.js staticDemo): the same client, on plain files.
import demoTexts from './i18n/demo.js';
import { LANGUAGES } from './i18n.js';
import { SETTINGS_KEY, browserStorage, defaultSettings, withBlock, writeSettings } from './settings.js';
import { createStaticFetch, photoUrl } from './staticSource.js';

const DATA = './data/';

// Here and not in main.jsx: every module that asks for something imports this one first.
globalThis.fetch = createStaticFetch(DATA, globalThis.fetch.bind(globalThis));
for (const [code, texts] of Object.entries(demoTexts)) Object.assign(LANGUAGES[code].texts, texts);

// On a phone the panel would hide the map (components/DemoShell.css): folded, until the person says otherwise.
const storage = browserStorage();
if (matchMedia('(max-width: 760px)').matches && storage?.getItem(SETTINGS_KEY) === null) {
  writeSettings(storage, withBlock(defaultSettings(), 'panel', true));
}

export * from './api.js';
/** One file for both sizes. An `<img>` loads it itself, so this cannot go through `fetch`. */
export const thumbUrl = (uuid) => photoUrl(DATA, uuid);
