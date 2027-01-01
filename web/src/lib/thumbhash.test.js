import { createHash } from 'node:crypto';
import { readFileSync, readlinkSync } from 'node:fs';
import { inflateSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { readSections } from './snapshot.js';
import {
  thumbHashAt,
  thumbHashToApproximateAspectRatio,
  thumbHashToAverageRGBA,
  thumbHashToDataURL,
  thumbHashToRGBA,
} from './thumbhash.js';

const FIXTURE = new URL('../../../fixtures/snapshot-2000/', import.meta.url);
const VERSION = readlinkSync(new URL('current', FIXTURE));
const MANIFEST = JSON.parse(readFileSync(new URL(`${VERSION}/manifest.json`, FIXTURE), 'utf8'));

function sections(name) {
  const b = readFileSync(new URL(`${VERSION}/${name}`, FIXTURE));
  return readSections(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength), MANIFEST.files[name]);
}

const thumbhash = sections('thumbhash.bin');
const { aspect } = sections('points.bin');
const n = MANIFEST.counts.points;

/**
 * The decoded size the fixture's encoder implies for a point of this aspect, worked out from the encoder's rules and
 * not from the hash: the drawing is 16 px on the long side (`_thumb_size` in core's fixture.py), the encoder keeps
 * round(7 × side / long side) luminance factors per axis (`rgbaToThumbHash`), and the decoder draws 32 px on the long
 * side of that ratio.
 */
function expectedSize(a) {
  const [w, h] = a >= 1 ? [16, Math.max(1, Math.round(16 / a))] : [Math.max(1, Math.round(16 * a)), 16];
  const lx = Math.max(1, Math.round((7 * w) / Math.max(w, h)));
  const ly = Math.max(1, Math.round((7 * h) / Math.max(w, h)));
  const ratio = lx / ly;
  return ratio > 1 ? [32, Math.round(32 / ratio)] : [Math.round(32 * ratio), 32];
}

describe('thumbHashToRGBA on the fixture', () => {
  it('decodes every thumbhash to the size its point implies, opaque', () => {
    let decoded = 0;
    const sizes = new Set();
    for (let i = 0; i < n; i++) {
      const hash = thumbHashAt(thumbhash, i);
      if (!hash) continue;
      const { w, h, rgba } = thumbHashToRGBA(hash);
      expect([w, h], `point ${i}`).toEqual(expectedSize(aspect[i]));
      expect(rgba).toHaveLength(w * h * 4);
      for (let k = 3; k < rgba.length; k += 4) if (rgba[k] !== 255) throw new Error(`point ${i}: not opaque`);
      sizes.add(`${w}x${h}`);
      decoded += 1;
    }
    expect(decoded).toBeGreaterThan(1900);
    // The fixture's 7 aspects give 5 sizes: 1.5 and 4/3 both keep 7 × 5 factors (and 2/3 and 3/4 5 × 7).
    expect([...sizes].sort()).toEqual(['18x32', '23x32', '32x18', '32x23', '32x32']);
  });

  it('returns null for a point without a thumbhash (an empty range)', () => {
    let none = 0;
    for (let i = 0; i < n; i++) {
      if (thumbhash.offsets[i + 1] === thumbhash.offsets[i]) {
        expect(thumbHashAt(thumbhash, i)).toBeNull();
        none += 1;
      }
    }
    expect(none).toBeGreaterThan(0);
  });

  it('gives a view into thumbhash.bin, not a copy', () => {
    const i = [...Array(n).keys()].find((k) => thumbhash.offsets[k + 1] > thumbhash.offsets[k]);
    const hash = thumbHashAt(thumbhash, i);
    expect(hash.buffer).toBe(thumbhash.bytes.buffer);
    expect(hash.byteLength).toBe(thumbhash.offsets[i + 1] - thumbhash.offsets[i]);
  });

  it('agrees with the average colour and aspect ratio helpers', () => {
    const i = [...Array(n).keys()].find((k) => thumbhash.offsets[k + 1] > thumbhash.offsets[k]);
    const hash = thumbHashAt(thumbhash, i);
    const { w, h } = thumbHashToRGBA(hash);
    const ratio = thumbHashToApproximateAspectRatio(hash);
    expect(Math.round(ratio > 1 ? 32 / ratio : 32 * ratio)).toBe(ratio > 1 ? h : w);
    const avg = thumbHashToAverageRGBA(hash);
    for (const c of [avg.r, avg.g, avg.b]) expect(c).toBeGreaterThanOrEqual(0);
    expect(avg.a).toBe(1);
  });
});

