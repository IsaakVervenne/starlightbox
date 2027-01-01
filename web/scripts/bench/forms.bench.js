// A form switch in the cloud Worker at 50k points, in Node through the pure handler (the same code the
// Worker runs): after one `init`, a `layout` message per form in its default dims and axes, with archived photos
// hidden (the default). That message is the Worker's whole share of a form switch: the layout over the kept points,
// the spread to every point, the sizes, the crowd values and the fold. The budget for the Worker and the start of the
// animation together is 400 ms; the Worker's share must stay under that for each form.
//
// Data: a synthetic snapshot of format 1 with the shape of a large library: 50,000 points, 100
// constellations as blobs in the UMAP space plus 10 % noise, about 1,200 people (45 % of the photos without one),
// 60 % with GPS, two decades of dates, 5 % archived. Made up by a seeded generator; no real data.
import { FORMS } from '../../src/lib/contracts.js';
import { mulberry32 } from '../../src/lib/random.js';
import { WORKER_FILES, createHandler } from '../../src/worker/handler.js';

const N = 50_000;
const CONSTELLATIONS = 100;
const PEOPLE = 1_200;
const CITIES = 900;
const COUNTRIES = 40;
const CAMERAS = 60;
const RUNS = 7;
const BUDGET_MS = 400;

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
  const rnd = mulberry32(64);
  const gauss = () => Math.sqrt(-2 * Math.log(rnd() || 1e-12)) * Math.cos(2 * Math.PI * rnd());
  const peopleCount = new Uint8Array(N);
  let m = 0;
  for (let i = 0; i < N; i += 1) {
    const r = rnd();
    peopleCount[i] = r < 0.45 ? 0 : r < 0.8 ? 1 : r < 0.93 ? 2 : 3;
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
  // A few places where most photos are taken, so Map has its crowded spots.
  const spots = Array.from({ length: 30 }, () => [gauss() * 15 + 48, gauss() * 25 + 5]);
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
    const spot = spots[Math.floor(rnd() ** 2 * spots.length)];
    p.lat[i] = gps ? spot[0] + gauss() * 0.02 : NaN;
    p.lon[i] = gps ? spot[1] + gauss() * 0.02 : NaN;
    p.aspect[i] = 0.75;
    p.date[i] = firstDay + Math.floor((i / N) * 9_000); // sorted, as snapshot.md §1 requires
    p.thumbVersion[i] = 1;
    p.constellation[i] = c;
    p.strength[i] = Math.floor(rnd() * 256);
    p.copies[i] = rnd() < 0.01 ? 2 : 1;
    const archived = rnd() < 0.05 ? 0x10 : 0;
    p.flags[i] = (gps ? 0x04 : 0) | (rnd() < 0.05 ? 0x01 : 0) | (rnd() < 0.03 ? 0x02 : 0) | (rnd() < 0.08 ? 0x08 : 0) | archived;
    p.city[i] = gps ? Math.floor(rnd() * CITIES) : 0xffff;
    p.country[i] = gps ? Math.floor(rnd() * COUNTRIES) : 0xffff;
    p.camera[i] = rnd() < 0.05 ? 0xffff : Math.floor(rnd() * CAMERAS);
    people.views.offsets[i] = at;
    for (let k = 0; k < peopleCount[i]; k += 1) people.views.indices[at + k] = Math.floor(rnd() ** 2 * PEOPLE);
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
  const handle = createHandler();
  const copies = Object.fromEntries(Object.keys(WORKER_FILES).map((k) => [k, buffers[k].slice(0)]));
  const ready = handle({ type: 'init', id: 1, manifest, buffers: copies }).message;
  if (ready.type !== 'ready') throw new Error(`init failed: ${ready.message}`);
  // The switches the keys 1–4 make, in a round, RUNS times: each form follows another one, as on the page.
  const rows = Object.fromEntries(FORMS.map((f) => [f.id, []]));
  let id = 2;
  for (let r = 0; r < RUNS; r += 1) {
    for (const f of FORMS) {
      const t0 = performance.now();
      const out = handle({ type: 'layout', id, form: f.id, primary: f.defaultPrimary, showArchived: false }).message;
      const ms = performance.now() - t0;
      id += 1;
      if (out.type !== 'positions') throw new Error(`layout ${f.id} failed: ${out.message}`);
      rows[f.id].push({ ms, ...out.timings, dims: out.dims, anchors: out.anchors.length });
    }
  }
  // The first round pays for JIT warm-up; it is in the table but the medians are what the budget is about.
  console.log(`Form switch in the Worker at n=${N} (${CONSTELLATIONS} constellations, 5 % archived hidden, synthetic), ms, ${RUNS} runs, median [min–max]`);
  let over = 0;
  for (const f of FORMS) {
    const mine = rows[f.id];
    const col = (k) => {
      const v = mine.map((x) => x[k]);
      return `${f1(median(v))} [${f1(Math.min(...v))}–${f1(Math.max(...v))}]`;
    };
    const m = median(mine.map((x) => x.ms));
    const verdict = m <= BUDGET_MS ? 'within' : 'OVER';
    if (m > BUDGET_MS) over += 1;
    console.log(`  ${f.label} (${f.id}, ${mine[0].dims}D, ${mine[0].anchors} anchors)`);
    console.log(`    layout message, whole             ${col('ms')}  (${verdict} the ${BUDGET_MS} ms budget)`);
    console.log(`      of which layout + spread        ${col('layout')}`);
    console.log(`      of which sizes + crowd          ${col('crowd')}`);
    console.log(`      of which fold                   ${col('fold')}`);
  }
  console.log(`  ${FORMS.length - over} of ${FORMS.length} forms within ${BUDGET_MS} ms`);
}
