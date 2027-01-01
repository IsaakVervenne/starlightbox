// The cloud Worker's work for one snapshot and one layout, in Node through the pure handler (the same code
// the Worker runs): read the files and build the points (`init`), then Meaning + crowd + fold (`layout`), in 3D and
// in 2D. The budget of a form switch is 400 ms for the Worker and the start of the animation together, so the
// Worker's share (points + layout + crowd + fold) must stay under that at 50k points.
//
// Data: a synthetic snapshot of format 1 with the shape of a large library: 50,000 points, 100
// constellations as blobs in the UMAP space plus 10 % noise, about 1,200 people, two decades of dates. Made up by a
// seeded generator; no real data.
import { mulberry32 } from '../../src/lib/random.js';
import { WORKER_FILES, createHandler } from '../../src/worker/handler.js';

const N = 50_000;
const CONSTELLATIONS = 100;
const PEOPLE = 1_200;
const CITIES = 900;
const COUNTRIES = 40;
const CAMERAS = 60;
const RUNS = 7;

const SIZE = { float32: 4, int32: 4, uint32: 4, uint16: 2, uint8: 1 };
const TYPED = { float32: Float32Array, int32: Int32Array, uint32: Uint32Array, uint16: Uint16Array, uint8: Uint8Array };

/** Lays sections out by snapshot.md §4.2 (8-byte aligned, in order) and returns the manifest entry and the views. */
function file(sections) {
  let end = 0;
  const table = sections.map(([name, dtype, components, count]) => {
    const offset = (end + 7) & ~7;
    end = offset + count * components * SIZE[dtype];
    return { name, dtype, components, count, offset };
  });
  const buf = new ArrayBuffer(end);
  const views = Object.fromEntries(table.map((s) => [s.name, new TYPED[s.dtype](buf, s.offset, s.count * s.components)]));
  return { entry: { bytes: end, sections: table }, buf, views };
}

function synthetic() {
  const rnd = mulberry32(61);
  const gauss = () => Math.sqrt(-2 * Math.log(rnd() || 1e-12)) * Math.cos(2 * Math.PI * rnd());
  const peopleCount = new Uint8Array(N);
  let m = 0;
  for (let i = 0; i < N; i += 1) {
    const r = rnd();
    peopleCount[i] = r < 0.55 ? 0 : r < 0.85 ? 1 : r < 0.95 ? 2 : 3;
    m += peopleCount[i];
  }
  const points = file([
    ['umap2', 'float32', 2, N],
    ['umap3', 'float32', 3, N],
    ['lat', 'float32', 1, N],
    ['lon', 'float32', 1, N],
    ['aspect', 'float32', 1, N],
    ['date', 'int32', 1, N],
    ['thumbVersion', 'uint32', 1, N],
    ['primaryPerson', 'uint16', 1, N],
    ['city', 'uint16', 1, N],
    ['country', 'uint16', 1, N],
    ['camera', 'uint16', 1, N],
    ['constellation', 'uint16', 1, N],
    ['strength', 'uint8', 1, N],
    ['copies', 'uint8', 1, N],
    ['flags', 'uint8', 1, N],
  ]);
  const people = file([
    ['offsets', 'uint32', 1, N + 1],
    ['indices', 'uint16', 1, m],
  ]);
  const ids = file([['ids', 'uint8', 16, N]]);

  const centres = Array.from({ length: CONSTELLATIONS }, () => [gauss() * 6, gauss() * 6, gauss() * 6]);
  const p = points.views;
  const firstDay = 11_000; // 2000-02
  let at = 0;
  for (let i = 0; i < N; i += 1) {
    const noise = rnd() < 0.1;
    const c = noise ? 0xffff : Math.floor(rnd() ** 1.6 * CONSTELLATIONS);
    const ctr = noise ? [gauss() * 8, gauss() * 8, gauss() * 8] : centres[c];
    const spread = noise ? 0.3 : 0.6;
    p.umap2[i * 2] = ctr[0] + gauss() * spread;
    p.umap2[i * 2 + 1] = ctr[1] + gauss() * spread;
    for (let a = 0; a < 3; a += 1) p.umap3[i * 3 + a] = ctr[a] + gauss() * spread;
    const gps = rnd() < 0.6;
    p.lat[i] = gps ? gauss() * 20 + 45 : NaN;
    p.lon[i] = gps ? gauss() * 30 : NaN;
    p.aspect[i] = 0.75;
    p.date[i] = firstDay + Math.floor((i / N) * 9_000); // sorted, as snapshot.md §1 requires
    p.thumbVersion[i] = 1;
    p.constellation[i] = c;
    p.strength[i] = Math.floor(rnd() * 256);
    p.copies[i] = rnd() < 0.01 ? 2 : 1;
    p.flags[i] = (gps ? 0x04 : 0) | (rnd() < 0.05 ? 0x01 : 0) | (rnd() < 0.03 ? 0x02 : 0) | (rnd() < 0.08 ? 0x08 : 0);
    p.city[i] = gps ? Math.floor(rnd() * CITIES) : 0xffff;
    p.country[i] = gps ? Math.floor(rnd() * COUNTRIES) : 0xffff;
    p.camera[i] = rnd() < 0.05 ? 0xffff : Math.floor(rnd() * CAMERAS);
    people.views.offsets[i] = at;
    for (let k = 0; k < peopleCount[i]; k += 1) people.views.indices[at + k] = Math.floor(rnd() * PEOPLE);
    p.primaryPerson[i] = peopleCount[i] ? people.views.indices[at] : 0xffff;
    at += peopleCount[i];
    for (let b = 0; b < 16; b += 1) ids.views.ids[i * 16 + b] = Math.floor(rnd() * 256);
  }
  people.views.offsets[N] = at;

  const dict = (prefix, count) => Array.from({ length: count }, (_, k) => ({ key: `${prefix}${String(k).padStart(16, '0')}`, name: `Synthetic ${k}` }));
  const manifest = {
    format: 1,
    counts: { points: N, folded: 0 },
    files: { 'points.bin': points.entry, 'people.bin': people.entry, 'ids.bin': ids.entry },
    dictionaries: {
      constellations: Array.from({ length: CONSTELLATIONS }, (_, k) => ({
        key: `k:${k + 1}`,
        name: `synthetic theme ${k + 1}`,
        muted: k === CONSTELLATIONS - 1,
      })),
      people: dict('p:', PEOPLE),
      cities: dict('ci:', CITIES),
      countries: dict('co:', COUNTRIES),
      cameras: dict('ca:', CAMERAS),
    },
  };
  return { manifest, buffers: { points: points.buf, people: people.buf, ids: ids.buf } };
}

