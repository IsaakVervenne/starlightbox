// Time to decode one thumbhash (the aim is < 2 ms: a hover has 16 ms). Decodes every thumbhash
// of a fixture snapshot several rounds over and prints aggregate timings only, never a hash or an id.
//
//   node scripts/bench/thumbhash.bench.js [rounds]        # from web/
//   npm run bench thumbhash                               # through scripts/bench.js (its default export, 20 rounds)
//
// STARLIGHTBOX_FIXTURE_DIR picks another fixture, as for the dev server (web/README.md).
import { readFileSync, readlinkSync } from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';
import process from 'node:process';
import { pathToFileURL } from 'node:url';
import { fixtureDir } from '../../dev/fixtureApi.js';
import { readSections } from '../../src/lib/snapshot.js';
import { thumbHashAt, thumbHashToDataURL, thumbHashToRGBA } from '../../src/lib/thumbhash.js';

// scripts/bench.js runs every bench file's default export; the bench's argv there are its own filters, so the
// rounds come from the caller and only a direct run reads them from the command line.
export default async function run({ rounds = 20 } = {}) {
  const dir = fixtureDir();
  const version = readlinkSync(path.join(dir, 'current'));
  const manifest = JSON.parse(readFileSync(path.join(dir, version, 'manifest.json'), 'utf8'));
  const file = readFileSync(path.join(dir, version, 'thumbhash.bin'));
  const sections = readSections(
    file.buffer.slice(file.byteOffset, file.byteOffset + file.byteLength),
    manifest.files['thumbhash.bin'],
  );
  const hashes = [];
  for (let i = 0; i < manifest.counts.points; i++) {
    const hash = thumbHashAt(sections, i);
    if (hash) hashes.push(hash);
  }

  function measure(name, decode) {
    for (const hash of hashes) decode(hash); // warm-up: let the JIT settle before timing
    const times = [];
    for (let r = 0; r < rounds; r++) {
      for (const hash of hashes) {
        const t = performance.now();
        decode(hash);
        times.push(performance.now() - t);
      }
    }
    times.sort((a, b) => a - b);
    const at = (q) => times[Math.min(times.length - 1, Math.floor(q * times.length))];
    const mean = times.reduce((s, t) => s + t, 0) / times.length;
    const ms = (t) => `${t.toFixed(3)} ms`;
    console.log(
      `${name.padEnd(20)} n=${times.length}  mean ${ms(mean)}  median ${ms(at(0.5))}  p95 ${ms(at(0.95))}  ` +
        `p99 ${ms(at(0.99))}  max ${ms(times[times.length - 1])}`,
    );
  }

  console.log(`node ${process.version}, ${hashes.length} thumbhashes × ${rounds} rounds`);
  measure('thumbHashToRGBA', thumbHashToRGBA);
  measure('thumbHashToDataURL', thumbHashToDataURL);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) await run({ rounds: Number(process.argv[2] ?? 20) });
