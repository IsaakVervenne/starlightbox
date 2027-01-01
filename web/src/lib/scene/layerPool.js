// Which photo lies in which layer of the texture array: `capacity` layers, the least recently used one given away
// first. Pure bookkeeping; photoQuads.js owns the texture.

export class LayerPool {
  constructor(capacity) {
    this.capacity = capacity;
    this.layers = new Map(); // point index → layer, least recently used first
  }

  get size() {
    return this.layers.size;
  }

  has(index) {
    return this.layers.has(index);
  }

  /** The layer of a point, or undefined. */
  get(index) {
    return this.layers.get(index);
  }

  /** Marks a point as used now. */
  touch(index) {
    const layer = this.layers.get(index);
    if (layer === undefined) return;
    this.layers.delete(index);
    this.layers.set(index, layer);
  }

  /**
   * A layer for a point that has none: a free one, else the one of the least recently used point that `keep` lets go.
   * @param {number} index
   * @param {(index: number) => boolean} keep
   * @returns {{ layer: number, evicted: number | null } | null}  null: every layer holds a point to keep
   */
  take(index, keep) {
    if (this.size < this.capacity) {
      // Layers are only ever handed on, never given back one by one, so the first free one is the next number.
      const layer = this.size;
      this.layers.set(index, layer);
      return { layer, evicted: null };
    }
    for (const [old, layer] of this.layers) {
      if (keep(old)) continue;
      this.layers.delete(old);
      this.layers.set(index, layer);
      return { layer, evicted: old };
    }
    return null;
  }

  clear() {
    this.layers.clear();
  }
}
