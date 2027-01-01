// Decodes the street-level map's tiles (ADR 0008) off the main thread: inflate when the bytes are still gzip
// (the dev stand-ins serve them plain, the API with Content-Encoding, which the browser undoes), read the vector
// tile, project and triangulate it (mapTileGeometry.js). The main thread fetches, so every request stays on the page's
// own origin and goes through the same cookie and the same test hooks as the rest of the app.
// { id, z, x, y, bytes } → { id, geo } or { id, geo: null } for a tile that cannot be read.
import { decodeTile } from './mvt.js';
import { MAP_LAYERS, buildTileGeometry, transferables } from './mapTileGeometry.js';

async function inflate(bytes) {
  if (bytes.length < 2 || bytes[0] !== 0x1f || bytes[1] !== 0x8b) return bytes;
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

self.onmessage = async ({ data: { id, z, x, y, bytes } }) => {
  try {
    const layers = decodeTile(await inflate(new Uint8Array(bytes)), MAP_LAYERS);
    const geo = buildTileGeometry(layers, z, x, y);
    self.postMessage({ id, geo }, transferables(geo));
  } catch (err) {
    // The tile's place, never its content: the tiles are public, but a log line stays short.
    console.warn('map tile', `${z}/${x}/${y}:`, err?.message ?? err);
    self.postMessage({ id, geo: null });
  }
};
