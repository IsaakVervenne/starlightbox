// The WebGL scene of the cloud, built for photos and tens of thousands of points:
// - Crowding is not computed here: crowding.js does it (in the Worker) and setCrowd() hands it in, because it is far
//   too slow for this thread at tens of thousands of points.
// - pick() uses a grid on the target positions (pickGrid.js) with the drift and breathing added to the search
//   radius; same answer as looping over every point, which stays as pickBrute() for transitions (points are
//   between their places then).
// - updateNebulaVisibility() finds each point's nebula through a grid of the nebula spheres (one pass over the
//   points); labelSpots() skips its scan when every point is shown and otherwise asks the point grid; measureFit()
//   hands fitCamera() a sample of at most FIT_SAMPLE points plus the extreme ones instead of every point.
// - Drift and breathing are off above DRIFT_MAX_SHOWN shown points; camera.near follows the camera's distance
//   (updateDepthRange).
// - Bloom is off by default; the page decides. The scene never switches bloom off by itself; it reports its frame rate
//   instead (onFps(), `fps`).
// - setEmphasis(indices | null, look) and fitTo(indices) serve search and "Similar photos"; centerOn(index) and a
//   marker on each emphasised point (a solid core in a crisp ring) make a few hits among tens of thousands of stars show.
// - setPoints() takes one stable array of length n per snapshot (the point indices), never Point objects
//   (contracts.md §7). It only reads its length and whether it is the same array as last time.
// - The constructor's state is in setup(), so headless.js can build a scene without WebGL.
// - Photos take the place of stars when the camera comes close: photoQuads.js holds them, in a scene of its own drawn
//   after the stars (after the bloom, when it is on); pick() asks it first.
//
// The WebGL scene of the cloud: every photo a glowing point on black. Plain three.js (no r3f).
//
// The page owns the data and the layouts; the scene only draws what it is given and reports what
// the pointer is over. It owns its own canvas (appended to the container and removed again by
// dispose()), so React StrictMode's mount → unmount → mount makes two independent scenes and the
// first one leaves nothing behind.
//
// Positions live on the CPU as well as on the GPU: transitions are eased on the CPU (a few
// thousand points is cheap), which keeps screen-space picking exact while points move. The idle
// drift ("breathing") runs in the vertex shader, and pick() computes the same offset on the CPU.
//
// The look: each point is a crisp micro-dot with a soft halo; the halo
// fades where points crowd (a per-point local density), so a dense cluster keeps visible dots and
// its colour instead of turning into a white blob. Clusters get a faint dark-violet nebula behind
// them, far points are dimmer, and bloom (when on) only catches the densest cores.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
import { LAYOUT_RADIUS, isMuted } from '../contracts.js';
import { spreadSpot } from '../layouts/map.js';
import { hashString } from '../random.js';
import { CROWD_RADIUS, densityOf } from './crowding.js';
import { MAP_CLUSTER_CELL_PX, buildMapClusters, snapCellSize } from './mapClusters.js';
import { MapLines } from './mapLines.js';
import { MapTiles } from './mapTiles.js';
import { MAX_QUADS, PhotoQuads } from './photoQuads.js';
import { PointGrid, SphereGrid } from './pickGrid.js';

// The size of a point of size 1 in world units: about 14 CSS px for the whole sprite (core + halo)
// at the default distance. The page's sizes multiply it.
const BASE_SIZE = 4.2;
// Never draw a sprite larger than this many CSS pixels, however close the camera gets.
const MAX_SPRITE_PX = 64;
const FOV = 45;
export const DIM_ALPHA = 0.3; // the rest, while a point is highlighted or others are emphasised: dimmed, still readable
// The emphasised points (setEmphasis) while one point is highlighted: a little below it.
export const EMPHASIS_ALPHA = 0.9;
// The nebulae while a point is highlighted or others are emphasised, unless setEmphasis() is given a darker look.
export const NEBULA_DIM = 0.35;
// The emphasis markers: never larger than this many CSS px.
const MARK_MAX_PX = 64;
const FADE_PER_S = 7; // how fast alpha follows its target (mask, highlight): 1 − e^(−7t)
export const DRIFT = 0.55; // world units each point wanders around its place when idle
const BREATH = 0.006; // the whole cloud swells and shrinks by this fraction, slowly
const BREATH_HZ = 0.42; // rad/s of that swell
// Above this many shown points the drift and the breathing stay off: at 50k they cost a vertex-shader
// sine per point per frame and a redraw of every frame, for a motion nobody sees in a crowd that dense.
export const DRIFT_MAX_SHOWN = 30000;
// How near the camera may come to its target. On *Map* the camera
// goes much closer (MAP_MIN_DISTANCE) so places in one town can be told apart (100 m ≈ 40 px at 1000 px height).
// camera.near follows the distance (updateDepthRange).
export const MIN_DISTANCE = 0.5;
export const MAP_MIN_DISTANCE = 0.002;
// A crowded Map spot opened by the wheel at the closest zoom: its photos start this many CSS px apart, so a
// spot of 1,000+ photos fits on screen as small photos, and the wheel then spreads them up to SPOT_MAX_SPACING_PX
// apart (the photos grow with their spacing, photoQuads.js). The camera stays at MAP_MIN_DISTANCE meanwhile: there one
// float32 step of a position is already about 1 px (Map's coordinates are up to ~80 world units), so a closer camera
// would shake the photos. Spreading the spot apart in world space keeps every step far above that.
export const SPOT_WHEEL_SPACING_PX = 24;
export const SPOT_CLICK_SPACING_PX = 72;
export const SPOT_MAX_SPACING_PX = 200;
// An opened spot closes again once the camera is this many times as far as when it opened: the spot is then
// drawn at half its opening size or less, and the view is clearly wider than it.
export const SPOT_CLOSE_ZOOM = 2;
// Wheel-in at the closest zoom opens the cluster whose photo is within this many CSS px of the pointer.
const SPOT_WHEEL_REACH_PX = 60;
export const MAX_DISTANCE = 1200;
/** Default wheel zoom speed multiplier: matches cloudState.js ZOOM_SPEEDS[DEFAULT_ZOOM]. */
export const DEFAULT_ZOOM_SPEED = 4.5;
const WHEEL_LINE_PX = 32; // DOM_DELTA_LINE → CSS px
const WHEEL_MAX_PX = 300; // cap a single event spike so momentum bursts stay controllable
const ZOOM_RATE = 20; // exponential smoothing per second (~90 % of a notch in 115 ms)
// The device pixel ratio while photos are drawn, at most: a full-screen photo view at 2 is a lot of fill.
export const PHOTO_PIXEL_RATIO = 1.5;
const CALM_PER_S = 2; // how fast the drift and the breathing settle when photos appear: 1 − e^(−2t)
// camera.near is the camera's distance to its target / 200, at least this (lower on Map for MAP_MIN_DISTANCE).
const NEAR_MIN = 0.01;
const MAP_NEAR_MIN = 0.00001;
// fitCamera() and fitWithLabels() frame at most this many points (a stride sample plus the extreme ones per axis
// and diagonal): their cost is points × view directions, and FIT_MARGIN leaves room for a point the sample missed.
export const FIT_SAMPLE = 2000;
// The frame rate the scene reports (onFps): smoothed over about this many seconds, reported at most this often (ms).
const FPS_TAU = 1;
const FPS_REPORT_MS = 500;
const DEPTH_FADE = 0.55; // the far side of the layout drawn at 45 % of the near side's strength
const NEBULA_SPREAD = 2.3; // a nebula's diameter, in its cluster's radii
const INTRO = { duration: 2300, stagger: 1500 };
// Bloom: the dense cores and the brightest dots get a visible glow; the coarse mips stay off, so
// the many dots never add up to a grey haze (0.45 / 0.85 with all mips washed the colours out).
const BLOOM = { strength: 0.42, threshold: 0.84, factors: [1.0, 0.7, 0.26, 0.0, 0.0] };
// Framing: the fitted sphere gets this much room around it, and the top of the free area keeps a
// band of CSS px for the labels that sit above their anchor (a solo cluster's
// name), so neither touches the edge of the canvas.
const FIT_MARGIN = 1.15;
const LABEL_BAND = 44;
// While the pointer rests on the canvas and the cloud moves under it (auto-rotate, drift, a
// transition), the point under it is picked again at most this often (ms).
const REPICK_MS = 90;
// The hover card follows its point while the camera or the points move: it is told the new spot
// when that is HOVER_STEP CSS px away, at most every HOVER_MS, and once more when the move ends.
const HOVER_STEP = 2;
const HOVER_MS = 50;
const UP = new THREE.Vector3(0, 1, 0);
// The core (the crisp dot) has a diameter proportional to the point's size, so a size reads at a
// glance: the page sends SIZE_MIN (0.7) up to SIZE_MIN × the Size contrast (lib/sizes.js,
// 8× by default, 12× at most), 1 for "Same size". One unit of size is `frac` × the sprite's CSS px per
// unit at the camera's focus distance (about 2.2 px at 1500×1000), kept within unitMin..unitMax
// so zooming changes all dots alike and never flattens the ratio. Nearer or farther points scale
// by √ of the perspective only, so depth does not drown the size. Crowding dims cores and
// shrinks halos, never a core's diameter.
const CORE = { frac: 0.13, unitMin: 1.2, unitMax: 3.0, unitMaxNear: 5.2, minPx: 1.0, hiScale: 1.8, hiMinPx: 7.0 };
// Screen-space span (CSS px) of CROWD_RADIUS where world-space crowding and global density dimming relax as the
// camera zooms in. In the overview and halfway in, dense cluster cores still overlap heavily (crowdPx ≤ 48 px, near =
// 0); closer up stars separate on screen and both relax smoothly (up to 150 px) so stars stay bright and readable.
const ZOOM_NEAR_MIN_PX = 48;
const ZOOM_NEAR_MAX_PX = 150;
const smoothstep = (edge0, edge1, x) => {
  const t = Math.max(0, Math.min(1, (x - edge0) / (edge1 - edge0)));
  return t * t * (3 - 2 * t);
};
// The halo (the sprite around the core) grows with the size up to this size only; above it only the
// core grows. With the stronger size contrast the halo of a dot of size 5.6 would be twice as
// wide as at 2.8 and four times the light, and piles of large dots merged into one glare.
const HALO_MAX = 2.8;
// The sprite stays at least this many times the core's diameter, so the core's crisp edge and a
// little halo always fit, also when the camera is far and the core is at its floor.
const CORE_ROOM = 1.6;
// A large dot's core never fades below this gain, however crowded: the crowding counts large
// dots with the square of their size, so at a strong size contrast every large dot counted as
// crowded and the largest dots drew as the faintest discs. A small dot in the densest spot keeps
// about 0.32, so a large dot (with many times its area) reads at least as clearly as a small one.
// Not higher: a pile of 36 equally large dots went white at 0.55. The
// large core still dims in a crowd down to this floor, and its halo keeps dimming.
const BIG_CORE_FLOOR = 0.4;
// The framing leaves room for the text of a margin label (align 'left' or 'right'): about this many
// CSS px per character plus a gap, at most this share of the free width (on a phone a
// longer one would run past the right edge and be culled).
const LABEL_CHAR_PX = 6.5;
const LABEL_ROOM_PAD = 16;
const LABEL_ROOM_MAX = 0.45;
// Below this free width (CSS px) a flat view also leaves that room; a wider one keeps its 2D framing
// exactly as it was, its margins already hold the labels.
const LABEL_ROOM_NARROW = 700;
// The default 3D view: a little from the right and above (yaw ≈ 10°, pitch ≈ 17°).
const VIEW_DIR = [0.18, 0.32, 1];
const glslFloat = (x) => x.toFixed(3);

/**
 * The core diameter in CSS px, as the vertex shader computes it: `size` the point's size, `focus` the camera's
 * distance to its target, `depth` the point's, `density` the uDensity uniform, `proj` CSS px per world unit at
 * distance 1, `starScale` the pointScale multiplier. `forceNear` pins zoom relaxation to 1 for conservative ray
 * bounds in pick() (otherwise coreDiameter * depth dips briefly across the smoothstep).
 */
function coreDiameter(size, focus, depth, density, proj, starScale, forceNear = false) {
  const safeDepth = Math.max(depth, 0.001);
  const safeFocus = Math.max(focus, 0.001);
  const crowdPx = (CROWD_RADIUS * proj) / safeDepth;
  const near = forceNear ? 1 : smoothstep(ZOOM_NEAR_MIN_PX, ZOOM_NEAR_MAX_PX, crowdPx);
  const unitMax = CORE.unitMax + (CORE.unitMaxNear - CORE.unitMax) * near;
  const unit = Math.min(unitMax, Math.max(CORE.unitMin, ((BASE_SIZE * proj) / safeFocus) * CORE.frac)) * starScale;
  const densMix = density + (1 - density) * near;
  const persp = Math.sqrt(safeFocus / safeDepth);
  return Math.max(CORE.minPx, unit * persp * (0.88 + 0.12 * densMix) * size);
}

// The idle drift of a point with seed s at time t: three slow sines with seeded phases. The same
// formula is in the vertex shader; driftInto() mirrors it for picking.
const DRIFT_GLSL = /* glsl */ `
  vec3 driftOf(float s, float t) {
    float a = s * 6.2831853;
    return vec3(sin(t * 0.53 + a * 3.0), sin(t * 0.41 + a * 5.0 + 1.3), sin(t * 0.47 + a * 7.0 + 2.1));
  }
`;

// sRGB → linear with the curve's linear toe. pow(x, 2.2) crushed faint values (a halo's skirt, a
// nebula at a few %) to almost nothing, so with bloom on the glow thinned out and dense dots
// alone were left to bloom white.
const TO_LINEAR_GLSL = /* glsl */ `
  vec3 toLinear(vec3 c) {
    return mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(vec3(0.04045), c));
  }
`;

const VERTEX = /* glsl */ `
  attribute float aSize;
  attribute float aAlpha;
  attribute vec3 aColor;
  attribute float aSeed;     // 0..1 per point: the phase of its drift
  attribute float aDensity;  // 0..1: how crowded its neighbourhood is
  uniform float uScale;      // world size → CSS px at distance 1 (projection), × pointScale
  uniform float uProj;       // CSS px per world unit at distance 1 (without pointScale)
  uniform float uStarScale;  // "Star size" multiplier (options.pointScale)
  uniform float uPixelRatio;
  uniform float uMaxPx;
  uniform float uTime;
  uniform float uDrift;      // world units; 0 = still
  uniform float uBreath;     // the swell of the whole cloud now (a factor around 1)
  uniform vec2 uDepthRange;  // camera distance where the far fade starts and where it is full
  uniform float uDepthFade;
  uniform float uDensity;    // 1 up to ~1500 visible points, less above
  uniform float uFloor;      // 1 up to ~1500 visible points, 0 at ~10k: how much the gain floors hold
  uniform float uHi;         // 1 for the highlighted point drawn on top: a larger core
  uniform float uHiCore;     // that point's own size: its core is sized from it, not from aSize
  uniform float uFocus;      // the camera's distance to its target (world units)
  varying vec3 vColor;
  varying float vAlpha;
  varying float vCore;       // the core's radius, as a fraction of the sprite's radius
  varying float vEdge;       // one device pixel, in the same unit
  varying vec2 vGain;        // core and halo strength after the crowding
  varying float vCrowd;
  varying float vHaloDens;   // global density factor for the halo, relaxed when zoomed in
  varying float vBig;        // 0 up to size 1.5, 1 at 2.8: how much a large dot's core is shaded
  ${DRIFT_GLSL}
  void main() {
    vec3 p = position * uBreath + driftOf(aSeed, uTime) * uDrift;
    vec4 mv = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mv;
    float depth = max(-mv.z, 0.001);
    // Zoom relaxation: in the overview CROWD_RADIUS spans ~10-14 px so crowding and density keep clusters from
    // turning white; close up stars separate on screen and both relax smoothly so stars stay readable.
    float crowdPx = ${glslFloat(CROWD_RADIUS)} * uProj / depth;
    float near = smoothstep(${glslFloat(ZOOM_NEAR_MIN_PX)}, ${glslFloat(ZOOM_NEAR_MAX_PX)}, crowdPx);
    float densMix = mix(uDensity, 1.0, near);
    float effFloor = mix(uFloor, 1.0, near);
    // The core's diameter follows the size (see CORE in scene.js; coreDiameter() is its CPU twin). Multiplying by
    // uStarScale after clamping the base unit keeps the "Star size" slider visible across its whole range.
    float focus = max(uFocus, 0.001);
    float unitMax = mix(${glslFloat(CORE.unitMax)}, ${glslFloat(CORE.unitMaxNear)}, near);
    float unit = clamp(${glslFloat(BASE_SIZE)} * uProj / focus * ${glslFloat(CORE.frac)}, ${glslFloat(CORE.unitMin)}, unitMax) * uStarScale;
    float coreSize = mix(aSize, uHiCore, uHi);
    float corePx = max(${glslFloat(CORE.minPx)}, unit * sqrt(focus / depth) * mix(0.88, 1.0, densMix) * coreSize);
    corePx = mix(corePx, max(corePx * ${glslFloat(CORE.hiScale)}, ${glslFloat(CORE.hiMinPx)}), uHi);
    // The halo grows with the size up to HALO_MAX (the highlighted point's sprite is sized by highlight()).
    float haloSize = mix(min(aSize, ${glslFloat(HALO_MAX)}), aSize, uHi);
    float px = haloSize * uScale / depth;
    // A sprite below ~2.5 CSS px aliases into flicker: keep it there and fade it instead.
    float fade = clamp(px / 2.5, 0.0, 1.0);
    px = clamp(max(px, corePx * ${glslFloat(CORE_ROOM)}), 2.5, uMaxPx);
    gl_PointSize = px * uPixelRatio;
    float radiusPx = px * uPixelRatio * 0.5;
    // Inside the sprite, with room for the halo.
    vCore = min(corePx / px, 0.8);
    vEdge = 1.0 / max(radiusPx, 1.0);
    float far = smoothstep(uDepthRange.x, uDepthRange.y, depth);
    vColor = aColor;
    vAlpha = aAlpha * fade * (1.0 - uDepthFade * far);
    // A crowded point: in the overview and halfway in, its halo fades and its core dims further (down to 0.13 at crowd
    // = 1) so tight large-library clusters stay coloured instead of blowing out to one white spot; close up crowding relaxes.
    float crowd = aDensity * (1.0 - uHi) * (1.0 - 0.65 * near);
    vCrowd = crowd;
    vHaloDens = mix(0.55, 1.0, densMix);
    float coreGain = 1.0 - mix(0.87, 0.45, effFloor) * crowd;
    float haloFloor = 0.18 * effFloor;
    float haloGain = haloFloor + (1.0 - haloFloor) * pow(1.0 - crowd, 1.6);
    float big = mix(max(aSize / 1.5, 1.0), 1.0, uHi);
    float bigCore = mix(max(aSize, 1.0), 1.0, uHi);
    // The halo only grew up to HALO_MAX, so it is dimmed for that size; the core for its own.
    float bigHalo = mix(max(min(aSize, ${glslFloat(HALO_MAX)}), 1.0), 1.0, uHi);
    coreGain *= pow(min(bigCore, 2.0), -0.8 * crowd);
    // No dimming by size alone (a lone large dot is as solid as a small one), and in a crowd a
    // large core stops at BIG_CORE_FLOOR, so the largest dots never read as the faintest discs.
    float bigness = clamp((aSize - 1.0) / 1.5, 0.0, 1.0) * (1.0 - uHi);
    coreGain = max(coreGain, ${glslFloat(BIG_CORE_FLOOR)} * bigness);
    haloGain /= mix(bigHalo, bigHalo * bigHalo, crowd);
    vBig = clamp((big - 1.0) / 0.87, 0.0, 1.0);
    // Higher sparse-star floor (0.70) makes field stars and loose clusters easier to see while the
    // steeper crowding curve above keeps dense cores from turning white.
    vGain = vec2(coreGain * mix(0.70, 1.0, densMix) + uHi * 0.3, haloGain * (1.0 + uHi * 1.5));
    if (aAlpha < 0.003) gl_Position = vec4(2.0, 2.0, 2.0, 1.0); // hidden: off screen, no fragments
  }
`;

