// Imperative count-badge layer for *Map* plus the opened-place bar when a single spot is spread out.
// Like labelLayer.js, badge positions are updated directly on DOM elements from scene.onFrame() so panning and
// zooming trigger zero React re-renders.
import { number, t } from '../lib/i18n.js';
import { MAP_CLUSTER_PHOTO_PX } from '../lib/scene/mapClusters.js';
import './MapClusterOverlay.css';

/** Imperative manager for `.map-badge` elements positioned on top of clustered photo thumbnails. */
export class MapBadgeLayer {
  /** @param {HTMLElement|null} root */
  constructor(root) {
    this.root = root;
    /** @type {Map<string, HTMLDivElement>} */
    this.els = new Map();
    this.blocked = [];
  }

  /** Boxes covered by panels (in container CSS px) so badges never float over the UI chrome. */
  setBlocked(rects) {
    this.blocked = Array.isArray(rects) ? rects : [];
  }

  isBlocked(x, y) {
    for (const r of this.blocked) {
      if (x >= r.x - 16 && x <= r.x + r.w + 16 && y >= r.y - 12 && y <= r.y + r.h + 12) return true;
    }
    return false;
  }

  /** Sync DOM badges to the scene's current map clusters (called from scene.onFrame). */
  update(scene) {
    const root = this.root;
    if (!root) return;
    const clusters = scene.mapMode && scene.mapClusters ? scene.mapClusters.clusters : null;
    if (!clusters || !clusters.length) {
      this.clear();
      return;
    }

    // Lookup drawn photo rects by point index so badges hug the exact top-right corner of each thumbnail.
    const rects = new Map();
    if (scene.photos && scene.photos.rects) {
      for (const r of scene.photos.rects) {
        if (r.on || r.fade > 0.25) rects.set(r.index, r);
      }
    }

    const used = new Set();
    const w = scene.width;
    const h = scene.height;
    const highlighted = scene.highlighted;
    const halfDefault = (MAP_CLUSTER_PHOTO_PX * Math.max(0.75, Math.min(1.5, scene.options?.photoSize ?? 1))) / 2;

    for (const c of clusters) {
      if (c.count < 2) continue;
      const key = `${c.key}:${c.index}`;
      used.add(key);
      let el = this.els.get(key);
      if (!el) {
        el = document.createElement('div');
        el.className = 'map-badge';
        el.dataset.mapBadge = String(c.count);
        el.dataset.mapIndex = String(c.index);
        root.appendChild(el);
        this.els.set(key, el);
      }
      const text = number(c.count);
      if (el.textContent !== text) el.textContent = text;
      if (el.dataset.mapBadge !== String(c.count)) el.dataset.mapBadge = String(c.count);
      if (c.hit) el.dataset.hit = '1';
      else delete el.dataset.hit;
      if (c.index === highlighted) el.dataset.active = '1';
      else delete el.dataset.active;

      const r = rects.get(c.index);
      const ax = r ? r.x + r.w / 2 : c.x + halfDefault;
      const ay = r ? r.y - r.h / 2 : c.y - halfDefault;
      const offscreen = !(ax >= -20 && ay >= -20 && ax <= w + 20 && ay <= h + 20);
      if (offscreen || this.isBlocked(ax, ay)) {
        el.style.visibility = 'hidden';
      } else {
        el.style.visibility = 'visible';
        el.style.transform = `translate3d(${Math.round(ax)}px, ${Math.round(ay)}px, 0) translate(-70%, -35%)`;
      }
    }

    for (const [key, el] of this.els) {
      if (!used.has(key)) {
        el.remove();
        this.els.delete(key);
      }
    }
  }

  clear() {
    for (const el of this.els.values()) el.remove();
    this.els.clear();
  }
}

/** Small bar shown when a single crowded map spot has been opened into a local sunflower. */
export function MapOpenedBar({ count, onClose }) {
  if (!count) return null;
  return (
    <div className="map-opened-bar" role="status" data-map-opened={count}>
      <span>
        <span className="map-opened-count">{number(count)}</span> {t('map.here', { n: count })}
      </span>
      <button type="button" className="btn map-opened-close" onClick={onClose}>
        {t('common.closeHint')}
      </button>
    </div>
  );
}
