// Playing a video in the detail panel (docs/specs/api.md §14): its URL, starting and stopping an element,
// which keys the player keeps, and what to say when it does not play. No React and no module state, so video.test.js
// checks all of it without a browser.
import { ApiError, request } from './api.js';
import { liveMessage, t } from './i18n.js';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

const said = (key) => liveMessage({}, () => t(key));
/** What the panel says under a video that does not play. Read `.message` when it is shown: it follows the language. */
export const CHECKING = said('video.checking');
export const UNPLAYABLE = said('video.unplayable');
/** The API's messages that speak of a photo (api.md §2), said of a video. */
const OF_A_VIDEO = Object.freeze({
  unknown_asset: said('video.unknown_asset'),
  asset_gone: said('video.asset_gone'),
});

/** The URL of an asset's video. Throws for anything but a canonical id, as thumbUrl does. */
export function videoUrl(uuid) {
  if (!UUID.test(uuid)) throw new TypeError('videoUrl: not a canonical UUID');
  return `/api/video/${uuid}`;
}

/**
 * Loads `url` into the `<video>` and plays it. Call it from the click itself: Safari allows sound only then. Returns
 * the function that stops it. Taking the element out of the page is not enough for that: the browser goes on
 * downloading until the element is garbage collected, which holds one of the API's few video slots.
 */
export function startVideo(el, url) {
  el.src = url;
  // Refused (the browser's autoplay rules): the controls are there. A real failure also comes as an `error` event.
  el.play()?.catch(() => {});
  return () => {
    el.pause();
    el.removeAttribute('src');
    el.load();
  };
}

/**
 * Whether a key pressed in the player stays there: all of them, so 1–4, R and the arrows do not change the view behind
 * it (pages/Cloud.jsx listens on the window). Escape goes on and closes the panel, except in full screen, which it
 * ends.
 */
export function playerKeeps(key, fullscreen) {
  return key !== 'Escape' || fullscreen;
}

/** Whether the browser reads the file but cannot show its picture: some play only the sound of an HEVC video. */
export function hasNoPicture(el) {
  return el.videoWidth === 0 || el.videoHeight === 0;
}

/**
 * Why a video does not play: something with a `message` that says what to do. The element does not tell a missing
 * codec from an API that answered an error, so this asks for one byte. An expired session goes to the login page, as
 * everywhere. Null when `signal` was aborted.
 */
export async function failureOf(uuid, { signal, ask = request } = {}) {
  try {
    const res = await ask(videoUrl(uuid), { headers: { Range: 'bytes=0-0' }, signal });
    res.body?.cancel().catch(() => {});
    return signal?.aborted ? null : UNPLAYABLE;
  } catch (err) {
    if (signal?.aborted) return null;
    if (!(err instanceof ApiError)) throw err;
    return OF_A_VIDEO[err.code] ?? err;
  }
}