/** CRC-32 of PNG chunks (ISO 3309), written out here so the check does not reuse the decoder's own table. */
function crc32(bytes) {
  let c = ~0;
  for (const b of bytes) {
    c ^= b;
    for (let k = 0; k < 8; k++) c = c & 1 ? (c >>> 1) ^ 0xedb88320 : c >>> 1;
  }
  return ~c >>> 0;
}

describe('thumbHashToDataURL', () => {
  it('makes a valid PNG of the decoded pixels', () => {
    let checked = 0;
    for (let i = 0; i < n && checked < 50; i += 37) {
      const hash = thumbHashAt(thumbhash, i);
      if (!hash) continue;
      const url = thumbHashToDataURL(hash);
      expect(url.startsWith('data:image/png;base64,')).toBe(true);
      const png = Buffer.from(url.slice('data:image/png;base64,'.length), 'base64');
      expect([...png.subarray(0, 8)]).toEqual([137, 80, 78, 71, 13, 10, 26, 10]);

      const chunks = {};
      for (let p = 8; p < png.length; ) {
        const length = png.readUInt32BE(p);
        const type = png.toString('latin1', p + 4, p + 8);
        const data = png.subarray(p + 8, p + 8 + length);
        expect(png.readUInt32BE(p + 8 + length), `${type} CRC`).toBe(crc32(png.subarray(p + 4, p + 8 + length)));
        chunks[type] = data;
        p += 12 + length;
      }
      expect(Object.keys(chunks)).toEqual(['IHDR', 'IDAT', 'IEND']);
      const { w, h, rgba } = thumbHashToRGBA(hash);
      expect(chunks.IHDR.readUInt32BE(0)).toBe(w);
      expect(chunks.IHDR.readUInt32BE(4)).toBe(h);
      expect([...chunks.IHDR.subarray(8)]).toEqual([8, 6, 0, 0, 0]); // 8-bit RGBA, no interlace

      // Each scanline is filter byte 0 followed by the row's RGBA bytes; inflateSync also checks the Adler-32.
      const raw = inflateSync(chunks.IDAT);
      expect(raw).toHaveLength(h * (1 + 4 * w));
      for (let y = 0; y < h; y++) {
        expect(raw[y * (1 + 4 * w)]).toBe(0);
        const row = raw.subarray(y * (1 + 4 * w) + 1, (y + 1) * (1 + 4 * w));
        expect(Buffer.compare(row, Buffer.from(rgba.subarray(y * 4 * w, (y + 1) * 4 * w)))).toBe(0);
      }
      checked += 1;
    }
    expect(checked).toBeGreaterThan(40);
  });
});

describe('the vendored block', () => {
  it('is thumbhash 0.1.1 from thumbHashToRGBA to the end, unchanged', () => {
    // sha256 of lines 95 to the end of thumbhash.js in the npm tarball thumbhash@0.1.1 (taken when it was vendored).
    // A deliberate upgrade changes this hash and the version in the header together.
    const src = readFileSync(new URL('./thumbhash.js', import.meta.url), 'utf8');
    const start = '// ---- vendored: thumbhash 0.1.1 (MIT, Evan Wallace) ----\n\n';
    const block = `${src.split(start)[1].split('\n\n// ---- end vendored ----')[0]}\n`;
    expect(createHash('sha256').update(block).digest('hex')).toBe(
      'c5687e7119671864a070c79b4707a5fed945e86850411331e00195b6a813f664',
    );
    expect(src).toContain('Copyright (c) 2023 Evan Wallace');
  });
});