const FRAGMENT = /* glsl */ `
  uniform float uBrightness; // "Brightness" multiplier (options.brightness)
  uniform float uLinearOut;  // 1 with bloom: OutputPass encodes to sRGB, so hand it linear values
  varying vec3 vColor;
  varying float vAlpha;
  varying float vCore;
  varying float vEdge;
  varying vec2 vGain;
  varying float vCrowd;
  varying float vHaloDens;
  varying float vBig;
  ${TO_LINEAR_GLSL}
  void main() {
    vec2 c = gl_PointCoord - 0.5;
    float d = length(c) * 2.0;              // 0 at the centre, 1 at the sprite's edge
    if (d > 1.0) discard;
    // A crisp disc with an edge one device pixel wide, whatever the sprite's size.
    float core = 1.0 - smoothstep(vCore - vEdge, vCore + vEdge, d);
    // A large core is solid in its middle and soft towards its rim, so two that overlap
    // still show two centres and add up to a lens, not a white blob. Small dots (vBig 0) stay flat.
    float r = d / max(vCore, 0.001);
    core *= 1.0 - 0.55 * vBig * smoothstep(0.45, 1.0, r);
    // Soft glow: a tight falloff around the core and a faint wide skirt, 0 at the sprite's edge.
    float halo = (exp(-d * d * 18.0) * 0.42 + exp(-d * d * 4.5) * 0.1) * (1.0 - d * d);
    // Linear output: halos that overlap add up in linear light, where a faint value counts for
    // less than in sRGB, so the same halos would look a little thinner with bloom on. Lift them.
    float haloGain = mix(1.0, 1.2, uLinearOut);
    float a = min((core * 0.95 * vGain.x + halo * vHaloDens * vGain.y * haloGain) * vAlpha * uBrightness, 1.0);
    // A touch of white in the very centre makes the core read as a light, not a disc; not in a
    // crowd, where the touches would add up to white.
    vec3 col = mix(vColor, vec3(1.0), core * 0.10 * (1.0 - vCrowd));
    vec3 rgb = col * a;
    if (uLinearOut > 0.5) rgb = toLinear(rgb);
    gl_FragColor = vec4(rgb, a);
  }
`;

// The nebulae: one large, very faint sprite per cluster anchor (a dark-violet glow).
const NEBULA_VERTEX = /* glsl */ `
  attribute float aSize;     // diameter, world units
  attribute float aAlpha;
  attribute vec3 aColor;
  uniform float uScale;      // CSS px per world unit at distance 1
  uniform float uPixelRatio;
  uniform float uBreath;
  uniform float uOpacity;
  varying vec3 vColor;
  varying float vAlpha;
  void main() {
    vec4 mv = modelViewMatrix * vec4(position * uBreath, 1.0);
    gl_Position = projectionMatrix * mv;
    float px = aSize * uScale / max(-mv.z, 0.001);
    gl_PointSize = min(px, 1600.0) * uPixelRatio;
    vColor = aColor;
    vAlpha = aAlpha * uOpacity;
  }
`;

const NEBULA_FRAGMENT = /* glsl */ `
  uniform float uLinearOut;
  varying vec3 vColor;
  varying float vAlpha;
  ${TO_LINEAR_GLSL}
  void main() {
    vec2 c = gl_PointCoord - 0.5;
    float d2 = dot(c, c) * 4.0;
    if (d2 > 1.0) discard;
    float a = exp(-d2 * 3.2) * (1.0 - d2) * vAlpha;
    vec3 rgb = vColor * a;
    if (uLinearOut > 0.5) rgb = toLinear(rgb);
    gl_FragColor = vec4(rgb, a);
  }
`;

// The emphasis markers: one sprite per emphasised point, drawn over the stars at a fixed size on screen, so a hit
// reads at overview zoom whatever the crowd around it. A star's core stays within about 10 CSS px however close the
// camera comes (CORE), so a fixed ring always goes round it; growing with the halo made rings of 100 px close up. A
// solid core in the star's colour lifted toward white, and a white ring, each with a thin dark rim: crisp on black and
// on a bright cluster alike. Normal (premultiplied) blending, not added: added white over a white cluster core would
// vanish into it.
const MARK_VERTEX = /* glsl */ `
  attribute float aAlpha;
  attribute vec3 aColor;
  attribute float aSeed;
  uniform float uPixelRatio;
  uniform float uTime;
  uniform float uDrift;
  uniform float uBreath;
  uniform float uMarkPx;     // the marker's diameter, CSS px
  varying vec3 vColor;
  varying float vAlpha;
  varying float vR;          // the sprite's radius, device px
  ${DRIFT_GLSL}
  void main() {
    vec3 p = position * uBreath + driftOf(aSeed, uTime) * uDrift;
    vec4 mv = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mv;
    gl_PointSize = uMarkPx * uPixelRatio;
    vR = uMarkPx * uPixelRatio * 0.5;
    vColor = aColor;
    vAlpha = aAlpha;
    if (aAlpha < 0.003) gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
  }
`;

const MARK_FRAGMENT = /* glsl */ `
  uniform float uPixelRatio;
  uniform float uLinearOut;
  varying vec3 vColor;
  varying float vAlpha;
  varying float vR;
  ${TO_LINEAR_GLSL}
  // 1 inside |x| < w, 0 outside, with an edge one device pixel wide.
  float band(float x, float w) { return 1.0 - smoothstep(w - 0.5, w + 0.5, abs(x)); }
  void main() {
    float r = length(gl_PointCoord - 0.5) * 2.0 * vR;   // device px from the centre
    if (r > vR) discard;
    float dpr = uPixelRatio;
    float ringAt = vR - 2.5 * dpr;
    float coreR = max(2.0 * dpr, vR * 0.3);
    float ring = band(r - ringAt, 0.9 * dpr);
    float core = band(r, coreR);
    // The dark rims: wider than what they back, alpha only.
    float rim = max(band(r - ringAt, 2.1 * dpr), band(r, coreR + 1.2 * dpr));
    vec3 coreCol = mix(vColor, vec3(1.0), 0.35);
    vec3 col = mix(coreCol * core, vec3(0.96), ring);
    float a = max(max(ring, core), rim * 0.6) * vAlpha;
    vec3 rgb = col * vAlpha;
    if (uLinearOut > 0.5) rgb = toLinear(rgb);
    gl_FragColor = vec4(rgb, a);
  }
`;

/** The CPU twin of driftOf() in the shader: adds the drift of seed s at time t × amp to out[0..2]. */
function driftInto(out, s, t, amp) {
  const a = s * 6.2831853;
  out[0] += Math.sin(t * 0.53 + a * 3.0) * amp;
  out[1] += Math.sin(t * 0.41 + a * 5.0 + 1.3) * amp;
  out[2] += Math.sin(t * 0.47 + a * 7.0 + 2.1) * amp;
  return out;
}

/** A well-mixed 0..1 number for point i (its drift phase, its spot in the intro cloud). */
const hash01 = (i, salt = 0) => {
  let h = Math.imul(i + 1, 0x9e3779b1) ^ Math.imul(salt + 1, 0x85ebca6b);
  h ^= h >>> 15;
  h = Math.imul(h, 0x2c1b3c6d);
  h ^= h >>> 12;
  return (h >>> 0) / 4294967296;
};

/**
 * A starting view { yaw, pitch } in degrees with finite numbers (pitch kept within ±85°, where the
 * orbit controls still know which way is up), or null.
 */
export function cleanView(v) {
  if (!v || !Number.isFinite(v.yaw) || !Number.isFinite(v.pitch)) return null;
  return { yaw: v.yaw, pitch: Math.max(-85, Math.min(85, v.pitch)) };
}

/** The unit vector from the target towards the camera for a view in degrees. */
export function viewDirection(view) {
  if (!view) {
    const l = Math.hypot(...VIEW_DIR);
    return VIEW_DIR.map((c) => c / l);
  }
  const y = (view.yaw * Math.PI) / 180;
  const p = (view.pitch * Math.PI) / 180;
  return [Math.cos(p) * Math.sin(y), Math.sin(p), Math.cos(p) * Math.cos(y)];
}

/** The CSS px of room a margin label's text needs beside its spot: + to the right, − to the left. */
function labelRoom(text, align) {
  if (align !== 'left' && align !== 'right') return 0;
  const px = LABEL_ROOM_PAD + LABEL_CHAR_PX * String(text || '').length;
  return align === 'left' ? px : -px;
}

/** Insets in CSS px, each a finite number ≥ 0. */
function cleanInsets(v) {
  const out = { left: 0, right: 0, top: 0, bottom: 0 };
  if (v && typeof v === 'object') {
    for (const k of Object.keys(out)) out[k] = Number.isFinite(v[k]) ? Math.max(0, v[k]) : 0;
  }
  return out;
}

/**
 * Insets for setOptions({ insets }) from the boxes of HTML laid over the canvas ({ x, y, w, h },
 * CSS px relative to the canvas): a box that hugs a side and spans most of the other direction
 * covers that side (a side panel, a docked detail panel, a bottom sheet); small floating boxes
 * (a histogram in a corner) are left out, the cloud may pass under those.
 * @param {{ x: number, y: number, w: number, h: number }[]} rects
 * @param {number} width
 * @param {number} height
 */
export function insetsFromRects(rects, width, height) {
  const out = { left: 0, right: 0, top: 0, bottom: 0 };
  for (const r of rects || []) {
    if (!(r && r.w > 0 && r.h > 0)) continue;
    const tall = r.h >= height * 0.5;
    const wide = r.w >= width * 0.5;
    const right = r.x + r.w;
    const bottom = r.y + r.h;
    if (wide && bottom >= height - 2 && r.y > height * 0.2) out.bottom = Math.max(out.bottom, height - r.y);
    else if (wide && r.y <= 2 && bottom < height * 0.8) out.top = Math.max(out.top, bottom);
    else if (tall && r.x <= width * 0.25 && right < width * 0.75) out.left = Math.max(out.left, right);
    else if (tall && right >= width * 0.75 && r.x > width * 0.25) out.right = Math.max(out.right, width - r.x);
  }
  return out;
}

/** The WebGL renderer name string (unmasked when available), or 'unknown'. */
function glRendererName(renderer) {
  try {
    const gl = renderer.getContext();
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    return String(gl.getParameter(ext ? ext.UNMASKED_RENDERER_WEBGL : gl.RENDERER) || 'unknown');
  } catch {
    return 'unknown';
  }
}

/** Whether WebGL runs on the CPU (SwiftShader, llvmpipe...): then bloom stays off unless asked. */
function softwareRenderer(renderer) {
  return /swiftshader|llvmpipe|softpipe|software|basic render/i.test(glRendererName(renderer));
}

const easeInOutCubic = (x) => (x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);
const easeOutCubic = (x) => 1 - Math.pow(1 - x, 3);

/**
 * The loop's frame rate, smoothed (exponentially, time constant FPS_TAU s), for the page's fps counter. Pure: fed
 * the requestAnimationFrame timestamps. A gap (a hidden tab, a stop) is skipped with reset().
 */
export class FpsMeter {
  constructor({ tau = FPS_TAU, reportMs = FPS_REPORT_MS } = {}) {
    this.tau = tau;
    this.reportMs = reportMs;
    this.reset();
  }

  reset() {
    this.last = null;
    this.fps = null;
    this.reported = -Infinity;
  }

  /** One frame at `now` (ms). Returns the smoothed fps when a report is due (every reportMs), else null. */
  tick(now) {
    const last = this.last;
    this.last = now;
    if (last === null || !(now > last)) return null;
    const dt = (now - last) / 1000;
    const inst = 1 / dt;
    this.fps = this.fps === null ? inst : this.fps + (inst - this.fps) * (1 - Math.exp(-dt / this.tau));
    if (now - this.reported < this.reportMs) return null;
    this.reported = now;
    return this.fps;
  }
}

/**
 * @typedef {object} CloudSceneOptions
 * @property {boolean} [reducedMotion]  transitions jump to their end; no auto-rotate, drift or intro
 * @property {boolean} [autoRotate]     the 3D view turns slowly by itself (default: on unless reducedMotion)
 * @property {boolean|'auto'} [bloom]   'auto': on, except on a software renderer or a small screen
 * @property {number} [pointScale]      "Star size" multiplier (default 1)
 * @property {number} [brightness]      "Brightness" multiplier (default 1)
 * @property {number} [photoShow]       "Show photos" multiplier (> 1 = sooner, default 1)
 * @property {number} [photoSize]       "Photo size" multiplier (default 1)
 * @property {number} [zoomSpeed]       wheel zoom speed multiplier (default DEFAULT_ZOOM_SPEED)
 * @property {boolean} [drift]          idle drift and breathing (default: on unless reducedMotion)
 * @property {boolean} [nebula]         a faint glow behind each cluster anchor (default on)
 * @property {boolean} [depthFade]      far points dimmer (default on)
 * @property {{ left?: number, right?: number, top?: number, bottom?: number }} [insets]
 *   CSS px of the container covered by HTML (the panel, a docked detail panel, a bottom sheet):
 *   the camera frames and centres the layout in the rest
 * @property {2|3} [dims]               2: the camera looks straight at the plane z = 0
 * @property {{ yaw: number, pitch: number }|null} [view]  the starting 3D view in degrees (yaw 0,
 *   pitch 0: straight from the front; yaw 90: from the right side); null: the default view
 */

export class CloudScene {
  /**
   * @param {HTMLElement} container  the scene appends its own canvas here and fills it
   * @param {CloudSceneOptions} [options]
   */
  constructor(container, options = {}) {
    const renderer = new THREE.WebGLRenderer({ antialias: false, alpha: false, powerPreference: 'high-performance' });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setClearColor(0x000000, 1);
    const canvas = renderer.domElement;
    canvas.style.display = 'block';
    canvas.style.width = '100%';
    canvas.style.height = '100%';
    canvas.style.touchAction = 'none';
    canvas.setAttribute('data-cloud-canvas', '1');
    // Focusable from code, never a Tab stop: a page that closes an overlay (the detail panel) gives the focus back
    // here.
    canvas.tabIndex = -1;
    container.appendChild(canvas);
    this.setup(container, options, renderer, canvas, softwareRenderer(renderer));
    this.resize();
    this.fitCamera();
    this.applyBloom();
    this.applyMotionUniforms();

    // Events
    this.onPointerMove = (e) => this.pointerMove(e);
    this.onPointerLeave = () => {
      this.pointer = null;
      this.setHovered(null, null);
    };
    this.onPointerDown = (e) => {
      this.down = { x: e.clientX, y: e.clientY };
    };
    this.onPointerUp = (e) => this.pointerUp(e);
    this.onWheel = (e) => this.wheel(e);
    this.onDblClick = (e) => this.dblClick(e);
    canvas.addEventListener('pointermove', this.onPointerMove);
    canvas.addEventListener('pointerleave', this.onPointerLeave);
    canvas.addEventListener('pointerdown', this.onPointerDown);
    canvas.addEventListener('pointerup', this.onPointerUp);
    // Capture phase stops OrbitControls' own unsweetened wheel handler while keeping its touch pinch handling.
    canvas.addEventListener('wheel', this.onWheel, { capture: true, passive: false });
    canvas.addEventListener('dblclick', this.onDblClick);

    this.handleContextLost = (e) => {
      e.preventDefault(); // lets the browser restore it
      this.contextLost = true;
      this.stop();
      for (const cb of this.listeners.contextLost) cb(true);
    };
    this.handleContextRestored = () => this.restoreContext();
    canvas.addEventListener('webglcontextlost', this.handleContextLost);
    canvas.addEventListener('webglcontextrestored', this.handleContextRestored);

    this.onVisibility = () => {
      if (document.hidden) this.stop();
      else this.start();
    };
    document.addEventListener('visibilitychange', this.onVisibility);

    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(container);

    this.tick = (now) => this.frame(now);
    this.start();
  }

