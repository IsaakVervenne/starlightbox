// The fade itself is in styles/base.css ([data-fade-start], [data-fade-end]).
//
// Marks a scrolling box with where more content hides, so the CSS can fade that edge out:
// `data-fade-start` when it is scrolled away from its start, `data-fade-end` when there is more
// past its end. A box that fits gets neither, so it is never faded for nothing.
import { useEffect } from 'react';

/**
 * @param {{ current: HTMLElement|null }} ref  the scrolling element
 * @param {'y'|'x'} [axis]
 * @param {unknown} [content]  anything whose change can change the scroll height (re-checks)
 */
export function useScrollFade(ref, axis = 'y', content = null) {
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const update = () => {
      const pos = axis === 'x' ? el.scrollLeft : el.scrollTop;
      const size = axis === 'x' ? el.clientWidth : el.clientHeight;
      const full = axis === 'x' ? el.scrollWidth : el.scrollHeight;
      // 2 px of slack: zoomed layouts round the scroll size up by a pixel.
      el.toggleAttribute('data-fade-start', pos > 2);
      el.toggleAttribute('data-fade-end', pos + size < full - 2);
    };
    update();
    el.addEventListener('scroll', update, { passive: true });
    const ro = new ResizeObserver(update);
    ro.observe(el);
    for (const child of el.children) ro.observe(child);
    return () => {
      el.removeEventListener('scroll', update);
      ro.disconnect();
    };
  }, [ref, axis, content]);
}
