// The version of this build and the addresses outside the app it links to: settings of the build
// (scripts/links.mjs). Node runs parts of src/ without Vite (scripts/bench/); there they are empty.
/* global __APP_VERSION__, __SOURCE_URL__, __MAP_COPYRIGHT_URL__ */
export const VERSION = typeof __APP_VERSION__ === 'string' ? __APP_VERSION__ : '';
/** Where the source code is; '' when the build does not say. */
export const SOURCE_URL = typeof __SOURCE_URL__ === 'string' ? __SOURCE_URL__ : '';
/** What the credit on the map opens. */
export const MAP_COPYRIGHT_URL = typeof __MAP_COPYRIGHT_URL__ === 'string' ? __MAP_COPYRIGHT_URL__ : '';
/** The licence texts of the libraries in this build (scripts/licences.mjs). */
export const LICENCES_URL = '/licences.txt';