  /**
   * Everything the constructor sets up that needs no DOM events or render loop: options, camera, controls, materials
   * and the data state. headless.js calls it with a stand-in renderer (getPixelRatio, domElement.style) and no canvas.
   * @param {HTMLElement|null} container
   * @param {CloudSceneOptions} options
   * @param {{ getPixelRatio(): number, domElement: { style: object } }} renderer
   * @param {HTMLElement|null} canvas  the element the orbit controls listen on (null: never connected to input)
   * @param {boolean} software  whether WebGL runs on the CPU (bloom 'auto' stays off then)
   */
  setup(container, options, renderer, canvas, software) {
    this.container = container;
    this.reducedMotion = Boolean(options.reducedMotion);
    this.options = {
      autoRotate: options.autoRotate ?? !this.reducedMotion,
      bloom: options.bloom === 'auto' ? 'auto' : Boolean(options.bloom),
      pointScale: Number.isFinite(options.pointScale) ? Math.max(0.2, Math.min(4, options.pointScale)) : 1,
      brightness: Number.isFinite(options.brightness) ? Math.max(0.4, Math.min(2.4, options.brightness)) : 1,
      photoShow: Number.isFinite(options.photoShow) ? Math.max(0.25, Math.min(4, options.photoShow)) : 1,
      photoSize: Number.isFinite(options.photoSize) ? Math.max(0.5, Math.min(2, options.photoSize)) : 1,
      zoomSpeed: Number.isFinite(options.zoomSpeed) ? Math.max(0.2, Math.min(12, options.zoomSpeed)) : DEFAULT_ZOOM_SPEED,
      drift: (options.drift ?? true) && !this.reducedMotion,
      nebula: options.nebula ?? true,
      depthFade: options.depthFade ?? true,
      view: cleanView(options.view),
    };
    this.insets = cleanInsets(options.insets);
    this.dims = options.dims === 2 ? 2 : 3;
    this.mapMode = Boolean(options.mapMode);
    this.disposed = false;
    this.contextLost = false;
    this.diagListener = null;
    this.listeners = { hover: [], click: [], dblclick: [], frame: [], firstFrame: [], transitionEnd: [], contextLost: [], fps: [], openedSpot: [] };
    this.n = 0;
    this.points = null;
    this.highlighted = null;
    this.hovered = null;
    this.hoverRef = null;
    this.focused = null; // the search hit focusHit() pinned last
    this.userMoved = false;
    this.firstFrameDone = false;
    this.anchors = [];
    this.renderer = renderer;
    this.software = software;

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(FOV, 1, 1, 4000);
    this.controls = new OrbitControls(this.camera, canvas || undefined);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.rotateSpeed = 0.6;
    this.controls.zoomSpeed = this.options.zoomSpeed;
    this.controls.zoomToCursor = true;
    this.controls.screenSpacePanning = true;
    this.controls.minDistance = this.mapMode ? MAP_MIN_DISTANCE : MIN_DISTANCE;
    this.controls.maxDistance = MAX_DISTANCE;
    this.controls.autoRotateSpeed = 0.35;
    this.zoomPending = null;
    this.applyControlsMode();
    this.controls.addEventListener('start', () => {
      this.userMoved = true;
      this.zoomPending = null;
    });
    // A wheel or a drag moves the camera inside the controls' own event handler, and update() in the next frame then
    // reports no move: without this a still view (2D, no drift) would not redraw after a zoom.
    this.controls.addEventListener('change', () => {
      this.dirty = true;
    });

    // Points
    this.geometry = new THREE.BufferGeometry();
    this.material = new THREE.ShaderMaterial({
      vertexShader: VERTEX,
      fragmentShader: FRAGMENT,
      uniforms: {
        uScale: { value: 1 },
        uProj: { value: 1 },
        uStarScale: { value: this.options.pointScale },
        uBrightness: { value: this.options.brightness },
        uPixelRatio: { value: renderer.getPixelRatio() },
        uMaxPx: { value: MAX_SPRITE_PX },
        uDensity: { value: 1 },
        uFloor: { value: 1 },
        uLinearOut: { value: 0 },
        uTime: { value: 0 },
        uDrift: { value: 0 },
        uBreath: { value: 1 },
        uDepthRange: { value: new THREE.Vector2(1e6, 2e6) },
        uDepthFade: { value: 0 },
        uHi: { value: 0 },
        uHiCore: { value: 1 },
        uFocus: { value: 300 },
      },
      transparent: true,
      depthWrite: false,
      depthTest: false,
      // Premultiplied colour (rgb already × alpha), added: overlap brightens.
      blending: THREE.CustomBlending,
      blendEquation: THREE.AddEquation,
      blendSrc: THREE.OneFactor,
      blendDst: THREE.OneFactor,
    });
    this.pointsMesh = new THREE.Points(this.geometry, this.material);
    this.pointsMesh.frustumCulled = false;
    this.scene.add(this.pointsMesh);

    // The highlighted point drawn once more on top, larger: it stays findable in a dense cluster.
    this.hiGeometry = new THREE.BufferGeometry();
    this.hiGeometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(3), 3));
    this.hiGeometry.setAttribute('aColor', new THREE.BufferAttribute(new Float32Array([1, 1, 1]), 3));
    this.hiGeometry.setAttribute('aSize', new THREE.BufferAttribute(new Float32Array([1]), 1));
    this.hiGeometry.setAttribute('aAlpha', new THREE.BufferAttribute(new Float32Array([1]), 1));
    this.hiGeometry.setAttribute('aSeed', new THREE.BufferAttribute(new Float32Array([0]), 1));
    this.hiGeometry.setAttribute('aDensity', new THREE.BufferAttribute(new Float32Array([0]), 1));
    // Its own material on the same uniform objects (they follow every update), with uHi = 1.
    this.hiMaterial = new THREE.ShaderMaterial({
      vertexShader: VERTEX,
      fragmentShader: FRAGMENT,
      uniforms: { ...this.material.uniforms, uHi: { value: 1 }, uHiCore: { value: 1 } },
      transparent: true,
      depthWrite: false,
      depthTest: false,
      blending: THREE.CustomBlending,
      blendEquation: THREE.AddEquation,
      blendSrc: THREE.OneFactor,
      blendDst: THREE.OneFactor,
    });
    this.hiMesh = new THREE.Points(this.hiGeometry, this.hiMaterial);
    this.hiMesh.frustumCulled = false;
    this.hiMesh.visible = false;
    this.hiMesh.renderOrder = 2;
    this.scene.add(this.hiMesh);

    // The emphasis markers: built by setEmphasis() when its look asks for them, over the stars, under the
    // highlighted point. The motion and scale uniforms are the stars' own objects, so they follow every update.
    const u = this.material.uniforms;
    this.markMaterial = new THREE.ShaderMaterial({
      vertexShader: MARK_VERTEX,
      fragmentShader: MARK_FRAGMENT,
      uniforms: {
        uPixelRatio: u.uPixelRatio,
        uTime: u.uTime,
        uDrift: u.uDrift,
        uBreath: u.uBreath,
        uLinearOut: u.uLinearOut,
        uMarkPx: { value: 0 },
      },
      transparent: true,
      depthWrite: false,
      depthTest: false,
      blending: THREE.CustomBlending,
      blendEquation: THREE.AddEquation,
      blendSrc: THREE.OneFactor,
      blendDst: THREE.OneMinusSrcAlphaFactor,
    });
    this.markMesh = null;
    this.marked = null; // Uint32Array: the point index of each marker, in order

    // Nebulae behind the clusters: built by setAnchors(), faded out while points move.
    this.nebulaMaterial = new THREE.ShaderMaterial({
      vertexShader: NEBULA_VERTEX,
      fragmentShader: NEBULA_FRAGMENT,
      uniforms: {
        uScale: { value: 1 },
        uProj: { value: 1 },
        uStarScale: { value: this.options.pointScale },
        uBrightness: { value: this.options.brightness },
        uPixelRatio: { value: renderer.getPixelRatio() },
        uBreath: { value: 1 },
        uOpacity: { value: 0 },
        uLinearOut: { value: 0 },
      },
      transparent: true,
      depthWrite: false,
      depthTest: false,
      blending: THREE.CustomBlending,
      blendEquation: THREE.AddEquation,
      blendSrc: THREE.OneFactor,
      blendDst: THREE.OneFactor,
    });
    this.nebulaMesh = null;
    this.nebulaInfo = null;
    this.nebulaOpacity = 0;
    this.anchorColors = null;

    // Guides: line segments, added, faint.
    this.guideMaterial = new THREE.LineBasicMaterial({
      vertexColors: true,
      transparent: true,
      opacity: 0.28,
      depthWrite: false,
      depthTest: false,
      blending: THREE.AdditiveBlending,
    });
    this.guideMesh = null;
    this.guides = null;

    // *Map* multi-resolution vector coastline & borders, rendered instead of guideMesh in mapMode.
    this.mapLines = new MapLines({
      onLoad: () => {
        this.dirty = true;
      },
    });
    this.scene.add(this.mapLines.group);
    // The street-level map under it, only when the server has one (setOptions({ mapTiles })).
    this.mapTiles = new MapTiles({
      container: this.container,
      linearOut: this.material.uniforms.uLinearOut,
      onChange: () => {
        this.dirty = true;
      },
    });
    this.scene.add(this.mapTiles.group);
    this.mapClusters = null;
    this.mapClustersVersion = 0;
    this.mapClustersSeen = null;
    this.openedSpot = null;

    // Transition state
    this.current = new Float32Array(0);
    this.from = new Float32Array(0);
    this.to = new Float32Array(0);
    this.delay = new Float32Array(0);
    this.alpha = new Float32Array(0);
    this.mask = new Uint8Array(0);
    this.shown = 0; // how many points the mask shows
    this.emphasis = null; // Uint8Array n: 1 for the points setEmphasis() keeps bright; null: none
    // How the emphasis looks: the rest's alpha, the nebulae's opacity and the markers' size (0: none).
    // `only` (hover and click see the emphasised points only) and `photos` (their photos larger and in front).
    this.emphasisLook = { dim: DIM_ALPHA, nebula: NEBULA_DIM, mark: 0, only: false, photos: false };
    this.seeds = new Float32Array(0);
    this.crowd = new Float32Array(0);
    this.sizes = new Float32Array(0);
    this.maxSize = 1; // the largest `sizes[i] || 1`: the widest reach a point can have in pick()
    this.grid = null; // PointGrid on `to`, built on first use after setTargets()
    this.gridOptions = undefined; // PointGrid options (tests use very fine cells, where a missing slack shows)
    this.transition = null; // { start, duration, stagger, ease }
    this.introPending = false;
    this.t0 = performance.now();
    this.time = 0; // seconds since the scene started, as drawn in the last frame
    this.breath = 1;
    this.calm = 1; // 1: the drift and the breathing at full, 0: still, while photos are drawn (stepTime)
    this.fpsMeter = new FpsMeter();

    this.pixelRatio = renderer.getPixelRatio();
    const gl = renderer.getContext?.(); // none in headless.js
    this.photos = new PhotoQuads(gl ? gl.getParameter(gl.MAX_ARRAY_TEXTURE_LAYERS) : MAX_QUADS);
    this.photos.setTuning(this.options.photoShow, this.options.photoSize);

    this.composer = null;
    this.bloomPass = null;

    this.width = 1;
    this.height = 1;
    this.labelShift = 0; // CSS px the view is shifted sideways for the margin labels (fitWithLabels)
    this.raf = 0;
    this.lastTime = 0;
    this.pointer = null; // { x, y } CSS px while the pointer is over the canvas
    this.lastPick = 0;
  }

  // -------------------------------------------------------------------------------------------
  // Data
  // -------------------------------------------------------------------------------------------

  /**
   * The points and how they look. Calling it again with the same `points` array only changes the
   * colours and sizes (points keep their place); a new array starts over in a wide, faint cloud,
   * from which the first setTargets() pulls them in (at once with reduced motion).
   * @param {ArrayLike<number>} points  one stable array of length n per snapshot (the point indices; contracts.md
   *   §7): only its length and its identity are read
   * @param {Float32Array} colors  n*3, 0..1
   * @param {Float32Array} sizes   n, about 0.35..2.8 (× BASE_SIZE world units); the core's
   *   diameter is proportional to it (see CORE)
   */
  setPoints(points, colors, sizes) {
    const n = points.length;
    const same = points === this.points && n === this.n;
    this.points = points;
    if (!same) {
      this.n = n;
      this.current = new Float32Array(n * 3);
      this.seeds = new Float32Array(n);
      for (let i = 0; i < n; i += 1) this.seeds[i] = hash01(i, 1);
      // The intro: a wide, loose cloud around the layout (partly outside the view); the first
      // setTargets() pulls every point to its place. Each point gets a seeded spot in it.
      for (let i = 0; i < n; i += 1) {
        const u = hash01(i, 2) * 2 - 1;
        const a = hash01(i, 3) * Math.PI * 2;
        const r = LAYOUT_RADIUS * (1.2 + 1.3 * Math.cbrt(hash01(i, 4)));
        const sq = Math.sqrt(1 - u * u);
        this.current[i * 3] = Math.cos(a) * sq * r;
        this.current[i * 3 + 1] = u * r * 0.7;
        this.current[i * 3 + 2] = Math.sin(a) * sq * r;
      }
      this.introPending = !this.reducedMotion;
      this.from = this.current.slice();
      this.to = this.current.slice();
      this.delay = new Float32Array(n);
      this.alpha = new Float32Array(n).fill(this.reducedMotion ? 1 : 0);
      this.mask = new Uint8Array(n).fill(1);
      this.shown = n;
      this.emphasis = null;
      this.buildMarkers(null);
      this.openedSpot = null;
      this.mapClusters = null;
      this.mapClustersSeen = null;
      // No crowding until setCrowd(): every halo at full strength.
      this.crowd = new Float32Array(n);
      this.photos.reset(n);
      this.grid = null;
      this.transition = null;
      this.highlighted = null;
      this.hovered = null;
      this.hoverRef = null;
      this.focused = null;
      this.hiMesh.visible = false;
      this.geometry.dispose();
      this.geometry = new THREE.BufferGeometry();
      this.geometry.setAttribute('position', new THREE.BufferAttribute(this.current, 3).setUsage(THREE.DynamicDrawUsage));
      this.geometry.setAttribute('aAlpha', new THREE.BufferAttribute(this.alpha, 1).setUsage(THREE.DynamicDrawUsage));
      this.geometry.setAttribute('aSeed', new THREE.BufferAttribute(this.seeds, 1));
      this.geometry.setAttribute('aDensity', new THREE.BufferAttribute(this.crowd, 1));
      this.pointsMesh.geometry = this.geometry;
    }
    this.colors = colors.length === n * 3 ? colors : new Float32Array(n * 3).fill(1);
    this.sizes = sizes.length === n ? sizes : new Float32Array(n).fill(1);
    let maxSize = 1;
    for (let i = 0; i < n; i += 1) maxSize = Math.max(maxSize, this.sizes[i] || 1);
    this.maxSize = maxSize;
    this.geometry.setAttribute('aColor', new THREE.BufferAttribute(this.colors, 3));
    this.geometry.setAttribute('aSize', new THREE.BufferAttribute(this.sizes, 1));
    this.updateDensity();
    // The markers take their stars' new colours.
    if (this.marked) this.buildMarkers(this.marked);
    // New sizes change how much the dots overlap: the page sends new crowd values (setCrowd) with them.
    if (this.highlighted !== null) this.highlight(this.highlighted);
    this.dirty = true;
  }

  /**
   * Move every point to `positions` (n*3). Eased, staggered a little per point; with reduced
   * motion (or duration 0) the points are there on the next frame.
   * @param {Float32Array} positions
   * @param {{ duration?: number, stagger?: number }} [opts]  ms
   */
  setTargets(positions, { duration = 1400, stagger = 450 } = {}) {
    if (positions.length !== this.n * 3) return;
    if (this.openedSpot) this.closeMapSpot({ restore: false });
    this.mapClusters = null;
    this.mapClustersSeen = null;
    this.to = positions.slice();
    this.grid = null;
    // Build PointGrid eagerly so the first hover or zoom never stalls allocating it.
    if (this.n > 0) this.gridFor(this.to);
    this.fit = this.measureFit(this.to, this.mask);
    this.updateNebulaVisibility();
    if (this.reducedMotion || duration <= 0) {
      if (!this.userMoved) this.fitCamera();
      this.introPending = false;
      this.current.set(this.to);
      this.from = this.to.slice();
      this.transition = null;
      this.positionsChanged();
      this.finishTransition();
      return;
    }
    this.from = this.current.slice();
    if (this.introPending) {
      // The intro: points stream in from the cloud in a seeded order, and settle (ease-out).
      this.introPending = false;
      for (let i = 0; i < this.n; i += 1) this.delay[i] = hash01(i, 5) * INTRO.stagger;
      this.transition = { start: -1, duration: Math.max(duration, INTRO.duration), stagger: INTRO.stagger, ease: easeOutCubic };
      // The points fly into a view that already frames where they land.
      if (!this.userMoved) this.fitCamera();
      this.dirty = true;
      return;
    }
    // Stagger by distance from the centre of the target layout: the middle settles first.
    let max = 1;
    for (let i = 0; i < this.n; i += 1) {
      const d = Math.hypot(this.to[i * 3], this.to[i * 3 + 1], this.to[i * 3 + 2]);
      this.delay[i] = d;
      if (d > max) max = d;
    }
    for (let i = 0; i < this.n; i += 1) {
      // A little noise so a shell of equal distance does not move as one sheet.
      const jitter = hash01(i, 6) * 0.25;
      this.delay[i] = Math.min(1, (this.delay[i] / max) * 0.75 + jitter) * stagger;
    }
    this.transition = { start: -1, duration, stagger, ease: easeInOutCubic };
    if (!this.userMoved) this.fitCamera({ animate: true, duration: duration + stagger * 0.5 });
    this.dirty = true;
  }

  /**
   * Points with mask 0 fade out and cannot be picked. Positions stay where they are. The crowd values depend on the
   * mask: the page sends new ones (setCrowd) with it.
   */
  setMask(mask) {
    if (!mask || mask.length !== this.n) mask = new Uint8Array(this.n).fill(1);
    this.mask = mask;
    this.mapClustersSeen = null;
    if (this.openedSpot) {
      let left = 0;
      for (const i of this.openedSpot.members) if (mask[i]) left += 1;
      if (left === 0) this.closeMapSpot();
      else this.emitOpenedSpot(left);
    }
    if (this.highlighted !== null && !mask[this.highlighted]) this.highlight(null);
    if (this.reducedMotion) this.applyAlphaTargets(true);
    this.updateDensity();
    this.updateNebulaVisibility();
    this.dirty = true;
  }

  /**
   * The crowd value per point (0 alone .. 1 packed), from crowding.js computeCrowding() on the target positions,
   * mask and sizes (the Worker computes it with every layout; contracts.md §7). Another length is ignored.
   * @param {Float32Array} crowd  n
   */
  setCrowd(crowd) {
    if (!crowd || crowd.length !== this.n) return;
    this.crowd.set(crowd);
    const attr = this.geometry.attributes.aDensity;
    if (attr) attr.needsUpdate = true;
    this.dirty = true;
  }

  /**
   * Keep these points bright and dim the rest (search hits, "Similar photos"); null ends it, and the stars, the
   * nebulae and the markers are back to normal. An empty list dims every point. Indices out of range are ignored.
   * Hidden points (mask 0) stay hidden.
   *
   * `look` (the search settings): `dim` the rest's alpha (default DIM_ALPHA), `nebula` the nebulae's opacity
   * (default NEBULA_DIM), `mark` the diameter in CSS px of a marker on each emphasised point (default 0: none). A
   * missing or invalid value takes its default. `only` true makes pick() see the emphasised points only (hover
   * and click skip the rest); `photos` true draws their photos larger and in front of the others (photoQuads.js). Both
   * off by default, so "Similar photos" keeps its look.
   * @param {ArrayLike<number>|null} indices
   * @param {{ dim?: number, nebula?: number, mark?: number, only?: boolean, photos?: boolean }} [look]
   */
  setEmphasis(indices, look = {}) {
    const unit = (v, d) => (Number.isFinite(v) ? Math.max(0, Math.min(1, v)) : d);
    const l = look && typeof look === 'object' ? look : {};
    this.emphasisLook = {
      dim: unit(l.dim, DIM_ALPHA),
      nebula: unit(l.nebula, NEBULA_DIM),
      mark: Number.isFinite(l.mark) && l.mark > 0 ? Math.min(l.mark, MARK_MAX_PX) : 0,
      only: l.only === true,
      photos: l.photos === true,
    };
    let marked = null;
    if (indices === null || indices === undefined) {
      this.emphasis = null;
    } else {
      const e = new Uint8Array(this.n);
      let count = 0;
      for (let k = 0; k < indices.length; k += 1) {
        const i = indices[k];
        if (Number.isInteger(i) && i >= 0 && i < this.n && !e[i]) {
          e[i] = 1;
          count += 1;
        }
      }
      this.emphasis = e;
      if (this.emphasisLook.mark > 0 && count > 0) {
        marked = new Uint32Array(count);
        for (let i = 0, k = 0; i < this.n; i += 1) if (e[i]) marked[k++] = i;
      }
    }
    this.buildMarkers(marked);
    if (this.reducedMotion) this.applyAlphaTargets(true);
    this.mapClustersSeen = null;
    // A point under a resting pointer that is no hit any more is no longer hovered.
    const only = this.pickOnly();
    if (only && this.hovered !== null && !only[this.hovered]) this.setHovered(null, null);
    this.dirty = true;
  }

  /** The points pick() may return while a search shows only its hits, or null: every shown point. */
  pickOnly() {
    return this.emphasis !== null && this.emphasisLook.only ? this.emphasis : null;
  }

  /** The markers' mesh for these point indices (null: none). Their places and alphas follow the stars'. */
  buildMarkers(marked) {
    if (this.markMesh) {
      this.scene.remove(this.markMesh);
      this.markMesh.geometry.dispose();
      this.markMesh = null;
    }
    this.marked = marked && marked.length ? marked : null;
    if (!this.marked) return;
    const k = this.marked.length;
    const geo = new THREE.BufferGeometry();
    const at = (size) => new Float32Array(k * size);
    geo.setAttribute('position', new THREE.BufferAttribute(at(3), 3).setUsage(THREE.DynamicDrawUsage));
    geo.setAttribute('aAlpha', new THREE.BufferAttribute(at(1), 1).setUsage(THREE.DynamicDrawUsage));
    geo.setAttribute('aColor', new THREE.BufferAttribute(at(3), 3));
    geo.setAttribute('aSeed', new THREE.BufferAttribute(at(1), 1));
    const color = geo.attributes.aColor.array;
    const seed = geo.attributes.aSeed.array;
    for (let j = 0; j < k; j += 1) {
      const i = this.marked[j];
      if (this.colors && this.colors.length === this.n * 3) color.set(this.colors.subarray(i * 3, i * 3 + 3), j * 3);
      else color.fill(1, j * 3, j * 3 + 3);
      seed[j] = this.seeds[i] || 0;
    }
    this.markMaterial.uniforms.uMarkPx.value = this.emphasisLook.mark;
    this.markMesh = new THREE.Points(geo, this.markMaterial);
    this.markMesh.frustumCulled = false;
    this.markMesh.renderOrder = 1;
    this.scene.add(this.markMesh);
    this.updateMarkers(true);
  }

  /** The markers' places (and with `alphas`, their alphas) from their stars': a few entries, not a pass over n. */
  updateMarkers(alphas = false) {
    const mesh = this.markMesh;
    if (!mesh) return;
    const { marked, current, alpha } = this;
    const pos = mesh.geometry.attributes.position;
    for (let j = 0; j < marked.length; j += 1) {
      const i = marked[j];
      pos.array[j * 3] = current[i * 3];
      pos.array[j * 3 + 1] = current[i * 3 + 1];
      pos.array[j * 3 + 2] = current[i * 3 + 2];
    }
    pos.needsUpdate = true;
    if (alphas) {
      // The marker shows as much as its star: gone with the mask, a photo in its place or a folded Map spot.
      const a = mesh.geometry.attributes.aAlpha;
      for (let j = 0; j < marked.length; j += 1) a.array[j] = Math.min(1, alpha[marked[j]] / EMPHASIS_ALPHA);
      a.needsUpdate = true;
    }
    this.dirty = true;
  }

  /**
   * Show the photos of this snapshot version where the camera is close enough (photoQuads.js), or none for null. The
   * indices of setPoints() are that version's.
   * @param {string | null} version
   * @param {object} [deps]  for tests: a stand-in fetch and decoder (photoCells.js)
   */
  setPhotos(version, deps) {
    if (this.disposed) return;
    this.photos.load(version, deps);
    this.dirty = true;
  }

  /**
   * Fly the camera to these points (at their target places): they fill the free area, seen from where the camera
   * looks now. Animated unless reduced motion; like fitVisible() it also reframes after the user moved the view.
   * Indices out of range are ignored; none left: nothing happens.
   * @param {ArrayLike<number>} indices
   * @param {{ animate?: boolean, duration?: number }} [opts]
   */
  fitTo(indices, { animate = true, duration = 900, minDist, maxDist } = {}) {
    if (!this.n || this.to.length !== this.n * 3 || !indices) return;
    const sel = new Uint8Array(this.n);
    let any = false;
    for (let k = 0; k < indices.length; k += 1) {
      const i = indices[k];
      if (Number.isInteger(i) && i >= 0 && i < this.n) {
        sel[i] = 1;
        any = true;
      }
    }
    if (!any) return;
    this.fit = this.measureFit(this.to, sel);
    this.userMoved = false;
    this.camTween = null;
    this.fitCamera({ animate: animate && !this.reducedMotion, duration, minDist, maxDist });
    this.dirty = true;
  }

  /**
   * Zoom in on a Map cluster: frame its members, down to Map's own depth, and always nearer than now.
   * fitCamera's usual floor is sized for the cloud forms (about 16 world units, half a continent on Map), so a
   * plain fitTo() flew out when the view was already close.
   * @param {ArrayLike<number>} members
   */
  zoomToMapCluster(members) {
    this.fitTo(members, { minDist: MAP_MIN_DISTANCE * 2, maxDist: this.cameraDistance() / 3 });
  }

  /**
   * Glide the view so point `index` (at its target place) is in the middle of the free area, at the distance and from
   * the direction the camera has now (stepping through search hits). The person keeps their zoom; afterwards the
   * view counts as theirs, so a panel that opens does not reframe it away from the point. A hidden or unknown point:
   * nothing happens. Returns whether the camera moves.
   * @param {number} index
   * @param {{ duration?: number }} [opts]  ms
   */
  centerOn(index, { duration = 700 } = {}) {
    if (!Number.isInteger(index) || index < 0 || index >= this.n || !this.mask[index]) return false;
    if (this.to.length !== this.n * 3) return false;
    const target = new THREE.Vector3(this.to[index * 3], this.to[index * 3 + 1], this.to[index * 3 + 2]);
    const pos = this.camera.position.clone().sub(this.controls.target).add(target);
    this.zoomPending = null;
    if (this.reducedMotion || duration <= 0) {
      this.camTween = null;
      this.userMoved = true;
      this.camera.position.copy(pos);
      this.controls.target.copy(target);
      this.controls.update();
      this.camera.updateMatrixWorld();
      this.updateDepthRange();
      this.applyAngleLock();
    } else {
      // stepCamera() drops a glide once the person moves the view (userMoved), so it starts as the scene's own.
      this.userMoved = false;
      this.camTween = {
        fromPos: this.camera.position.clone(),
        toPos: pos,
        fromTarget: this.controls.target.clone(),
        toTarget: target,
        start: -1,
        duration,
        thenUser: true,
      };
      this.applyAngleLock();
    }
    this.dirty = true;
    return true;
  }

  /**
   * Step to a search hit: centre on it and pin its hover card, which shows its photo. The pointer's last spot is
   * forgotten, so a pointer resting on the canvas does not pick another point over it while the view glides; the
   * next pointer move picks again. null unpins the card when it is still this one's.
   * @param {number | null} index
   */
  focusHit(index) {
    if (index === null || index === undefined) {
      if (this.hovered !== null && this.hovered === this.focused) this.showHover(null);
      this.focused = null;
      return;
    }
    if (!this.centerOn(index)) return;
    this.focused = index;
    this.pointer = null;
    this.showHover(index);
  }

  /**
   * Static lines and their labels from a layout (axes, rings, cell borders). A segment whose
   * `lineKeys` entry names a value takes that value's colour from
   * the anchors' colour map (setAnchors), dimmed; the rest keep the neutral guide colour.
   * @param {{ lines: Float32Array, lineKeys?: (string|null)[], labels?: { text: string, pos: number[] }[] } | null}
   * guides
   */
  setGuides(guides) {
    this.disposeMesh('guideMesh');
    this.guides = guides && guides.lines && guides.lines.length >= 6 ? guides : null;
    if (!this.guides) {
      this.dirty = true;
      return;
    }
    const pos = this.guides.lines;
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(pos.slice(), 3));
    geo.setAttribute('color', new THREE.BufferAttribute(this.guideColorArray(), 3));
    this.guideMesh = new THREE.LineSegments(geo, this.guideMaterial);
    this.guideMesh.frustumCulled = false;
    this.guideMesh.renderOrder = -2;
    this.guideMesh.scale.setScalar(this.breath);
    this.guideMesh.visible = !this.mapMode;
    this.scene.add(this.guideMesh);
    this.dirty = true;
  }

  /** Two vertex colours per guide segment: its value's colour (dimmed) when keyed and known, else neutral. */
  guideColorArray() {
    const NEUTRAL = [0.55, 0.5, 0.8];
    // A keyed line sits on its own points: the guide material's low opacity dims it to a thin
    // thread (about 1/8 of a dot's brightness), as bright as the neutral guides; more than 1×
    // only clamps (bright legend colours already sit at 1 in a channel).
    const BAND = 1;
    const col = new Float32Array(this.guides.lines.length);
    const keys = Array.isArray(this.guides.lineKeys) ? this.guides.lineKeys : null;
    const map = this.anchorColors;
    for (let seg = 0; seg * 6 < col.length; seg += 1) {
      const key = keys ? keys[seg] : null;
      const c = key === null || key === undefined || !map ? null : map instanceof Map ? map.get(key) : map[key];
      const rgb = c && c.length >= 3 ? [c[0] * BAND, c[1] * BAND, c[2] * BAND] : NEUTRAL;
      col.set(rgb, seg * 6);
      col.set(rgb, seg * 6 + 3);
    }
    return col;
  }

  /** Recolours the keyed guide segments after the colour map changed (setAnchors). */
  recolorGuides() {
    if (!this.guideMesh || !this.guides || !this.guides.lineKeys) return;
    const attr = this.guideMesh.geometry.getAttribute('color');
    attr.array.set(this.guideColorArray());
    attr.needsUpdate = true;
    this.dirty = true;
  }

  /**
   * The layout's anchors (cluster centres), for projectAnchors(). Anchors with `glow: true` (the
   * clusters form's balls) also get a faint nebula behind them, tinted by `colors[key]` (0..1 rgb,
   * the anchor's legend colour) when given. Each call replaces the colours of the previous one.
   * @param {object[]} anchors
   * @param {{ colors?: Map<string, number[]> | Record<string, number[]> }} [opts]
   */
  setAnchors(anchors, { colors } = {}) {
    this.anchors = Array.isArray(anchors) ? anchors : [];
    this.anchorColors = colors || null;
    this.buildNebulae();
    // The page sets anchors before guides for a new layout, but a colour change alone (another
    // colour key) only calls setAnchors: the band lines follow it here.
    this.recolorGuides();
  }

  buildNebulae() {
    this.disposeMesh('nebulaMesh');
    const glowing = this.anchors.filter((a) => a && a.glow && a.radius > 0 && a.count > 0);
    if (!glowing.length || !this.options.nebula) {
      this.dirty = true;
      return;
    }
    const m = glowing.length;
    const pos = new Float32Array(m * 3);
    const col = new Float32Array(m * 3);
    const size = new Float32Array(m);
    const alpha = new Float32Array(m);
    const reach = new Float32Array(m);
    const maxCount = Math.max(...glowing.map((a) => a.count));
    const pick = (key) => {
      const c = this.anchorColors instanceof Map ? this.anchorColors.get(key) : this.anchorColors && this.anchorColors[key];
      return c && c.length >= 3 ? c : null;
    };
    glowing.forEach((a, k) => {
      pos.set(a.center || a.pos, k * 3); // clusters: pos is the label on top, center the middle
      size[k] = a.radius * NEBULA_SPREAD;
      const muted = isMuted(a.key);
      // The cluster's own colour (its legend colour) when it has a hue; white and silver clusters
      // get a dark violet (a white nebula would be a grey haze). Without colours: violet
      // leaning toward indigo or magenta by the key's hash. A family, never a rainbow.
      const given = pick(a.key);
      const lean = given || (hashString(a.key) % 2 ? [0.3, 0.3, 1.0] : [0.9, 0.3, 0.9]);
      const base = muted ? [0.2, 0.19, 0.24] : [0.4, 0.15, 0.8];
      const sat = Math.max(...lean.slice(0, 3)) - Math.min(...lean.slice(0, 3));
      const w = muted ? 0.1 : given ? Math.min(0.7, sat * 1.1) : 0.25;
      for (let ch = 0; ch < 3; ch += 1) col[k * 3 + ch] = base[ch] * (1 - w) + lean[ch] * w;
      // Fainter for small clusters and for the catch-alls; each one faint, so overlap stays dark.
      alpha[k] = (0.15 + 0.17 * Math.sqrt(a.count / maxCount)) * (muted ? 0.5 : 1);
      // The radius of world space a point must be in to count as this cluster's (visible share).
      reach[k] = a.radius * 1.05;
    });
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geo.setAttribute('aColor', new THREE.BufferAttribute(col, 3));
    geo.setAttribute('aSize', new THREE.BufferAttribute(size, 1));
    geo.setAttribute('aAlpha', new THREE.BufferAttribute(alpha.slice(), 1));
    this.nebulaInfo = { pos, alpha, reach, count: glowing.map((a) => a.count), grid: new SphereGrid(pos, reach) };
    this.nebulaMesh = new THREE.Points(geo, this.nebulaMaterial);
    this.nebulaMesh.frustumCulled = false;
    this.nebulaMesh.renderOrder = -3;
    this.scene.add(this.nebulaMesh);
    this.updateNebulaVisibility();
    // Shown once the points stand still (stepNebula), at once with reduced motion.
    if (this.reducedMotion) this.nebulaOpacity = 1;
    this.nebulaMaterial.uniforms.uOpacity.value = this.nebulaOpacity;
    this.dirty = true;
  }

  /**
   * A nebula fades with the share of its cluster still visible: a cluster the filters emptied
   * leaves no glow behind. Counted from the target positions inside the anchor's radius; a point
   * counts for the first nebula (in anchor order) whose sphere holds it, found through the sphere
   * grid in one pass over the points (trying every nebula per point took 26 ms at 204 nebulae).
   */
  updateNebulaVisibility() {
    const info = this.nebulaInfo;
    if (!this.nebulaMesh || !info) return;
    const { alpha, count, grid } = info;
    const m = alpha.length;
    const seen = new Float32Array(m);
    const { to, mask, n } = this;
    if (to.length === n * 3 && n > 0) {
      for (let i = 0; i < n; i += 1) {
        if (!mask[i]) continue;
        const k = grid.first(to[i * 3], to[i * 3 + 1], to[i * 3 + 2]);
        if (k >= 0) seen[k] += 1;
      }
    } else seen.set(count);
    const attr = this.nebulaMesh.geometry.attributes.aAlpha;
    for (let k = 0; k < m; k += 1) attr.array[k] = alpha[k] * Math.sqrt(Math.min(1, seen[k] / Math.max(1, count[k])));
    attr.needsUpdate = true;
    this.dirty = true;
  }

  /**
   * Where each anchor is on screen now, in CSS px of the container. Call it from onFrame().
   * `flip`: a margin label (align 'left' or 'right') whose text should run to the other side now.
   * Every layout aligns so that 'left' text runs towards world +x and 'right' text towards −x (away
   * from the dots); once the camera has turned past the side (auto-rotate, a drag), world +x points
   * left on screen and the text would run back over its own leader and dots.
   */
  projectAnchors() {
    return this.anchors.map((a) => {
      const p = this.project(a.pos);
      return { key: a.key, x: p.x, y: p.y, visible: p.visible, flip: this.mirrored(a.pos, a.align, p) };
    });
  }

  /** Where the guides' labels are on screen now (`flip` as in projectAnchors). */
  projectGuideLabels() {
    const labels = (this.guides && this.guides.labels) || [];
    return labels.map((l) => {
      const p = this.project(l.pos);
      return { text: l.text, ...p, flip: this.mirrored(l.pos, l.align, p) };
    });
  }

  /** Whether world +x points left on screen at `pos` (projected at `p`), for a margin label only. */
  mirrored(pos, align, p) {
    if ((align !== 'left' && align !== 'right') || !p.visible) return false;
    const q = this.project([pos[0] + 1, pos[1], pos[2]]);
    return q.x - p.x < -0.05;
  }

  /** A world position → { x, y (CSS px in the container), depth (−1..1), visible }. */
  project(pos) {
    // Right after fitCamera(), resetCamera() or new insets the camera has moved but has not been
    // rendered yet: its matrixWorldInverse would still be the old view.
    this.camera.updateMatrixWorld();
    const v = this.tmp || (this.tmp = new THREE.Vector3());
    const b = this.breath;
    v.set(pos[0] * b, pos[1] * b, pos[2] * b).project(this.camera);
    const visible = v.z > -1 && v.z < 1 && Math.abs(v.x) <= 1.05 && Math.abs(v.y) <= 1.05;
    return { x: (v.x * 0.5 + 0.5) * this.width, y: (-v.y * 0.5 + 0.5) * this.height, depth: v.z, visible };
  }

  /** Where point i is drawn now, with the breathing and the drift, into out[0..2]: the shader's place on the CPU. */
  drawnAt(i, out) {
    for (let a = 0; a < 3; a += 1) out[a] = this.current[i * 3 + a] * this.breath;
    return driftInto(out, this.seeds[i], this.time, this.driftAmp());
  }

  /** The current position of point i (moves during a transition). */
  positionOf(i) {
    return [this.current[i * 3], this.current[i * 3 + 1], this.current[i * 3 + 2]];
  }

  // -------------------------------------------------------------------------------------------
  // Highlight, hover, click
  // -------------------------------------------------------------------------------------------

  /**
   * Brighten point `index` and dim the rest (the emphasised points a little less, EMPHASIS_ALPHA); null clears.
   */
  highlight(index) {
    const i = Number.isInteger(index) && index >= 0 && index < this.n && this.mask[index] ? index : null;
    this.highlighted = i;
    if (i === null) {
      this.hiMesh.visible = false;
      this.dirty = true;
      return;
    }
    const hp = this.hiGeometry.attributes.position;
    hp.array.set(this.positionOf(i));
    hp.needsUpdate = true;
    const hc = this.hiGeometry.attributes.aColor;
    hc.array.set(this.colors.subarray(i * 3, i * 3 + 3));
    hc.needsUpdate = true;
    // The highlight's halo is sized like the others: up to HALO_MAX, whatever the dot's own size.
    this.hiGeometry.attributes.aSize.array[0] = Math.max(2.2, Math.min(this.sizes[i] || 1, HALO_MAX) * 2.2);
    this.hiGeometry.attributes.aSize.needsUpdate = true;
    this.hiMaterial.uniforms.uHiCore.value = this.sizes[i] || 1;
    this.hiGeometry.attributes.aSeed.array[0] = this.seeds[i] || 0;
    this.hiGeometry.attributes.aSeed.needsUpdate = true;
    this.hiMesh.visible = true;
    this.dirty = true;
  }

  /**
   * cb(index | null, { x, y } CSS px in the container, how) when the pointer moves onto or off a
   * point (how 'pointer'), when showHover() pins one ('pin'), and while the hovered point moves on
   * screen (how 'follow': the same index at its new spot, keeping the pointer's offset to it).
   */
  onHover(cb) {
    return this.listen('hover', cb);
  }

  /** cb(index | null) on a click (not a drag); null for a click on empty space. */
  onClick(cb) {
    return this.listen('click', cb);
  }

  /** cb({ x, y }) on a double click on the canvas (CSS px in the container). */
  onDoubleClick(cb) {
    return this.listen('dblclick', cb);
  }

  /** cb(scene) after every rendered frame: the place to move HTML labels (no React state). */
  onFrame(cb) {
    return this.listen('frame', cb);
  }

  /** cb() once, after the first frame with points on screen. */
  onFirstFrame(cb) {
    if (this.firstFrameDone) {
      cb();
      return () => {};
    }
    return this.listen('firstFrame', cb);
  }

  /** cb() when a setTargets() transition has ended. */
  onTransitionEnd(cb) {
    return this.listen('transitionEnd', cb);
  }

  /** cb(lost: boolean) when the WebGL context is lost (true) or restored (false). */
  onContextLost(cb) {
    return this.listen('contextLost', cb);
  }

  /**
   * cb(fps) about twice a second: the render loop's frame rate, smoothed over about a second (FpsMeter), for the
   * page's fps counter. The scene never acts on it: bloom stays as the page set it.
   */
  onFps(cb) {
    return this.listen('fps', cb);
  }

  /** cb(count: number) when a crowded *Map* spot is opened (count > 0) or closed (0). */
  onOpenedSpot(cb) {
    return this.listen('openedSpot', cb);
  }

  emitOpenedSpot(count) {
    for (const cb of this.listeners.openedSpot) cb(count);
  }

  /** Current camera distance to its target (world units). */
  cameraDistance() {
    return this.camera.position.distanceTo(this.controls.target);
  }

  /** The multi-photo *Map* cluster whose representative photo is `index`, or null. */
  mapClusterFor(index) {
    if (!this.mapMode || !this.mapClusters || !this.mapClusters.byRep) return null;
    return this.mapClusters.byRep.get(index) ?? null;
  }

  /**
   * Temporarily spread a crowded *Map* spot's members into a local golden-angle sunflower around `(wx, wy)` so every
   * photo (even in a spot of 5,000) can be hovered, clicked, filtered and reached individually.
   *
   * `spacing`: CSS px between neighbouring photos at the distance the camera ends at (a click: SPOT_CLICK_SPACING_PX).
   * `keepCamera` (the wheel at the closest zoom): the camera stays where it is and the spot opens around
   * `(wx, wy)`, the point under the pointer; otherwise the camera moves above the spot.
   * @param {number[]} members
   * @param {number} wx
   * @param {number} wy
   * @param {{ spacing?: number, keepCamera?: boolean }} [opts]
   * @returns {number} number of visible photos opened
   */
  openMapSpot(members, wx, wy, { spacing = SPOT_CLICK_SPACING_PX, keepCamera = false } = {}) {
    if (!this.mapMode || !Array.isArray(members) || members.length < 2) return 0;
    if (this.openedSpot) this.closeMapSpot();
    const visible = [];
    for (let k = 0; k < members.length; k += 1) {
      const i = members[k];
      if (Number.isInteger(i) && i >= 0 && i < this.n && this.mask[i]) visible.push(i);
    }
    if (visible.length < 2) return 0;
    visible.sort((a, b) => a - b);

    const curDist = this.cameraDistance();
    let targetDist = curDist;
    if (!keepCamera) {
      targetDist = visible.length > 60
        ? Math.min(curDist, Math.max(MAP_MIN_DISTANCE * 1.5, 0.003))
        : Math.min(curDist, Math.max(MAP_MIN_DISTANCE * 2, curDist));
    }
    const pxPerWorld = this.projection() / Math.max(0.0001, targetDist);
    // Space neighbouring photos `spacing` px apart on screen (a sunflower's area per photo is π·step²).
    const step = (spacing / Math.sqrt(Math.PI)) / pxPerWorld;

    const base = new Map();
    for (const i of visible) base.set(i, [this.to[i * 3], this.to[i * 3 + 1], this.to[i * 3 + 2]]);
    // `cx, cy, step` and `spread` change while the wheel spreads the spot (spreadSpotAt); `closeDist` is where zooming
    // out closes it.
    this.openedSpot = {
      members: new Set(visible),
      order: visible,
      base,
      wx,
      wy,
      cx: wx,
      cy: wy,
      step,
      spacing,
      spread: 1,
      closeDist: targetDist * SPOT_CLOSE_ZOOM,
    };
    this.layoutSpot();

    if (!keepCamera) {
      const toTarget = new THREE.Vector3(wx, wy, 0);
      const toPos = new THREE.Vector3(wx, wy, targetDist);
      this.camTween = null;
      this.camera.position.copy(toPos);
      this.controls.target.copy(toTarget);
      this.controls.update();
      this.camera.updateMatrixWorld();
      this.updateDepthRange();
    }
    this.userMoved = true;
    this.zoomPending = null;

    this.emitOpenedSpot(visible.length);
    this.dirty = true;
    return visible.length;
  }

  /** Lay the opened spot's photos out as a sunflower around its centre, at its step (deterministic, spreadSpot). */
  layoutSpot() {
    const spot = this.openedSpot;
    if (!spot || this.to.length !== this.n * 3) return;
    const { positions } = spreadSpot(spot.order.length, spot.cx, spot.cy, spot.step);
    for (let k = 0; k < spot.order.length; k += 1) {
      const i = spot.order[k];
      for (const arr of [this.to, this.current]) {
        arr[i * 3] = positions[k * 3];
        arr[i * 3 + 1] = positions[k * 3 + 1];
        arr[i * 3 + 2] = 0;
      }
    }
    this.grid = null;
    this.mapClustersSeen = null;
    // The photos look again: the points moved under a camera that did not.
    this.photos.seen = null;
    this.positionsChanged();
  }

  /**
   * Spread the opened spot by `factor` around the point under (x, y) CSS px (the wheel at the closest zoom),
   * between its opening size and SPOT_MAX_SPACING_PX apart. Returns the factor applied (1: nothing changed).
   */
  spreadSpotAt(x, y, factor) {
    const spot = this.openedSpot;
    if (!spot || !(factor > 0)) return 1;
    const max = Math.max(1, SPOT_MAX_SPACING_PX / spot.spacing);
    let next = Math.max(1, Math.min(max, spot.spread * factor));
    // Back at its opening size after as many notches out as in: snap, so rounding never leaves a sliver to undo.
    if (next - 1 < 1e-9) next = 1;
    const f = next / spot.spread;
    if (Math.abs(f - 1) < 1e-9) return 1;
    const a = this.planePoint(x, y);
    if (a) {
      spot.cx = a.x + (spot.cx - a.x) * f;
      spot.cy = a.y + (spot.cy - a.y) * f;
    }
    spot.step *= f;
    spot.spread = next;
    this.layoutSpot();
    this.dirty = true;
    return f;
  }

  /** The point of the plane z = 0 under (x, y) CSS px, or null when the ray misses it. */
  planePoint(x, y) {
    const cam = this.camera;
    cam.updateMatrixWorld();
    const o = new THREE.Vector3().setFromMatrixPosition(cam.matrixWorld);
    const d = new THREE.Vector3((x / this.width) * 2 - 1, -(y / this.height) * 2 + 1, 0.5).unproject(cam).sub(o);
    if (Math.abs(d.z) < 1e-12) return null;
    const t = -o.z / d.z;
    if (!(t > 0)) return null;
    return { x: o.x + d.x * t, y: o.y + d.y * t };
  }

  /** The *Map* cluster of 2 or more photos whose photo is nearest (x, y) CSS px, within `reach` px, or null. */
  mapClusterNear(x, y, reach = SPOT_WHEEL_REACH_PX) {
    if (!this.mapMode || !this.mapClusters) return null;
    let best = null;
    let bestD2 = reach * reach;
    for (const c of this.mapClusters.clusters) {
      if (c.count < 2) continue;
      const d2 = (c.x - x) ** 2 + (c.y - y) ** 2;
      if (d2 <= bestD2) {
        bestD2 = d2;
        best = c;
      }
    }
    return best;
  }

  /**
   * The wheel on *Map*, before the camera moves: `log` is the zoom asked for (ln of the distance factor, < 0
   * in). Going in, the camera takes what it can down to its floor; the rest spreads the opened spot, or opens the
   * cluster under the pointer at the closest zoom (as a click does, around the pointer and without moving the
   * camera). Going out, a spread spot shrinks back to its opening size first. Returns what is left for the camera and
   * whether the spot changed.
   */
  mapSpotZoom(x, y, log) {
    const spot = this.openedSpot;
    if (log < 0) {
      const room = Math.min(0, Math.log(this.controls.minDistance / this.cameraDistance()));
      const camLog = Math.max(log, room);
      const rest = log - camLog;
      if (rest > -1e-9) return { log, moved: false };
      if (spot) return { log: camLog, moved: this.spreadSpotAt(x, y, Math.exp(-rest)) !== 1 };
      if (this.transition) return { log, moved: false };
      const cl = this.mapClusterNear(x, y);
      if (!cl) return { log, moved: false };
      const at = this.planePoint(x, y) ?? { x: cl.wx, y: cl.wy };
      const opened = this.openMapSpot(cl.members, at.x, at.y, { spacing: SPOT_WHEEL_SPACING_PX, keepCamera: true });
      // openMapSpot dropped the rest of this gesture: the notch that opens a spot is used up, the next one spreads it.
      return { log: camLog, moved: opened > 0 };
    }
    if (log > 0 && spot && spot.spread > 1) {
      const used = Math.min(log, Math.log(spot.spread));
      const moved = this.spreadSpotAt(x, y, Math.exp(-used)) !== 1;
      return { log: log - used, moved };
    }
    return { log, moved: false };
  }

  /** Close any opened *Map* spot and return its photos to their true coordinates. */
  closeMapSpot({ restore = true } = {}) {
    if (!this.openedSpot) return;
    if (restore && this.to.length === this.n * 3 && this.current.length === this.n * 3) {
      for (const [i, xyz] of this.openedSpot.base) {
        if (i < 0 || i >= this.n) continue;
        this.to[i * 3] = xyz[0];
        this.to[i * 3 + 1] = xyz[1];
        this.to[i * 3 + 2] = xyz[2];
        this.current[i * 3] = xyz[0];
        this.current[i * 3 + 1] = xyz[1];
        this.current[i * 3 + 2] = xyz[2];
      }
      this.grid = null;
      this.positionsChanged();
    }
    this.openedSpot = null;
    this.mapClustersSeen = null;
    this.emitOpenedSpot(0);
    this.dirty = true;
  }

  /** The smoothed frame rate now, or null before the second frame. */
  get fps() {
    return this.fpsMeter.fps;
  }

  listen(kind, cb) {
    this.listeners[kind].push(cb);
    return () => {
      this.listeners[kind] = this.listeners[kind].filter((f) => f !== cb);
    };
  }

  // -------------------------------------------------------------------------------------------
  // Options and camera
  // -------------------------------------------------------------------------------------------

  /**
   * @param {{ autoRotate?: boolean, bloom?: boolean|'auto', pointScale?: number, brightness?: number,
   *   photoShow?: number, photoSize?: number, zoomSpeed?: number, dims?: 2|3,
   *   drift?: boolean, nebula?: boolean, depthFade?: boolean,
   *   insets?: { left?: number, right?: number, top?: number, bottom?: number } }} opts
   */
  setOptions(opts = {}) {
    if ('insets' in opts) {
      const next = cleanInsets(opts.insets);
      const was = this.insets;
      if (['left', 'right', 'top', 'bottom'].some((k) => Math.abs(next[k] - was[k]) >= 1)) {
        this.insets = next;
        this.applyViewOffset();
        // Glide to the new free area (a panel opening or closing), unless the user framed it.
        if (!this.userMoved) this.fitCamera({ animate: this.firstFrameDone, duration: 500 });
      }
    }
    if ('autoRotate' in opts) {
      const was = this.options.autoRotate;
      this.options.autoRotate = Boolean(opts.autoRotate) && !this.reducedMotion;
      this.controls.autoRotate = this.turning();
      // A turning view is framed for the whole turn (fitCamera), a still one for its direction. Switched off
      // ("Rotate"), the view stays where it is: that frame holds in every direction, and a glide closer would be a
      // jump. Switched on, it glides back out unless the person framed it.
      if (!was && this.options.autoRotate && !this.userMoved && this.dims === 3) {
        this.fitCamera({ animate: this.firstFrameDone, duration: 600 });
      }
    }
    if ('pointScale' in opts && Number.isFinite(opts.pointScale)) {
      this.options.pointScale = Math.max(0.2, Math.min(4, opts.pointScale));
      this.updateScale();
    }
    if ('brightness' in opts && Number.isFinite(opts.brightness)) {
      this.options.brightness = Math.max(0.4, Math.min(2.4, opts.brightness));
      this.material.uniforms.uBrightness.value = this.options.brightness;
    }
    if ('photoShow' in opts || 'photoSize' in opts) {
      if ('photoShow' in opts && Number.isFinite(opts.photoShow)) {
        this.options.photoShow = Math.max(0.25, Math.min(4, opts.photoShow));
      }
      if ('photoSize' in opts && Number.isFinite(opts.photoSize)) {
        this.options.photoSize = Math.max(0.5, Math.min(2, opts.photoSize));
      }
      this.photos.setTuning(this.options.photoShow, this.options.photoSize);
    }
    if ('zoomSpeed' in opts && Number.isFinite(opts.zoomSpeed)) {
      this.options.zoomSpeed = Math.max(0.2, Math.min(12, opts.zoomSpeed));
      this.controls.zoomSpeed = this.options.zoomSpeed;
    }
    if ('bloom' in opts) {
      this.options.bloom = opts.bloom === 'auto' ? 'auto' : Boolean(opts.bloom);
      this.applyBloom();
    }
    if ('drift' in opts) {
      this.options.drift = Boolean(opts.drift) && !this.reducedMotion;
      this.applyMotionUniforms();
    }
    if ('depthFade' in opts) {
      this.options.depthFade = Boolean(opts.depthFade);
      this.applyMotionUniforms();
    }
    if ('nebula' in opts) {
      this.options.nebula = Boolean(opts.nebula);
      this.buildNebulae();
    }
    if ('dims' in opts && (opts.dims === 2 || opts.dims === 3) && opts.dims !== this.dims) {
      this.dims = opts.dims;
      this.applyControlsMode();
      if (!this.userMoved) this.fitCamera();
    }
    if ('mapTiles' in opts) this.mapTiles.setEnabled(opts.mapTiles);
    if ('mapMode' in opts) {
      const nextMap = Boolean(opts.mapMode);
      if (nextMap !== this.mapMode) {
        this.mapMode = nextMap;
        this.controls.minDistance = nextMap ? MAP_MIN_DISTANCE : MIN_DISTANCE;
        if (this.guideMesh) this.guideMesh.visible = !nextMap;
        if (!nextMap) {
          this.closeMapSpot();
          this.mapClusters = null;
          this.mapClustersVersion += 1;
          this.mapLines.update(false, this.camera, this.controls.target, this.width, this.height);
          this.mapTiles.update(false, this.camera, this.controls.target, this.width, this.height);
        }
        this.mapClustersSeen = null;
        this.photos.seen = null;
      }
    }
    this.dirty = true;
  }

  /**
   * Configure OrbitControls for 2D vs 3D: in 2D the left button pans, rotation is off, and touch pans with one
   * finger; in 3D the left button rotates. Angle limits are applied by applyAngleLock().
   */
  applyControlsMode() {
    const flat = this.dims === 2;
    this.controls.enableRotate = !flat;
    this.controls.autoRotate = this.turning();
    this.controls.mouseButtons = flat
      ? { LEFT: THREE.MOUSE.PAN, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN }
      : { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
    this.controls.touches = flat
      ? { ONE: THREE.TOUCH.PAN, TWO: THREE.TOUCH.DOLLY_PAN }
      : { ONE: THREE.TOUCH.ROTATE, TWO: THREE.TOUCH.DOLLY_PAN };
    this.applyAngleLock();
  }

  /**
   * Lock polar and azimuthal angles flat when in 2D and no camera glide is active, so no input path can tilt the view.
   * Unlocked while camTween runs so a 3D → 2D switch glides smoothly instead of snapping on its first frame.
   */
  applyAngleLock() {
    const lock = this.dims === 2 && !this.camTween;
    this.controls.minPolarAngle = lock ? Math.PI / 2 : 0;
    this.controls.maxPolarAngle = lock ? Math.PI / 2 : Math.PI;
    this.controls.minAzimuthAngle = lock ? 0 : -Infinity;
    this.controls.maxAzimuthAngle = lock ? 0 : Infinity;
  }

  /** Whether the view turns by itself: asked for, and in 3D only. A flat form would be edge-on after 45 s. */
  turning() {
    return this.options.autoRotate && this.dims === 3;
  }

  /** Whether the bloom pass runs now: asked for, or 'auto' on a hardware GPU and a large enough screen. */
  bloomActive() {
    const b = this.options.bloom;
    if (b === 'auto') return !this.software && Math.min(this.width, this.height) >= 560;
    return Boolean(b);
  }

  applyBloom() {
    const on = this.bloomActive();
    if (on) this.ensureComposer();
    this.material.uniforms.uLinearOut.value = on ? 1 : 0;
    this.nebulaMaterial.uniforms.uLinearOut.value = on ? 1 : 0;
    this.dirty = true;
  }

  /** Whether the points drift and breathe now: asked for, and at most DRIFT_MAX_SHOWN points shown. */
  driftActive() {
    return this.options.drift && this.shown <= DRIFT_MAX_SHOWN;
  }

  /** How far the points wander now (world units): less while photos are drawn, where DRIFT would be 100 px. */
  driftAmp() {
    return this.driftActive() ? DRIFT * this.calm : 0;
  }

  applyMotionUniforms() {
    const u = this.material.uniforms;
    const drift = this.driftActive();
    this.drifting = drift;
    u.uDrift.value = this.driftAmp();
    u.uDepthFade.value = this.options.depthFade ? DEPTH_FADE : 0;
    if (!drift) {
      this.breath = 1;
      u.uBreath.value = 1;
      this.nebulaMaterial.uniforms.uBreath.value = 1;
      if (this.guideMesh) this.guideMesh.scale.setScalar(1);
    }
    this.dirty = true;
  }

  /**
   * Frame the current layout again, also after the user moved the view: the page calls it when
   * the form changes, so the new form starts in its own starting view.
   * @param {{ animate?: boolean, duration?: number }} [opts]
   */
  refit({ animate = true, duration = 1100 } = {}) {
    this.userMoved = false;
    this.camTween = null;
    this.fitCamera({ animate: animate && this.firstFrameDone && !this.reducedMotion, duration });
    this.dirty = true;
  }

  /**
   * Show the hover card of point `index` without a pointer (the page's `?hover=`), or none for
   * null. It follows the point like a hovered one, until the pointer meets another point.
   */
  showHover(index) {
    const i = Number.isInteger(index) && index >= 0 && index < this.n && this.mask[index] ? index : null;
    this.setHovered(i, i === null ? null : this.project(this.positionOf(i)), 'pin');
  }

  /** Back to the starting view, which fits the whole layout on screen. */
  resetCamera() {
    this.userMoved = false;
    this.camTween = null;
    this.fitCamera();
    this.dirty = true;
  }

  /**
   * Frame the camera on the points that are visible now (mask 1, at their target places), inside
   * the part of the canvas the insets leave free. The page calls it after a solo, a hide or a
   * filter; it is an explicit request, so it also reframes after the user moved the view. In 3D
   * it keeps the direction the camera looks from. Nothing visible: the whole layout.
   * @param {{ animate?: boolean, duration?: number }} [opts]
   */
  fitVisible({ animate = true, duration = 900 } = {}) {
    if (!this.n || this.to.length !== this.n * 3) return;
    const next = this.measureFit(this.to, this.mask);
    const was = this.fit;
    const same =
      was &&
      Math.abs(next.radius - was.radius) < was.radius * 0.02 &&
      Math.hypot(next.centre[0] - was.centre[0], next.centre[1] - was.centre[1], next.centre[2] - was.centre[2]) < was.radius * 0.02;
    this.fit = next;
    if (same && !this.userMoved) return;
    this.userMoved = false;
    this.fitCamera({ animate: animate && this.firstFrameDone, duration });
    this.dirty = true;
  }

  /**
   * The sphere around a layout's positions (n*3): the centre of their box and the farthest point.
   * With a mask, only the points it shows (all of them when it shows none). The label spots of the
   * anchors and guides that belong to shown points count too (labelSpots), so the name on top
   * of a solo cluster is framed with the points.
   */
  measureFit(pos, mask = null) {
    const n = pos.length / 3;
    if (!n) return { centre: [0, 0, 0], radius: LAYOUT_RADIUS * 0.9 };
    let anyShown = false;
    if (mask && mask.length === n) {
      for (let i = 0; i < n && !anyShown; i += 1) if (mask[i]) anyShown = true;
    }
    const use = anyShown ? mask : null;
    const spots = this.labelSpots(pos, use);
    const extra = spots.map((s) => s.pos);
    const lo = [Infinity, Infinity, Infinity];
    const hi = [-Infinity, -Infinity, -Infinity];
    const grow = (x, y, z) => {
      if (x < lo[0]) lo[0] = x;
      if (x > hi[0]) hi[0] = x;
      if (y < lo[1]) lo[1] = y;
      if (y > hi[1]) hi[1] = y;
      if (z < lo[2]) lo[2] = z;
      if (z > hi[2]) hi[2] = z;
    };
    for (let i = 0; i < n * 3; i += 3) if (!use || use[i / 3]) grow(pos[i], pos[i + 1], pos[i + 2]);
    for (const e of extra) grow(e[0], e[1], e[2]);
    const centre = [0, 1, 2].map((a) => (lo[a] + hi[a]) / 2);
    let r2 = 0;
    const reach = (x, y, z) => {
      const dx = x - centre[0];
      const dy = y - centre[1];
      const dz = z - centre[2];
      r2 = Math.max(r2, dx * dx + dy * dy + dz * dz);
    };
    for (let i = 0; i < n * 3; i += 3) if (!use || use[i / 3]) reach(pos[i], pos[i + 1], pos[i + 2]);
    for (const e of extra) reach(e[0], e[1], e[2]);
    // What fitCamera() frames: the shown points (at most FIT_SAMPLE of them, see fitSample) and the label spots,
    // relative to the centre.
    const picked = this.fitSample(pos, use);
    const m = picked.length + extra.length;
    const rel = new Float32Array(m * 3);
    let w = 0;
    const put = (x, y, z) => {
      rel[w] = x - centre[0];
      rel[w + 1] = y - centre[1];
      rel[w + 2] = z - centre[2];
      w += 3;
    };
    for (let k = 0; k < picked.length; k += 1) {
      const i = picked[k] * 3;
      put(pos[i], pos[i + 1], pos[i + 2]);
    }
    for (const e of extra) put(e[0], e[1], e[2]);
    // The px a margin label's text needs beside its spot (0 for the points and centred labels).
    const room = new Float32Array(m);
    spots.forEach((s, k) => {
      room[m - spots.length + k] = s.room;
    });
    return { centre, radius: Math.max(5, Math.sqrt(r2)), rel, room };
  }

  /**
   * The shown points fitCamera() frames: all of them up to FIT_SAMPLE, else every k-th one plus, for each of the
   * 13 axes and diagonals, the two points farthest along it, so the outline of the cloud is always in. fitCamera()
   * and fitWithLabels() cost points × view directions (12 with auto-rotate, 30+ passes when bisecting); a point the
   * sample misses pokes out by less than the gap between sampled neighbours, which FIT_MARGIN absorbs.
   * @returns {Uint32Array} point indices, ascending
   */
  fitSample(pos, use) {
    const n = pos.length / 3;
    let count = 0;
    for (let i = 0; i < n; i += 1) if (!use || use[i]) count += 1;
    const out = new Uint8Array(n);
    if (count <= FIT_SAMPLE) {
      for (let i = 0; i < n; i += 1) if (!use || use[i]) out[i] = 1;
    } else {
      const dirs = [];
      for (let x = -1; x <= 1; x += 1) {
        for (let y = -1; y <= 1; y += 1) {
          for (let z = -1; z <= 1; z += 1) if (x > 0 || (x === 0 && (y > 0 || (y === 0 && z > 0)))) dirs.push([x, y, z]);
        }
      }
      const minAt = new Int32Array(dirs.length).fill(-1);
      const maxAt = new Int32Array(dirs.length).fill(-1);
      const minV = new Float64Array(dirs.length).fill(Infinity);
      const maxV = new Float64Array(dirs.length).fill(-Infinity);
      const stride = Math.ceil(count / (FIT_SAMPLE - 2 * dirs.length));
      let seen = 0;
      for (let i = 0; i < n; i += 1) {
        if (use && !use[i]) continue;
        if (seen % stride === 0) out[i] = 1;
        seen += 1;
        const x = pos[i * 3];
        const y = pos[i * 3 + 1];
        const z = pos[i * 3 + 2];
        for (let d = 0; d < dirs.length; d += 1) {
          const v = x * dirs[d][0] + y * dirs[d][1] + z * dirs[d][2];
          if (v < minV[d]) {
            minV[d] = v;
            minAt[d] = i;
          }
          if (v > maxV[d]) {
            maxV[d] = v;
            maxAt[d] = i;
          }
        }
      }
      for (let d = 0; d < dirs.length; d += 1) {
        if (minAt[d] >= 0) out[minAt[d]] = 1;
        if (maxAt[d] >= 0) out[maxAt[d]] = 1;
      }
    }
    let m = 0;
    for (let i = 0; i < n; i += 1) m += out[i];
    const idx = new Uint32Array(m);
    let w = 0;
    for (let i = 0; i < n; i += 1) {
      if (out[i]) {
        idx[w] = i;
        w += 1;
      }
    }
    return idx;
  }

  /**
   * The label spots (anchor and guide label positions) that belong to shown points: a spot whose
   * nearest shown point is about as near as its nearest point of all. A label of points a filter
   * hid is left out, so a solo still zooms in on what is left. With every point shown that holds
   * for every spot; otherwise the point grid finds the nearest point and then looks for a shown one
   * within the allowed distance (scanning every point per spot is far too slow on large libraries).
   */
  labelSpots(pos, use) {
    const spots = [];
    for (const a of this.anchors) {
      if (a && !a.hideLabel && Array.isArray(a.pos)) spots.push({ pos: a.pos, room: labelRoom(a.label, a.align) });
    }
    for (const l of (this.guides && this.guides.labels) || []) {
      if (l && Array.isArray(l.pos)) spots.push({ pos: l.pos, room: labelRoom(l.text, l.align) });
    }
    const n = pos.length / 3;
    let every = true;
    if (use) {
      for (let i = 0; i < n && every; i += 1) if (!use[i]) every = false;
    }
    const out = [];
    const slack = (0.06 * LAYOUT_RADIUS) ** 2;
    const grid = every ? null : this.gridFor(pos);
    for (const s of spots) {
      const [x, y, z] = s.pos;
      if (![x, y, z].every(Number.isFinite)) continue;
      if (every) {
        out.push(s);
        continue;
      }
      // Distances squared: 1.5² × the nearest of all, plus a little slack for a spot on a point.
      const all = grid.nearest2(x, y, z);
      if (grid.anyWithin(x, y, z, all * 2.25 + slack, use)) out.push(s);
    }
    return out;
  }

  /** The point grid on `pos`: the scene's own (kept until the next setTargets) for its target positions. */
  gridFor(pos) {
    if (pos !== this.to) return new PointGrid(pos, this.gridOptions);
    if (!this.grid) this.grid = new PointGrid(this.to, this.gridOptions);
    return this.grid;
  }

  /**
   * Frame the current layout's sphere (this.fit). `animate`: glide there over `duration` ms,
   * keeping the direction the camera looks from (a form change while auto-rotating stays smooth).
   * `minDist` replaces the cloud forms' floor and `maxDist` caps the result (Map's cluster zoom).
   */
  fitCamera({ animate = false, duration = 1400, minDist, maxDist } = {}) {
    const fit = this.fit || { centre: [0, 0, 0], radius: LAYOUT_RADIUS * 0.9 };
    // Frame inside the part of the canvas no HTML covers, less the label band on top
    // (applyViewOffset centres the view there).
    const { freeW, freeH } = this.freeArea();
    const tanV = Math.tan(THREE.MathUtils.degToRad(FOV / 2));
    // The free area's half-angles, less the margin.
    const tanY = (tanV * freeH) / this.height / FIT_MARGIN;
    const tanX = (tanV * freeW) / this.height / FIT_MARGIN;
    const target = new THREE.Vector3(...fit.centre);
    let dir = this.dims === 2 ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(...viewDirection(this.options.view));
    if (animate && this.dims === 3) {
      const now = this.camera.position.clone().sub(this.controls.target);
      if (now.lengthSq() > 1e-6) dir = now.normalize();
    }
    // Close enough that what is shown fills the free area as seen from `dir`: a flat layout seen
    // from the front comes nearer than its bounding sphere allows. With auto-rotate, near enough
    // for every direction of the turn (about the vertical axis), so nothing leaves the frame later.
    let dist = minDist ?? Math.max((5 * FIT_MARGIN) / Math.sin(Math.atan(Math.min(tanX, tanY) * FIT_MARGIN)), 1);
    const turns = this.turning() ? 12 : 1;
    const look = new THREE.Vector3();
    // Room for the margin labels' text: in 3D, and in 2D on a narrow screen only.
    const room = this.dims === 3 || freeW < LABEL_ROOM_NARROW ? this.roomTan(freeW, tanV) : null;
    for (let t = 0; t < turns; t += 1) {
      look.copy(dir).applyAxisAngle(UP, (t * Math.PI * 2) / turns);
      // A turning view: the labels come round on either side, so the room is kept on both.
      dist = Math.max(dist, this.fitDistance(fit, look, tanX, tanY, turns > 1 ? room : null));
    }
    if (!fit.rel) dist = Math.max(dist, (fit.radius * FIT_MARGIN) / Math.sin(Math.atan(Math.min(tanX, tanY))));
    // A still view: the room only on the side the text runs to, and the picture shifted sideways so
    // dots and labels together sit in the middle of the free area.
    let shift = 0;
    if (turns === 1 && room && fit.rel && fit.room && fit.room.some(Boolean)) {
      const asym = this.fitWithLabels(fit, dir, tanX, dist, room);
      dist = asym.dist;
      shift = (asym.shift * (this.height / 2)) / tanV;
    }
    if (maxDist !== undefined) dist = Math.min(dist, maxDist);
    if (minDist !== undefined) dist = Math.max(dist, minDist);
    if (Math.abs(shift - (this.labelShift || 0)) >= 0.5) {
      this.labelShift = shift;
      this.applyViewOffset();
    }
    const pos = dir.multiplyScalar(dist).add(target);
    this.camera.near = Math.max(this.mapMode ? MAP_NEAR_MIN : NEAR_MIN, dist / 200);
    this.camera.far = Math.max(this.camera.far, dist * 8);
    this.camera.updateProjectionMatrix();
    if (animate && !this.reducedMotion && duration > 0) {
      this.zoomPending = null;
      this.camTween = {
        fromPos: this.camera.position.clone(),
        toPos: pos,
        fromTarget: this.controls.target.clone(),
        toTarget: target,
        start: -1,
        duration,
      };
      this.applyAngleLock();
      this.dirty = true;
      return;
    }
    this.zoomPending = null;
    this.camTween = null;
    this.applyAngleLock();
    this.camera.far = dist * 8;
    this.camera.updateProjectionMatrix();
    this.camera.position.copy(pos);
    this.controls.target.copy(target);
    this.controls.update();
    this.camera.updateMatrixWorld();
    this.updateDepthRange();
  }

  /**
   * The camera distance from the fit's centre, looking from unit vector `dir`, at which every
   * point of fit.rel projects inside ±tanX, ±tanY: per point, d ≥ z + |x| / tanX (and y).
   */
  fitDistance(fit, dir, tanX, tanY, roomTan = null) {
    const rel = fit.rel;
    if (!rel || !rel.length) return 0;
    const room = roomTan && fit.room && fit.room.length === rel.length / 3 ? fit.room : null;
    const right = new THREE.Vector3().crossVectors(UP, dir);
    if (right.lengthSq() < 1e-8) right.set(1, 0, 0);
    right.normalize();
    const up = new THREE.Vector3().crossVectors(dir, right).normalize();
    let d = 0;
    for (let k = 0; k < rel.length; k += 3) {
      const x = rel[k];
      const y = rel[k + 1];
      const z = rel[k + 2];
      const depth = x * dir.x + y * dir.y + z * dir.z; // toward the camera
      const sx = Math.abs(x * right.x + y * right.y + z * right.z);
      const sy = Math.abs(x * up.x + y * up.y + z * up.z);
      d = Math.max(d, depth + sx / tanX, depth + sy / tanY, depth + 1);
      const px = room ? room[k / 3] : 0;
      // A margin label's text beside its spot, on whichever side it comes round to.
      if (px) d = Math.max(d, depth + sx / Math.max(tanX * FIT_MARGIN - roomTan(Math.abs(px)), 0.25 * tanX));
    }
    return d;
  }

  /**
   * For a still view from `dir`: the distance (at least `d0`) at which the points and the margin
   * labels' text fit side by side in ±tanX once centred, and that centring shift (tangent units,
   * + = to the right). A label's text runs to the right for room > 0 while world +x points right on
   * screen, else to the left (projectAnchors flips it the same way).
   */
  fitWithLabels(fit, dir, tanX, d0, roomTan) {
    const { rel, room } = fit;
    const right = new THREE.Vector3().crossVectors(UP, dir);
    if (right.lengthSq() < 1e-8) right.set(1, 0, 0);
    right.normalize();
    const mirror = right.x >= 0 ? 1 : -1;
    const extents = (d) => {
      let lo = Infinity;
      let hi = -Infinity;
      for (let k = 0; k < rel.length; k += 3) {
        const x = rel[k];
        const y = rel[k + 1];
        const z = rel[k + 2];
        const ahead = d - (x * dir.x + y * dir.y + z * dir.z);
        if (ahead < 1) return [-Infinity, Infinity];
        const t = (x * right.x + y * right.y + z * right.z) / ahead;
        lo = Math.min(lo, t);
        hi = Math.max(hi, t);
        const px = room[k / 3];
        if (px) {
          const end = t + Math.sign(px) * mirror * roomTan(Math.abs(px));
          lo = Math.min(lo, end);
          hi = Math.max(hi, end);
        }
      }
      return [lo, hi];
    };
    const fits = (d) => {
      const [lo, hi] = extents(d);
      return hi - lo <= 2 * tanX;
    };
    let d = d0;
    if (!fits(d)) {
      let a = d0;
      let b = d0 * 2;
      while (!fits(b) && b < d0 * 16) b *= 2;
      for (let i = 0; i < 30; i += 1) {
        const mid = (a + b) / 2;
        if (fits(mid)) b = mid;
        else a = mid;
      }
      d = b;
    }
    const [lo, hi] = extents(d);
    return { dist: d, shift: Number.isFinite(lo + hi) ? -(lo + hi) / 2 : 0 };
  }

  /** CSS px of label room → the tangent it takes from the free area's half-width (at most LABEL_ROOM_MAX of it). */
  roomTan(freeW, tanV) {
    const perPx = tanV / (this.height / 2);
    return (px) => Math.min(px, LABEL_ROOM_MAX * freeW) * perPx;
  }

  /** The insets the camera frames inside: the HTML's, plus the label band at the top. */
  frameInsets() {
    const { left, right, top, bottom } = this.insets;
    // At most a tenth of the height: on a small screen the band must not eat the cloud.
    return { left, right, top: top + Math.min(LABEL_BAND, this.height * 0.1), bottom };
  }

  /** The size of the canvas area the camera frames in (never less than a third of it). */
  freeArea() {
    const { left, right, top, bottom } = this.frameInsets();
    return {
      freeW: Math.max(this.width / 3, this.width - left - right),
      freeH: Math.max(this.height / 3, this.height - top - bottom),
    };
  }

  /** Shift the projection so the view's centre sits in the middle of the free area. */
  applyViewOffset() {
    const { left, right, top, bottom } = this.frameInsets();
    const { freeW, freeH } = this.freeArea();
    // The shift that centres the free area, limited so the free area stays on the canvas.
    // Plus the sideways shift that centres dots and margin labels together (fitWithLabels).
    const dx =
      Math.max(-(this.width - freeW) / 2, Math.min((this.width - freeW) / 2, (left - right) / 2)) + (this.labelShift || 0);
    const dy = Math.max(-(this.height - freeH) / 2, Math.min((this.height - freeH) / 2, (top - bottom) / 2));
    if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) this.camera.clearViewOffset();
    else this.camera.setViewOffset(this.width, this.height, -dx, -dy, this.width, this.height);
    this.camera.updateProjectionMatrix();
    this.dirty = true;
  }

  stepCamera(now) {
    const tw = this.camTween;
    if (!tw) return;
    if (this.userMoved) {
      // The user took over mid-glide: lock a 2D view flat again, or it stays half tilted until R.
      this.camTween = null;
      this.applyAngleLock();
      return;
    }
    if (tw.start < 0) tw.start = now;
    const x = Math.min(1, (now - tw.start) / tw.duration);
    const e = easeInOutCubic(x);
    this.camera.position.lerpVectors(tw.fromPos, tw.toPos, e);
    this.controls.target.lerpVectors(tw.fromTarget, tw.toTarget, e);
    if (x >= 1) {
      this.camTween = null;
      // A centerOn() glide leaves a view the person chose (a hit they stepped to), not a framing to restore.
      if (tw.thenUser) this.userMoved = true;
      this.applyAngleLock();
    }
    this.dirty = true;
  }

  resize() {
    const w = Math.max(1, this.container.clientWidth);
    const h = Math.max(1, this.container.clientHeight);
    if (w === this.width && h === this.height && this.sized) return;
    this.sized = true;
    this.width = w;
    this.height = h;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.applyViewOffset();
    if (this.composer) this.composer.setSize(w, h);
    if (this.options.bloom === 'auto') this.applyBloom();
    this.updateScale();
    if (!this.userMoved) this.fitCamera();
    this.dirty = true;
  }

  /** CSS px per world unit at distance 1: (h/2) / tan(fov/2). */
  projection() {
    return this.height / 2 / Math.tan(THREE.MathUtils.degToRad(FOV / 2));
  }

  /** The pixel ratio of the canvas: the screen's, at most PHOTO_PIXEL_RATIO while photos are drawn. */
  stepPixelRatio() {
    const want = this.photos.count ? Math.min(this.pixelRatio, PHOTO_PIXEL_RATIO) : this.pixelRatio;
    if (want === this.renderer.getPixelRatio()) return;
    this.renderer.setPixelRatio(want);
    if (this.composer) this.composer.setPixelRatio(want);
    this.updateScale();
  }

  updateScale() {
    const proj = this.projection();
    this.material.uniforms.uScale.value = BASE_SIZE * proj * this.options.pointScale;
    this.material.uniforms.uProj.value = proj;
    this.material.uniforms.uStarScale.value = this.options.pointScale;
    this.material.uniforms.uPixelRatio.value = this.renderer.getPixelRatio();
    this.nebulaMaterial.uniforms.uScale.value = proj;
    this.nebulaMaterial.uniforms.uPixelRatio.value = this.renderer.getPixelRatio();
  }

  /**
   * Very many visible points: all halos a little fainter (10k points at 0.4, ≤ 1500 at full). Also switches the
   * drift off or on when the shown count crosses DRIFT_MAX_SHOWN.
   */
  updateDensity() {
    this.shown = this.visibleCount();
    if (this.drifting !== this.driftActive()) this.applyMotionUniforms();
    const k = densityOf(this.shown);
    this.material.uniforms.uDensity.value = k;
    // The gain floors hold fully up to ~1500 points and are gone at ~10k (density 0.39).
    this.material.uniforms.uFloor.value = Math.min(1, Math.max(0, (k - 0.4) / 0.6));
  }

  visibleCount() {
    let visible = 0;
    for (let i = 0; i < this.n; i += 1) visible += this.mask[i] ? 1 : 0;
    return visible;
  }

  ensureComposer() {
    if (this.composer) return;
    const composer = new EffectComposer(this.renderer);
    composer.addPass(new RenderPass(this.scene, this.camera));
    // Added light piles up far above 1 in a dense core (the buffer is half float); unclamped, the
    // bloom's widest mip spreads that over the whole screen as a grey haze. Clamp it first.
    composer.addPass(
      new ShaderPass({
        uniforms: { tDiffuse: { value: null } },
        vertexShader: 'varying vec2 vUv; void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
        fragmentShader: 'uniform sampler2D tDiffuse; varying vec2 vUv; void main() { gl_FragColor = min(texture2D(tDiffuse, vUv), vec4(1.0)); }',
      }),
    );
    // Strength, radius, threshold: only the densest cores and the brightest dots pass the
    // threshold (the fragment shader hands linear light to it), so the halos stay ours. At 0.45 /
    // 0.85 every white dot got a white glow and the clusters lost their colour.
    const bloom = new UnrealBloomPass(new THREE.Vector2(this.width / 2, this.height / 2), BLOOM.strength, 0, BLOOM.threshold);
    // Half resolution: the glow is soft anyway, and this halves the cost of every mip.
    const setSize = bloom.setSize.bind(bloom);
    bloom.setSize = (w, h) => setSize(Math.max(1, Math.round(w / 2)), Math.max(1, Math.round(h / 2)));
    // Weight the fine mips only (radius 0 keeps these factors as they are): the coarse ones turn the sum of many
    // bright dots into a wide grey glow over the middle of the screen.
    bloom.compositeMaterial.uniforms.bloomFactors.value = BLOOM.factors.slice();
    composer.addPass(bloom);
    // The photos after the bloom, so they cover the stars' glow and get none of their own, and before the OutputPass,
    // which turns the whole picture from linear light into sRGB.
    const photos = new RenderPass(this.photos.scene, this.camera);
    photos.clear = false;
    composer.addPass(photos);
    composer.addPass(new OutputPass());
    composer.setSize(this.width, this.height);
    this.composer = composer;
    this.bloomPass = bloom;
  }

  // -------------------------------------------------------------------------------------------
  // The loop
  // -------------------------------------------------------------------------------------------

  start() {
    if (this.disposed || this.contextLost || this.raf || document.hidden) return;
    this.lastTime = 0;
    this.fpsMeter.reset();
    this.raf = requestAnimationFrame(this.tick);
  }

  stop() {
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
  }

  /** Handle a restored WebGL context, guarding warmup() so dirty/listeners/start always run. */
  restoreContext() {
    this.contextLost = false;
    // three re-creates its GL state; buffers upload again on the next render. The composer's
    // render targets and passes belonged to the lost context: build it again.
    this.disposeComposer();
    this.photos.contextRestored();
    this.applyBloom();
    try {
      this.warmup();
    } catch (err) {
      console.warn('warmup after restore:', err?.message ?? err);
    }
    this.markAllDirty();
    for (const cb of this.listeners.contextLost) cb(false);
    this.start();
  }

  /**
   * Eagerly prepare the GPU and spatial structures while the loading screen is shown:
   * builds PointGrid if targets exist, compiles the star/nebula scene, and warms up PhotoQuads
   * (DataArrayTexture storage + GLSL 3 shader pipeline). Safe on headless/test renderers.
   */
  warmup() {
    if (this.disposed || this.contextLost) return;
    if (this.n > 0 && this.to && this.to.length === this.n * 3) this.gridFor(this.to);
    if (typeof this.renderer?.compile === 'function') this.renderer.compile(this.scene, this.camera);
    this.photos.warmup(this.renderer, this.camera);
  }

  /**
   * Subscribe (or pass null to unsubscribe) to per-frame diagnostic timings.
   * When null, frame() skips all phase timing calls and allocations.
   * @param {((sample: object) => void) | null} cb
   * @returns {() => void}
   */
  setDiagnostics(cb) {
    const fn = typeof cb === 'function' ? cb : null;
    this.diagListener = fn;
    return () => {
      if (this.diagListener === fn) this.diagListener = null;
    };
  }

  /** Aggregate rendering metadata for the diagnostics report (never includes private photo data). */
  diagnosticsInfo() {
    return {
      quadCount: this.photos.count,
      viewport: { width: this.width, height: this.height },
      dpr: typeof this.renderer?.getPixelRatio === 'function' ? this.renderer.getPixelRatio() : 1,
      renderer: glRendererName(this.renderer),
    };
  }

  frame(now) {
    this.raf = 0;
    if (this.disposed) return;
    const rawGap = this.lastTime ? now - this.lastTime : 0;
    const dt = this.lastTime ? Math.min(0.1, rawGap / 1000) : 1 / 60;
    this.lastTime = now;
    const fps = this.fpsMeter.tick(now);
    if (fps !== null) for (const cb of this.listeners.fps) cb(fps);

    const diag = this.diagListener;
    const tFrame0 = diag ? performance.now() : 0;
    const quadsBefore = diag ? this.photos.count : 0;

    if (this.transition) this.stepTransition(now);
    this.stepAlpha(dt);
    this.stepNebula(dt);
    this.stepCamera(now);

    const tCtrl0 = diag ? performance.now() : 0;
    const moved = this.controls.update(dt);
    const zoomed = this.stepZoom(dt);
    const controlsMs = diag ? performance.now() - tCtrl0 : 0;

    if (moved || zoomed || this.controls.autoRotate) this.dirty = true;
    this.stepTime(now, dt);
    if (this.dirty) this.updateDepthRange();

    const tMap0 = diag ? performance.now() : 0;
    this.stepMap(now);
    const mapMs = diag ? performance.now() - tMap0 : 0;

    let photoTimings = null;
    if (diag) photoTimings = this.stepPhotos(dt, true);
    else this.stepPhotos(dt);

    const tPick0 = diag ? performance.now() : 0;
    if (this.dirty) this.repick(now);
    this.followHover(now);
    const pickMs = diag ? performance.now() - tPick0 : 0;

    let renderMs = 0;
    if (this.dirty) {
      this.dirty = false;
      const tRender0 = diag ? performance.now() : 0;
      if (this.composer && this.bloomActive()) this.composer.render(dt);
      else {
        this.renderer.render(this.scene, this.camera);
        if (this.photos.count) {
          this.renderer.autoClear = false;
          this.renderer.render(this.photos.scene, this.camera);
          this.renderer.autoClear = true;
        }
      }
      renderMs = diag ? performance.now() - tRender0 : 0;
      for (const cb of this.listeners.frame) cb(this);
      if (!this.firstFrameDone && this.n > 0) {
        this.firstFrameDone = true;
        const done = this.listeners.firstFrame;
        this.listeners.firstFrame = [];
        for (const cb of done) cb();
      }
    }

    if (diag) {
      const total = performance.now() - tFrame0;
      diag({
        at: now,
        frameGap: rawGap,
        total,
        controls: controlsMs,
        map: mapMs,
        photosLook: photoTimings ? photoTimings.look : 0,
        photosUpload: photoTimings ? photoTimings.upload : 0,
        photosPlace: photoTimings ? photoTimings.place : 0,
        pixelRatio: photoTimings ? photoTimings.pixelRatio : 0,
        pick: pickMs,
        render: renderMs,
        quadsBefore,
        quadsAfter: this.photos.count,
        fps: this.fpsMeter.fps,
      });
    }
    this.raf = requestAnimationFrame(this.tick);
  }

  /** Update *Map* vector map lines and screen-space cluster grouping (no-op on other forms). */
  stepMap(now = performance.now()) {
    if (!this.mapMode) return;
    // Zoomed out well past an opened spot (wheel, pinch or a flight): it closes, as "Close (Esc)" does.
    if (this.openedSpot && this.cameraDistance() > this.openedSpot.closeDist) this.closeMapSpot();
    const target = this.controls.target;
    if (this.mapTiles.update(true, this.camera, target, this.width, this.height, this.insets)) this.dirty = true;
    // Under the street-level map its own coast replaces Natural Earth's coarser one.
    this.mapLines.cover = this.mapTiles.cover;
    if (this.mapLines.update(true, this.camera, target, this.width, this.height)) this.dirty = true;
    if (!this.n || this.transition || this.to.length !== this.n * 3) {
      if (this.mapClusters !== null) {
        this.mapClusters = null;
        this.mapClustersVersion += 1;
        this.mapClustersSeen = null;
      }
      return;
    }
    this.camera.updateMatrixWorld();
    const matrix = (this.mapMatrix ??= new THREE.Matrix4()).multiplyMatrices(
      this.camera.projectionMatrix,
      this.camera.matrixWorldInverse,
    );
    const proj = this.projection();
    const dist = this.cameraDistance();
    const pxPerWorld = proj / Math.max(0.0001, dist);
    const cellWorld = snapCellSize(MAP_CLUSTER_CELL_PX / pxPerWorld);
    const seen = this.mapClustersSeen;
    const stateSame =
      seen &&
      seen.mask === this.mask &&
      seen.emphasis === this.emphasis &&
      seen.to === this.to &&
      seen.width === this.width &&
      seen.height === this.height &&
      seen.opened === this.openedSpot &&
      seen.cellWorld === cellWorld;
    if (stateSame) {
      if (seen.matrix.equals(matrix)) {
        seen.lastMatrix.copy(matrix);
        seen.pending = false;
        return;
      }
      const stopped = seen.lastMatrix.equals(matrix);
      const panPx = Math.hypot(target.x - seen.targetX, target.y - seen.targetY) * pxPerWorld;
      const largeMove = panPx >= Math.max(this.width, this.height) * 0.25;
      const elapsed = now - seen.builtAt;
      // While moving within the same zoom step, throttle rebuilds to ~100 ms; flush immediately when the camera stops.
      if (!stopped && !largeMove && elapsed >= 0 && elapsed < 100) {
        seen.lastMatrix.copy(matrix);
        seen.pending = true;
        this.reprojectMapClusters(matrix.elements);
        this.dirty = true;
        return;
      }
    }
    this.mapClustersSeen = {
      matrix: matrix.clone(),
      lastMatrix: matrix.clone(),
      mask: this.mask,
      emphasis: this.emphasis,
      to: this.to,
      width: this.width,
      height: this.height,
      opened: this.openedSpot,
      cellWorld,
      targetX: target.x,
      targetY: target.y,
      builtAt: now,
      pending: false,
    };
    const res = buildMapClusters({
      pos: this.to,
      mask: this.mask,
      matrix: matrix.elements,
      proj,
      dist,
      width: this.width,
      height: this.height,
      emphasis: this.emphasis,
      skip: this.openedSpot ? this.openedSpot.members : null,
    });
    const hiddenSet = res.memberSet.slice();
    const byRep = new Map();
    for (const c of res.clusters) {
      if (c.count >= 2) {
        hiddenSet[c.index] = 0;
        byRep.set(c.index, c);
      }
    }
    this.mapClusters = { ...res, hiddenSet, byRep };
    this.mapClustersVersion += 1;
    this.applyAlphaTargets(this.reducedMotion);
    this.dirty = true;
  }

  /** Reproject cached *Map* cluster screen coords through the current matrix while rebuilds are throttled. */
  reprojectMapClusters(m) {
    if (!this.mapClusters) return;
    const width = this.width;
    const height = this.height;
    const m0 = m[0];
    const m1 = m[1];
    const m3 = m[3];
    const m4 = m[4];
    const m5 = m[5];
    const m7 = m[7];
    const m8 = m[8];
    const m9 = m[9];
    const m11 = m[11];
    const m12 = m[12];
    const m13 = m[13];
    const m15 = m[15];
    for (const c of this.mapClusters.clusters) {
      const wx = c.wx;
      const wy = c.wy;
      const wz = c.wz;
      const d = m3 * wx + m7 * wy + m11 * wz + m15;
      if (!(d > 0)) {
        c.x = -1e9;
        c.y = -1e9;
        continue;
      }
      c.x = (((m0 * wx + m4 * wy + m8 * wz + m12) / d) * 0.5 + 0.5) * width;
      c.y = ((-(m1 * wx + m5 * wy + m9 * wz + m13) / d) * 0.5 + 0.5) * height;
    }
  }

  /** The photos of this frame; before repick(), which must meet them. */
  stepPhotos(dt, measure = false) {
    const timings = measure ? { look: 0, upload: 0, place: 0, pixelRatio: 0 } : null;
    if (!this.dirty && !this.photos.active) return timings;
    this.photos.step(this, dt, timings);
    if (timings) {
      const t = performance.now();
      this.stepPixelRatio();
      timings.pixelRatio = performance.now() - t;
    } else {
      this.stepPixelRatio();
    }
    // The large star of a highlighted point would shine through its photo; the photo has a frame instead.
    const h = this.highlighted;
    if (h !== null) this.hiMesh.visible = !this.photos.covered[h];
    this.dirty = true;
    return timings;
  }

  /**
   * The drift clock and the breathing; with drift on, every frame is drawn. Both settle while photos are drawn: close
   * by, the same motion would slide the photos under the pointer.
   */
  stepTime(now, dt = 0) {
    if (!this.driftActive()) return;
    this.time = (now - this.t0) / 1000;
    this.calm += ((this.photos.count ? 0 : 1) - this.calm) * (1 - Math.exp(-CALM_PER_S * dt));
    this.material.uniforms.uDrift.value = this.driftAmp();
    this.breath = 1 + BREATH * this.calm * Math.sin(this.time * BREATH_HZ);
    this.material.uniforms.uTime.value = this.time;
    this.material.uniforms.uBreath.value = this.breath;
    this.nebulaMaterial.uniforms.uBreath.value = this.breath;
    // The guides breathe with the points (their own small drift is not worth it).
    if (this.guideMesh) this.guideMesh.scale.setScalar(this.breath);
    this.dirty = true;
  }

  /** The far fade runs over the layout's depth as seen from the camera now. */
  updateDepthRange() {
    const dist = this.camera.position.distanceTo(this.controls.target);
    const r = this.fit ? this.fit.radius : LAYOUT_RADIUS;
    this.material.uniforms.uDepthRange.value.set(dist - r * 0.5, dist + r * 0.9);
    this.material.uniforms.uFocus.value = dist;
    // The near plane follows the distance (the user zooms in to MIN_DISTANCE / MAP_MIN_DISTANCE; fitCamera only sets
    // it for its own distance), with 1 % of hysteresis so a still camera never rebuilds the projection.
    const near = Math.max(this.mapMode ? MAP_NEAR_MIN : NEAR_MIN, dist / 200);
    if (Math.abs(near - this.camera.near) > this.camera.near * 0.01) {
      this.camera.near = near;
      this.camera.updateProjectionMatrix();
    }
  }

  stepNebula(dt) {
    if (!this.nebulaMesh) return;
    // Hidden while points move; dimmer while one point is highlighted or others are emphasised (the rest is dimmed
    // too), as dim as the emphasis' look asks.
    let target = 1;
    if (this.transition) target = 0;
    else if (this.emphasis) target = Math.min(this.emphasisLook.nebula, this.highlighted === null ? 1 : NEBULA_DIM);
    else if (this.highlighted !== null) target = NEBULA_DIM;
    if (this.nebulaOpacity === target) return;
    const step = this.reducedMotion ? 1 : 1 - Math.exp(-(target ? 2.5 : 6) * dt);
    this.nebulaOpacity += (target - this.nebulaOpacity) * step;
    if (Math.abs(target - this.nebulaOpacity) < 0.01) this.nebulaOpacity = target;
    this.nebulaMaterial.uniforms.uOpacity.value = this.nebulaOpacity;
    this.dirty = true;
  }

  stepTransition(now) {
    const tr = this.transition;
    if (tr.start < 0) tr.start = now;
    const elapsed = now - tr.start;
    const { from, to, current, delay, n } = this;
    const ease = tr.ease || easeInOutCubic;
    for (let i = 0; i < n; i += 1) {
      const x = Math.min(1, Math.max(0, (elapsed - delay[i]) / tr.duration));
      const e = ease(x);
      const k = i * 3;
      current[k] = from[k] + (to[k] - from[k]) * e;
      current[k + 1] = from[k + 1] + (to[k + 1] - from[k + 1]) * e;
      current[k + 2] = from[k + 2] + (to[k + 2] - from[k + 2]) * e;
    }
    this.positionsChanged();
    if (elapsed >= tr.duration + tr.stagger) {
      current.set(to);
      this.positionsChanged();
      this.transition = null;
      this.finishTransition();
    }
  }

  finishTransition() {
    if (this.highlighted !== null) this.highlight(this.highlighted);
    for (const cb of this.listeners.transitionEnd) cb();
  }

  positionsChanged() {
    const attr = this.geometry.attributes.position;
    if (attr) attr.needsUpdate = true;
    this.updateMarkers();
    if (this.highlighted !== null) {
      const hp = this.hiGeometry.attributes.position;
      hp.array.set(this.positionOf(this.highlighted));
      hp.needsUpdate = true;
    }
    this.dirty = true;
  }

  /**
   * alpha → mask × (the highlighted point 1; emphasised points 1, or EMPHASIS_ALPHA while a point is highlighted; the
   * rest DIM_ALPHA while a point is highlighted, the emphasis look's `dim` while points are emphasised (the darker of
   * the two when both), else 1), exponentially; `jump` sets it at once. A point that is a photo now (photoQuads.js
   * `covered`) goes to 0.
   */
  applyAlphaTargets(jump) {
    const { alpha, mask, n } = this;
    const { covered } = this.photos;
    const hidden = this.mapMode && this.mapClusters ? this.mapClusters.hiddenSet : null;
    const h = this.highlighted;
    const emph = this.emphasis;
    let changed = false;
    const f = jump ? 1 : this.alphaStep;
    // This runs every frame over every point. Nothing highlighted or emphasised (the usual case) gets its own plain
    // loop: one expression mixing null checks per point ran at half the speed (0.76 against 0.33 ms
    // on large libraries). The other loop compares numbers only.
    if (h === null && emph === null && hidden === null) {
      for (let i = 0; i < n; i += 1) {
        const target = mask[i] && !covered[i] ? 1 : 0;
        const d = target - alpha[i];
        if (d === 0) continue;
        alpha[i] = Math.abs(d) < 0.004 ? target : alpha[i] + d * f;
        changed = true;
      }
    } else {
      const hi = h === null ? -1 : h;
      const lit = h === null ? 1 : EMPHASIS_ALPHA;
      let rest = 1;
      if (emph !== null) rest = h !== null ? Math.min(DIM_ALPHA, this.emphasisLook.dim) : this.emphasisLook.dim;
      else if (h !== null) rest = DIM_ALPHA;
      for (let i = 0; i < n; i += 1) {
        const folded = hidden !== null && hidden[i];
        const target = mask[i] && !covered[i] && !folded ? (i === hi ? 1 : emph !== null && emph[i] ? lit : rest) : 0;
        const d = target - alpha[i];
        if (d === 0) continue;
        alpha[i] = Math.abs(d) < 0.004 ? target : alpha[i] + d * f;
        changed = true;
      }
    }
    if (changed) {
      const attr = this.geometry.attributes.aAlpha;
      if (attr) attr.needsUpdate = true;
      this.updateMarkers(true);
      this.dirty = true;
    }
  }

  stepAlpha(dt) {
    this.alphaStep = 1 - Math.exp(-FADE_PER_S * dt);
    this.applyAlphaTargets(this.reducedMotion);
  }

  // -------------------------------------------------------------------------------------------
  // Picking, in screen space
  // -------------------------------------------------------------------------------------------

  /**
   * The photo under (x, y) CSS px, else the visible point nearest to it within its sprite's reach, or null. While the
   * points stand at their targets it only tests the points of the grid cells near the ray through (x, y); while they
   * move (a transition) it tests every point (pickBrute). The same answer either way: the per-point
   * test is the same, ties go to the lower index as in its loop, and the grid only skips points that cannot be in
   * reach. While a search shows only its hits (setEmphasis `only`) every other point and photo is passed over: a hit
   * next to the pointer is found, the photo of a non-hit over it is not.
   */
  pick(x, y) {
    if (!this.n) return null;
    const only = this.pickOnly();
    // The rectangles are the last frame's: a photo the legend hid, or a form switch began, since then is not there.
    const photo = this.transition ? null : this.photos.pick(x, y, only);
    if (photo !== null && this.mask[photo]) return photo;
    if (this.transition || this.to.length !== this.n * 3) return this.pickBrute(x, y);
    const grid = this.gridFor(this.to);
    if (!grid.count) return null;
    const cam = this.camera;
    cam.updateMatrixWorld();
    const m = (this.pickMatrix || (this.pickMatrix = new THREE.Matrix4())).multiplyMatrices(
      cam.projectionMatrix,
      cam.matrixWorldInverse,
    ).elements;
    const view = cam.matrixWorldInverse.elements;
    const viewProj = this.material.uniforms.uProj.value;
    const starScale = this.material.uniforms.uStarScale.value;
    const focus = this.material.uniforms.uFocus.value;
    const density = this.material.uniforms.uDensity.value;
    const { current, mask, sizes, seeds, width, height } = this;
    // On Map the photos a cluster stands in for are not drawn, so they are not there to hover or click.
    const hidden = this.mapMode && this.mapClusters ? this.mapClusters.hiddenSet : null;
    const b = this.breath;
    const amp = this.driftAmp();

    // How far from the ray a point that can be hit lies. Drawn at current × breath + drift, a point is within
    // `slack` of its place in the grid (current = to while nothing moves). On screen it is within its reach (px) of
    // (x, y), so at depth d within reach(d) · d / proj world units of the ray; forceNear keeps reach(d) · d monotonic.
    const slack = Math.abs(b - 1) * grid.maxNorm + amp * Math.sqrt(3);
    let maxDepth = -Infinity;
    for (let c = 0; c < 8; c += 1) {
      const cx = c & 1 ? grid.hi[0] + slack : grid.lo[0] - slack;
      const cy = c & 2 ? grid.hi[1] + slack : grid.lo[1] - slack;
      const cz = c & 4 ? grid.hi[2] + slack : grid.lo[2] - slack;
      maxDepth = Math.max(maxDepth, -(view[2] * cx + view[6] * cy + view[10] * cz + view[14]));
    }
    if (!(maxDepth > 0)) return null;
    const pe = cam.projectionMatrix.elements;
    const proj = Math.min(Math.abs(pe[0]) * 0.5 * width, Math.abs(pe[5]) * 0.5 * height);
    const reachPx = Math.max(6, coreDiameter(this.maxSize, focus, maxDepth, density, viewProj, starScale, true) * 0.5 + 4);
    const radius = (reachPx * maxDepth) / proj + slack;
    // The ray from the camera through (x, y).
    const o = (this.rayOrigin || (this.rayOrigin = new THREE.Vector3())).setFromMatrixPosition(cam.matrixWorld);
    const u = (this.rayDir || (this.rayDir = new THREE.Vector3()))
      .set((x / width) * 2 - 1, -(y / height) * 2 + 1, 0.5)
      .unproject(cam)
      .sub(o)
      .normalize();

    const items = grid.items;
    const time = this.time;
    const at = this.pickAt || (this.pickAt = [0, 0, 0]);
    let best = null;
    let bestScore = Infinity;
    grid.forEachCellNearRay(o.x, o.y, o.z, u.x, u.y, u.z, radius, (start, end) => {
      for (let p = start; p < end; p += 1) {
        const i = items[p];
        if (!mask[i] || (hidden && hidden[i]) || (only && !only[i])) continue;
        // From here on the per-point test of pickBrute().
        at[0] = current[i * 3] * b;
        at[1] = current[i * 3 + 1] * b;
        at[2] = current[i * 3 + 2] * b;
        if (amp) driftInto(at, seeds[i], time, amp);
        const px = at[0];
        const py = at[1];
        const pz = at[2];
        const w = m[3] * px + m[7] * py + m[11] * pz + m[15];
        if (w <= 0) continue;
        const sx = ((m[0] * px + m[4] * py + m[8] * pz + m[12]) / w) * 0.5 * width + width / 2;
        const sy = (-(m[1] * px + m[5] * py + m[9] * pz + m[13]) / w) * 0.5 * height + height / 2;
        const dx = sx - x;
        const dy = sy - y;
        const d2 = dx * dx + dy * dy;
        const depth = -(view[2] * px + view[6] * py + view[10] * pz + view[14]);
        const core = coreDiameter(sizes[i] || 1, focus, depth, density, viewProj, starScale);
        const reach = Math.max(6, core * 0.5 + 4);
        if (d2 > reach * reach) continue;
        const score = d2 + depth * 1e-4;
        // Ties: the lower index, as a loop in index order keeps the first.
        if (score < bestScore || (score === bestScore && i < best)) {
          bestScore = score;
          best = i;
        }
      }
    });
    return best;
  }

  /** pick() by testing every point, for while the points move between their places. */
  pickBrute(x, y) {
    if (!this.n) return null;
    const cam = this.camera;
    cam.updateMatrixWorld();
    const m = (this.pickMatrix || (this.pickMatrix = new THREE.Matrix4())).multiplyMatrices(
      cam.projectionMatrix,
      cam.matrixWorldInverse,
    ).elements;
    const view = cam.matrixWorldInverse.elements;
    const viewProj = this.material.uniforms.uProj.value;
    const starScale = this.material.uniforms.uStarScale.value;
    const focus = this.material.uniforms.uFocus.value;
    const density = this.material.uniforms.uDensity.value;
    const { current, mask, sizes, seeds, n, width, height } = this;
    const hidden = this.mapMode && this.mapClusters ? this.mapClusters.hiddenSet : null;
    const only = this.pickOnly();
    // Where each point is drawn now: its place × the breathing + its drift (as in the shader).
    const b = this.breath;
    const amp = this.driftAmp();
    const at = this.pickAt || (this.pickAt = [0, 0, 0]);
    let best = null;
    let bestScore = Infinity;
    for (let i = 0; i < n; i += 1) {
      if (!mask[i] || (hidden && hidden[i]) || (only && !only[i])) continue;
      at[0] = current[i * 3] * b;
      at[1] = current[i * 3 + 1] * b;
      at[2] = current[i * 3 + 2] * b;
      if (amp) driftInto(at, seeds[i], this.time, amp);
      const px = at[0];
      const py = at[1];
      const pz = at[2];
      const w = m[3] * px + m[7] * py + m[11] * pz + m[15];
      if (w <= 0) continue;
      const sx = ((m[0] * px + m[4] * py + m[8] * pz + m[12]) / w) * 0.5 * width + width / 2;
      const sy = (-(m[1] * px + m[5] * py + m[9] * pz + m[13]) / w) * 0.5 * height + height / 2;
      const dx = sx - x;
      const dy = sy - y;
      const d2 = dx * dx + dy * dy;
      // The core's radius plus a few px of slack, at least 6 px: a large dot is hit over its whole
      // core, a tiny one still within a comfortable reach.
      const depth = -(view[2] * px + view[6] * py + view[10] * pz + view[14]);
      const core = coreDiameter(sizes[i] || 1, focus, depth, density, viewProj, starScale);
      const reach = Math.max(6, core * 0.5 + 4);
      if (d2 > reach * reach) continue;
      // Nearest on screen wins; among equals, the one closer to the camera.
      const score = d2 + depth * 1e-4;
      if (score < bestScore) {
        bestScore = score;
        best = i;
      }
    }
    return best;
  }

  localXY(e) {
    const r = this.renderer.domElement.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }

  pointerMove(e) {
    if (e.buttons) {
      // Dragging the view: no hover card frozen where the point was. pointerUp picks again.
      this.pointer = null;
      this.setHovered(null, null);
      return;
    }
    this.down = null; // no button down: a press that ended off the canvas is over
    const { x, y } = this.localXY(e);
    this.pointer = { x, y };
    this.lastPick = performance.now();
    this.setHovered(this.pick(x, y), { x, y });
  }

  /**
   * The pointer rests on the canvas while the cloud moves under it (auto-rotate, drift, a
   * transition, a camera glide): pick again, so the hover card follows what is under the cursor.
   * Throttled; nothing while a button is down (a drag) or the pointer is off the canvas.
   */
  repick(now) {
    if (!this.pointer || this.down || now - this.lastPick < REPICK_MS) return;
    this.lastPick = now;
    const { x, y } = this.pointer;
    this.setHovered(this.pick(x, y), { x, y });
  }

  /**
   * Tells the hover listeners when the point under the pointer changes (a pin always tells), and
   * remembers where the point was on screen then, so followHover() can keep the card on it.
   */
  setHovered(index, at, how = 'pointer') {
    if (index === this.hovered && how !== 'pin') return;
    this.hovered = index;
    this.hoverRef = null;
    if (index !== null && at) {
      const p = this.project(this.positionOf(index));
      this.hoverRef = { dx: at.x - p.x, dy: at.y - p.y, x: at.x, y: at.y, t: performance.now() };
    }
    this.renderer.domElement.style.cursor = index === null || how === 'pin' ? '' : 'pointer';
    for (const cb of this.listeners.hover) cb(index, at, how);
  }

  /**
   * The hovered point moved on screen (a camera glide or refit, a transition, auto-rotate): tell
   * the listeners its new spot, throttled, and a last time when it stands still. One projection a
   * frame, only while a card is up.
   */
  followHover(now) {
    const ref = this.hoverRef;
    if (!ref || this.hovered === null) return;
    const p = this.project(this.positionOf(this.hovered));
    const x = p.x + ref.dx;
    const y = p.y + ref.dy;
    const dist = Math.hypot(x - ref.x, y - ref.y);
    if (dist < 0.5 || (dist < HOVER_STEP && this.dirty) || now - ref.t < HOVER_MS) return;
    ref.x = x;
    ref.y = y;
    ref.t = now;
    const at = { x, y };
    for (const cb of this.listeners.hover) cb(this.hovered, at, 'follow');
  }

  wheel(e) {
    e.preventDefault();
    e.stopPropagation();
    const { x, y } = this.localXY(e);
    this.zoomByWheel(x, y, e.deltaY, e.deltaMode);
  }

  /**
   * Queue a smooth zoom toward CSS pixel (x, y). Uses OrbitControls' exponential law so splitting one 100 px
   * wheel notch into ten 10 px trackpad events yields the same total zoom.
   * @param {number} x  CSS px in the container
   * @param {number} y  CSS px in the container
   * @param {number} deltaY  wheel delta (negative zooms in, positive zooms out)
   * @param {number} [deltaMode]  DOM WheelEvent.deltaMode (0 px, 1 lines, 2 pages)
   */
  zoomByWheel(x, y, deltaY, deltaMode = 0) {
    if (!Number.isFinite(deltaY) || deltaY === 0 || !this.width || !this.height) return;
    let px = deltaY;
    if (deltaMode === 1) px *= WHEEL_LINE_PX;
    else if (deltaMode === 2) px *= this.height;
    px = Math.max(-WHEEL_MAX_PX, Math.min(WHEEL_MAX_PX, px));
    const deltaLog = (px / 100) * this.options.zoomSpeed * Math.log(1 / 0.95);
    this.userMoved = true;
    this.camTween = null;
    this.applyAngleLock();
    if (!this.zoomPending) {
      this.zoomPending = { log: deltaLog, x, y, depth: this.zoomAnchorDepth(x, y) };
    } else {
      if (Math.hypot(x - this.zoomPending.x, y - this.zoomPending.y) > 4) {
        this.zoomPending.x = x;
        this.zoomPending.y = y;
        this.zoomPending.depth = this.zoomAnchorDepth(x, y);
      }
      this.zoomPending.log += deltaLog;
    }
    if (this.reducedMotion) this.stepZoom(1);
    this.dirty = true;
  }

  /** Depth along the camera forward axis to keep pinned under (x, y) during a zoom gesture. */
  zoomAnchorDepth(x, y) {
    const eye = this.camera.position;
    const target = this.controls.target;
    const forward = this.zoomForward || (this.zoomForward = new THREE.Vector3());
    forward.subVectors(target, eye);
    const dist = forward.length();
    if (!(dist > 0)) return 1;
    forward.divideScalar(dist);
    // In 2D all points lie on z = 0, which is the plane through target perpendicular to forward.
    if (this.dims === 2) return dist;
    // In 3D, pin the picked star or photo so foreground/background clusters stay under the pointer.
    const hit = this.pick(x, y);
    if (hit === null) return dist;
    const p = this.positionOf(hit);
    const d = (p[0] - eye.x) * forward.x + (p[1] - eye.y) * forward.y + (p[2] - eye.z) * forward.z;
    if (!Number.isFinite(d) || d <= 0) return dist;
    return Math.max(dist * 0.05, Math.min(dist * 4, d));
  }

  /** Scale the camera distance by `scale`, keeping the ray through (x, y) at `depth` fixed on screen. */
  applyZoomAt(x, y, scale, depth) {
    if (!Number.isFinite(scale) || scale === 1 || !this.width || !this.height) return 1;
    const cam = this.camera;
    const eye = cam.position;
    const target = this.controls.target;
    const toTarget = this.zoomVecA || (this.zoomVecA = new THREE.Vector3());
    const forward = this.zoomForward || (this.zoomForward = new THREE.Vector3());
    const rayDir = this.zoomVecB || (this.zoomVecB = new THREE.Vector3());
    const anchor = this.zoomVecC || (this.zoomVecC = new THREE.Vector3());

    toTarget.subVectors(target, eye);
    const dist = toTarget.length();
    if (!(dist > 0)) return 1;
    const newDist = Math.max(this.controls.minDistance, Math.min(this.controls.maxDistance, dist * scale));
    const s = newDist / dist;
    if (Math.abs(s - 1) < 1e-9) return 1;

    forward.copy(toTarget).divideScalar(dist);
    cam.updateMatrixWorld();
    const ndcX = (x / this.width) * 2 - 1;
    const ndcY = -(y / this.height) * 2 + 1;
    rayDir.set(ndcX, ndcY, 0.5).unproject(cam).sub(eye).normalize();
    const denom = rayDir.dot(forward);
    if (denom <= 1e-6) {
      eye.copy(target).addScaledVector(toTarget, -s);
      cam.updateMatrixWorld();
      this.updateDepthRange();
      return s;
    }
    const t = depth / denom;
    const prevTargetZ = target.z;
    anchor.copy(eye).addScaledVector(rayDir, t);
    eye.sub(anchor).multiplyScalar(s).add(anchor);
    target.sub(anchor).multiplyScalar(s).add(anchor);
    if (this.dims === 2) target.z = prevTargetZ;
    cam.updateMatrixWorld();
    this.updateDepthRange();
    return s;
  }

  /** Advance the smoothed zoom toward the pointer by one frame. Returns true if the camera moved. */
  stepZoom(dt) {
    const zp = this.zoomPending;
    if (!zp) return false;
    const f = this.reducedMotion ? 1 : 1 - Math.exp(-ZOOM_RATE * dt);
    const stepLog = zp.log * f;
    zp.log -= stepLog;
    let applied = stepLog;
    if (Math.abs(zp.log) < 1e-4) {
      applied += zp.log;
      this.zoomPending = null;
    }
    // On Map the zoom past the camera's floor opens or spreads a crowded spot, and out shrinks it first.
    let spotMoved = false;
    if (this.mapMode) {
      const r = this.mapSpotZoom(zp.x, zp.y, applied);
      applied = r.log;
      spotMoved = r.moved;
    }
    const s = applied === 0 ? 1 : this.applyZoomAt(zp.x, zp.y, Math.exp(applied), zp.depth);
    if (s === 1) {
      if (spotMoved) return true;
      this.zoomPending = null;
      return false;
    }
    if (this.zoomPending) this.zoomPending.depth *= s;
    return true;
  }

  dblClick(e) {
    const at = this.localXY(e);
    for (const cb of this.listeners.dblclick) cb(at);
  }

  pointerUp(e) {
    const d = this.down;
    this.down = null;
    // After a drag the pointer rests on the canvas again: let repick find what is under it.
    const local = this.localXY(e);
    if (local.x >= 0 && local.y >= 0 && local.x <= this.width && local.y <= this.height) {
      this.pointer = local;
      this.lastPick = 0;
      this.dirty = true;
    }
    if (!d || Math.hypot(e.clientX - d.x, e.clientY - d.y) > 5) return; // a drag, not a click
    const { x, y } = this.localXY(e);
    const index = this.pick(x, y);
    for (const cb of this.listeners.click) cb(index);
  }

  // -------------------------------------------------------------------------------------------
  // Teardown
  // -------------------------------------------------------------------------------------------

  markAllDirty() {
    const meshes = ['guideMesh', 'nebulaMesh'].map((name) => this[name]).filter(Boolean);
    for (const g of [this.geometry, this.hiGeometry, ...meshes.map((m) => m.geometry)]) {
      for (const a of Object.values(g.attributes)) a.needsUpdate = true;
    }
    for (const m of [this.material, this.hiMaterial, this.nebulaMaterial, this.guideMaterial]) {
      m.needsUpdate = true;
    }
    this.mapLines.contextRestored();
    this.mapTiles.contextRestored();
    this.dirty = true;
  }

  disposeComposer() {
    if (!this.composer) return;
    for (const pass of this.composer.passes) if (pass.dispose) pass.dispose();
    this.composer.dispose();
    this.composer = null;
    this.bloomPass = null;
  }

  disposeMesh(name) {
    const mesh = this[name];
    if (!mesh) return;
    this.scene.remove(mesh);
    mesh.geometry.dispose();
    this[name] = null;
  }

  /** Stops the loop, removes the canvas and frees every GPU resource. Safe to call twice. */
  dispose() {
    if (this.disposed) return;
    this.disposed = true;
    this.stop();
    const canvas = this.renderer.domElement;
    canvas.removeEventListener('pointermove', this.onPointerMove);
    canvas.removeEventListener('pointerleave', this.onPointerLeave);
    canvas.removeEventListener('pointerdown', this.onPointerDown);
    canvas.removeEventListener('pointerup', this.onPointerUp);
    canvas.removeEventListener('wheel', this.onWheel, { capture: true });
    canvas.removeEventListener('dblclick', this.onDblClick);
    canvas.removeEventListener('webglcontextlost', this.handleContextLost);
    canvas.removeEventListener('webglcontextrestored', this.handleContextRestored);
    document.removeEventListener('visibilitychange', this.onVisibility);
    this.resizeObserver.disconnect();
    this.controls.dispose();
    for (const name of ['guideMesh', 'nebulaMesh', 'markMesh']) this.disposeMesh(name);
    this.geometry.dispose();
    this.hiGeometry.dispose();
    this.markMaterial.dispose();
    this.material.dispose();
    this.hiMaterial.dispose();
    this.nebulaMaterial.dispose();
    this.guideMaterial.dispose();
    this.mapLines.dispose();
    this.mapTiles.dispose();
    this.photos.dispose();
    this.disposeComposer();
    this.renderer.dispose();
    // Give the context back now: StrictMode and route changes would otherwise pile them up
    // until the browser drops the oldest ("Too many active WebGL contexts").
    this.renderer.forceContextLoss();
    if (canvas.parentNode) canvas.parentNode.removeChild(canvas);
    for (const k of Object.keys(this.listeners)) this.listeners[k] = [];
    this.diagListener = null;
    this.points = null;
  }
}
