// npm run bench [name …] — runs every web/scripts/bench/*.bench.js, or only those whose file name contains one of
// the arguments, one after the other in this process. Each file's default export is an async function that prints
// its own table. A slice adds a measurement by adding a file there, without touching package.json.
// Prints the machine and its load before and after, so every number says what else was running.
import { readdirSync, readFileSync } from 'node:fs';
import os from 'node:os';
import { dirname, join } from 'node:path';
import process from 'node:process';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { APP_NAME } from './links.mjs';

const dir = join(dirname(fileURLToPath(import.meta.url)), 'bench');
const filters = process.argv.slice(2);
const files = readdirSync(dir)
  .filter((f) => f.endsWith('.bench.js'))
  .filter((f) => !filters.length || filters.some((x) => f.includes(x)))
  .sort();

function memAvailableGiB() {
  try {
    const m = /MemAvailable:\s+(\d+) kB/.exec(readFileSync('/proc/meminfo', 'utf8'));
    return m ? (Number(m[1]) / 1048576).toFixed(1) : '?';
  } catch {
    return '?';
  }
}

const load = () =>
  os
    .loadavg()
    .map((x) => x.toFixed(2))
    .join(' ');

if (!files.length) {
  console.error(`bench: no *.bench.js in ${dir}${filters.length ? ` matching ${filters.join(', ')}` : ''}`);
  process.exit(1);
}
const cpus = os.cpus();
console.log(`${APP_NAME} front-end bench`);
console.log(`date: ${new Date().toISOString()}`);
console.log(`node ${process.version} on ${os.platform()} ${os.arch()}; ${cpus.length} × ${cpus[0] ? cpus[0].model : '?'}`);
console.log(`before: load average ${load()}; MemAvailable ${memAvailableGiB()} GiB`);
console.log(`files: ${files.join(', ')}`);
const t0 = performance.now();
for (const f of files) {
  console.log('');
  console.log(`== ${f}`);
  const mod = await import(pathToFileURL(join(dir, f)).href);
  if (typeof mod.default !== 'function') {
    console.error(`bench: ${f} has no default export to run`);
    process.exitCode = 1;
    continue;
  }
  await mod.default();
}
console.log('');
console.log(`after:  load average ${load()}; MemAvailable ${memAvailableGiB()} GiB; took ${((performance.now() - t0) / 1000).toFixed(1)} s`);