const median = (xs) => {
  const s = [...xs].sort((a, b) => a - b);
  return s[s.length >> 1];
};
const f1 = (x) => x.toFixed(1);

export default async function run() {
  const { manifest, buffers } = synthetic();
  const rows = [];
  const totals = { 3: [], 2: [] };
  for (let r = 0; r < RUNS; r += 1) {
    const handle = createHandler();
    // init gets its own copies each run, as the page posts (handler.js keeps views on them).
    const copies = Object.fromEntries(Object.keys(WORKER_FILES).map((k) => [k, buffers[k].slice(0)]));
    const t0 = performance.now();
    const ready = handle({ type: 'init', id: 1, manifest, buffers: copies }).message;
    const init = performance.now() - t0;
    if (ready.type !== 'ready') throw new Error(`init failed: ${ready.message}`);
    for (const dims of [3, 2]) {
      const t1 = performance.now();
      const out = handle({ type: 'layout', id: 2, form: 'meaning', dims, color: 'constellation' }).message;
      const message = performance.now() - t1;
      if (out.type !== 'positions') throw new Error(`layout failed: ${out.message}`);
      rows.push({ dims, init, message, ...out.timings, anchors: out.anchors.length });
      totals[dims].push(init + message);
    }
  }
  // The first run pays for JIT warm-up; it is in the table but the medians are what the budget is about.
  console.log(`Worker work at n=${N} (${CONSTELLATIONS} constellations, synthetic), ms, ${RUNS} runs, median [min–max]`);
  for (const dims of [3, 2]) {
    const mine = rows.filter((r) => r.dims === dims);
    const col = (k) => {
      const v = mine.map((r) => r[k]);
      return `${f1(median(v))} [${f1(Math.min(...v))}–${f1(Math.max(...v))}]`;
    };
    console.log(`  ${dims}D: ${mine[0].anchors} anchors`);
    console.log(`    init (read files + build points)  ${col('init')}`);
    console.log(`    layout message, whole             ${col('message')}`);
    console.log(`      of which Meaning layout         ${col('layout')}`);
    console.log(`      of which crowd                  ${col('crowd')}`);
    console.log(`      of which fold                   ${col('fold')}`);
    const t = totals[dims];
    const verdict = median(t) <= 400 ? 'within' : 'OVER';
    console.log(`    points + layout + crowd + fold    ${f1(median(t))} [${f1(Math.min(...t))}–${f1(Math.max(...t))}]  (${verdict} the 400 ms budget)`);
  }
}
