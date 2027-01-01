// The detail panel's pure logic. Synthetic UUIDs only (made-up, no real assets).
import { describe, expect, it } from 'vitest';
import { SIMILAR_K, immichLink, similarIndices } from './similar.js';

const uuid = (k) => `00000000-0000-4000-8000-${k.toString(16).padStart(12, '0')}`;

/** A snapshot of `n` points whose point i has uuid(i), like the slot snapshot's indexOfId. */
const indexOfIn = (n) => (id) => {
  for (let i = 0; i < n; i++) if (uuid(i) === id) return i;
  return -1;
};
const answer = (...ks) => ks.map((k, rank) => ({ id: uuid(k), score: 0.9 - rank / 100 }));

describe('similarIndices', () => {
  it('maps known ids to their indices in answer order', () => {
    const { indices, unknown } = similarIndices(answer(7, 2, 9, 0), indexOfIn(10));
    expect(indices).toEqual([7, 2, 9, 0]);
    expect(unknown).toBe(0);
  });

  it('counts ids the snapshot does not have and leaves them out', () => {
    const { indices, unknown } = similarIndices(answer(3, 500, 4, 501, 502), indexOfIn(10));
    expect(indices).toEqual([3, 4]);
    expect(unknown).toBe(3);
  });

  it("counts a folded copy's id that the API already mapped to its winner once, as the winner", () => {
    // The API answers the winner's id for the copy (api.md §10.1); should it still send it twice, it is one star.
    const { indices, unknown } = similarIndices(answer(5, 6, 5), indexOfIn(10));
    expect(indices).toEqual([5, 6]);
    expect(unknown).toBe(0);
  });

  it('counts a new id once, however often it comes back', () => {
    expect(similarIndices(answer(800, 800, 1), indexOfIn(10))).toEqual({ indices: [1], unknown: 1 });
  });

  it('reads upper-case ids as the canonical lower-case ones', () => {
    const results = [{ id: uuid(0xab).toUpperCase(), score: 0.5 }];
    expect(results[0].id).not.toBe(uuid(0xab));
    expect(similarIndices(results, indexOfIn(0x100)).indices).toEqual([0xab]);
  });

  it('leaves the photo itself out', () => {
    expect(similarIndices(answer(1, 2, 3), indexOfIn(10), { self: 2 })).toEqual({ indices: [1, 3], unknown: 0 });
  });

  it('gives nothing for an empty answer', () => {
    expect(similarIndices([], indexOfIn(10))).toEqual({ indices: [], unknown: 0 });
  });

  it('asks for the 50 nearest', () => {
    expect(SIMILAR_K).toBe(50);
  });
});

describe('immichLink', () => {
  const id = uuid(42);

  it('is exactly <immich>/photos/<uuid>, in a new tab, without referrer or opener', () => {
    expect(immichLink('http://192.0.2.10:2283', id)).toEqual({
      href: `http://192.0.2.10:2283/photos/${id}`,
      target: '_blank',
      rel: 'noreferrer noopener',
    });
    expect(immichLink('https://immich.example.invalid', id).href).toBe(`https://immich.example.invalid/photos/${id}`);
  });

  it('drops a trailing slash instead of writing //photos', () => {
    expect(immichLink('http://192.0.2.10:2283/', id).href).toBe(`http://192.0.2.10:2283/photos/${id}`);
  });

  it('makes no link from a value that is not an http(s) URL', () => {
    for (const bad of ['javascript:alert(1)', 'data:text/html,x', 'immich', '', null, undefined, 42]) {
      expect(immichLink(bad, id), String(bad)).toBeNull();
    }
  });

  it('makes no link for an id that is not a canonical UUID', () => {
    for (const bad of ['', 'abc', id.toUpperCase(), `${id}/../x`, null]) {
      expect(immichLink('http://192.0.2.10:2283', bad), String(bad)).toBeNull();
    }
  });
});
