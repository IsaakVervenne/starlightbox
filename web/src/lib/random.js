// Seeded randomness for the cloud. Layouts and the sample data must give the same
// picture for the same input on every load and every machine, so nothing here touches
// Math.random(). mulberry32 is a small, fast 32-bit generator; good enough for jitter and fake
// data, not for anything secret.

/** A 32-bit hash of a string (FNV-1a), for seeding by a key such as a cluster name. */
export function hashString(str) {
  let h = 0x811c9dc5;
  const s = String(str ?? '');
  for (let i = 0; i < s.length; i += 1) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

/** mulberry32: a function returning floats in [0, 1), the same sequence for the same seed. */
export function mulberry32(seed) {
  let a = seed >>> 0;
  return function next() {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/**
 * A generator with helpers. `seed` is a number or a string (hashed).
 * @returns {{ next: () => number, range: (lo: number, hi: number) => number, int: (n: number) => number,
 *   pick: <T>(list: T[]) => T, chance: (p: number) => boolean, normal: () => number }}
 */
export function seeded(seed = 1) {
  const next = mulberry32(typeof seed === 'number' ? seed : hashString(seed));
  let spare = null;
  return {
    next,
    range: (lo, hi) => lo + (hi - lo) * next(),
    int: (n) => Math.floor(next() * n),
    pick: (list) => list[Math.floor(next() * list.length)],
    chance: (p) => next() < p,
    // Standard normal (Box-Muller), one value cached for the next call.
    normal() {
      if (spare !== null) {
        const v = spare;
        spare = null;
        return v;
      }
      let u = 0;
      while (u === 0) u = next();
      const v = next();
      const r = Math.sqrt(-2 * Math.log(u));
      spare = r * Math.sin(2 * Math.PI * v);
      return r * Math.cos(2 * Math.PI * v);
    },
  };
}

/** A stable value in [0, 1) for (key, i): jitter that does not depend on the order of calls. */
export function unit(key, i = 0) {
  return mulberry32(hashString(key) ^ Math.imul(i + 1, 0x9e3779b1))();
}
