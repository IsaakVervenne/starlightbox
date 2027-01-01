// A CloudScene without a canvas or WebGL, so tests and the bench (npm run bench) run its real methods in Node.
// It calls the
// scene's own setup() with a stand-in renderer, so it cannot drift from the constructor. No render loop, no DOM
// events: frame() is never called, and the tests drive time, breathing and transitions by hand.
import { computeCrowding } from './crowding.js';
import { CloudScene } from './scene.js';

// The size the scene was tuned at ("about 2.2 px at 1500×1000" in scene.js).
export const HEADLESS_SIZE = { width: 1500, height: 1000 };

/**
 * @param {import('./scene.js').CloudSceneOptions & { width?: number, height?: number }} [opts]  scene options
 *   (reducedMotion, autoRotate, drift, …) plus the canvas size in CSS px; DPR 1
 * @returns {CloudScene}
 */
export function headlessScene({ width = HEADLESS_SIZE.width, height = HEADLESS_SIZE.height, ...options } = {}) {
  const s = Object.create(CloudScene.prototype);
  // Only getPixelRatio() and domElement.style are read outside the render path.
  const renderer = { getPixelRatio: () => 1, domElement: { style: {} } };
  s.setup(null, options, renderer, null, false);
  // resize() without the renderer and the container.
  s.sized = true;
  s.width = width;
  s.height = height;
  s.camera.aspect = width / height;
  s.applyViewOffset();
  s.updateScale();
  s.fitCamera();
  // applyBloom() would build the EffectComposer (WebGL) if bloom were on; headless keeps the uniforms only.
  s.applyMotionUniforms();
  return s;
}

/**
 * Feed a scene the way the page will (contracts.md §7): one index array for the points, the layout's anchors and
 * positions (no transition), the mask, and the crowd values the Worker would send (computed here, on the caller's
 * thread). Returns the index array, so a later setPoints() with it only changes colours and sizes.
 * @param {CloudScene} scene
 * @param {{ positions: Float32Array, colors: Float32Array, sizes: Float32Array, anchors?: object[],
 *   anchorColors?: Map<string, number[]>, mask?: Uint8Array }} data
 */
export function feed(scene, { positions, colors, sizes, anchors = [], anchorColors = null, mask = null }) {
  const n = positions.length / 3;
  const indices = Uint32Array.from({ length: n }, (_, i) => i);
  scene.setPoints(indices, colors, sizes);
  scene.setAnchors(anchors, { colors: anchorColors });
  scene.setTargets(positions, { duration: 0 });
  scene.setMask(mask || new Uint8Array(n).fill(1));
  scene.setCrowd(computeCrowding(positions, scene.mask, sizes));
  return indices;
}
