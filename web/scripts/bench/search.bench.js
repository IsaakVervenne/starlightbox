// Caption search at library size (the aim is ≤ 30 ms for 50k captions). The fixture's 2,000 synthetic captions
// are repeated to 50,000 (each copy gets its own number, so the index is not one caption 25 times over), the index is
// built once, and a few queries run many rounds. Prints aggregate timings only, never a caption.
//
//   node scripts/bench/search.bench.js [rounds]        # from web/
//   npm run bench search                               # through scripts/bench.js (its default export, 50 rounds)
//
// STARLIGHTBOX_FIXTURE_DIR picks another fixture, as for the dev server (web/README.md).
import { readFileSync, readlinkSync } from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';
import process from 'node:process';
import { pathToFileURL } from 'node:url';
import { gunzipSync } from 'node:zlib';
import { fixtureDir } from '../../dev/fixtureApi.js';
import { buildCaptionIndex, searchCaptions } from '../../src/worker/captionSearch.js';

const TARGET = 50000;
// Short and long, common and rare, with and without accents, and one that matches nothing (a full scan).
const QUERIES = ['a ', 'dusk', 'cafe', 'Café', 'quiet lake', 'xyzzy'];

export default async function run({ rounds = 50 } = {}) {
  const dir = fixtureDir();
  const version = readlinkSync(path.join(dir, 'current'));
  const base = JSON.parse(gunzipSync(readFileSync(path.join(dir, version, 'captions.json.gz'))).toString('utf8'));
  const captions = Array.from({ length: TARGET }, (_, i) => {
    const c = base[i % base.length];
    return c === null ? null : `${c} ${Math.floor(i / base.length)}`;
  });

  let t = performance.now();
  const index = buildCaptionIndex(captions);
  const buildMs = performance.now() - t;
  console.log(`node ${process.version}, ${captions.length} captions (${index.points.length} with text), ${rounds} rounds`);
  console.log(`build index        ${buildMs.toFixed(1)} ms (once per snapshot)`);

  for (const q of QUERIES) {
    searchCaptions(index, q); // warm-up
    const times = [];
    let hits = 0;
    for (let r = 0; r < rounds; r++) {
      t = performance.now();
      hits = searchCaptions(index, q).length;
      times.push(performance.now() - t);
    }
    times.sort((a, b) => a - b);
    const at = (p) => times[Math.min(times.length - 1, Math.floor(p * times.length))];
    const ms = (x) => `${x.toFixed(2)} ms`;
    console.log(
      `${JSON.stringify(q).padEnd(14)} hits ${String(hits).padStart(6)}  median ${ms(at(0.5))}  p95 ${ms(at(0.95))}  ` +
        `max ${ms(times[times.length - 1])}`,
    );
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) await run({ rounds: Number(process.argv[2] ?? 50) });
