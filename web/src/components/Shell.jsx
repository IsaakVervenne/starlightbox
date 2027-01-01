import './Shell.css';

/**
 * The fixed regions of the star map. Each slot is a region with its own place and layer; a page fills
 * the slots it needs and leaves the rest out. The page never scrolls: a slot's content scrolls inside itself
 * (`.panel` with a `.panel-body`, styles/base.css).
 *
 * - `canvas`: full screen, under everything (the WebGL canvas).
 * - `top`: a bar between the two columns (the search box).
 * - `left`: the left column (the panel), as tall as the window allows.
 * - `notice`: the bottom of the left column, under the panel (notices; the panel shrinks to make room).
 * - `right`: the right column (the legend).
 * - `detail`: a column on the right that covers the legend while it is open; the top bar moves out of its way.
 * - `overlay`: full screen, lets the pointer through: the tooltip on top of everything, the `.labels` root of
 *   components/labelLayer.js under the columns (Shell.css).
 *
 * Text that sits on the star field goes in a `.panel` inside its slot, never on the bare canvas.
 *
 * @param {{ canvas?: import('react').ReactNode, top?: import('react').ReactNode, left?: import('react').ReactNode,
 *   right?: import('react').ReactNode, detail?: import('react').ReactNode, notice?: import('react').ReactNode,
 *   overlay?: import('react').ReactNode }} props
 */
export default function Shell({ canvas, top, left, right, detail, notice, overlay }) {
  const has = (slot) => slot !== undefined && slot !== null && slot !== false;
  return (
    <div className="shell" data-detail={has(detail) ? '' : undefined}>
      <div className="shell-canvas">{canvas}</div>
      {has(top) && <header className="shell-top">{top}</header>}
      {(has(left) || has(notice)) && (
        <div className="shell-left">
          {has(left) && <div className="shell-left-main">{left}</div>}
          {has(notice) && (
            <div className="shell-notice" role="status">
              {notice}
            </div>
          )}
        </div>
      )}
      {has(right) && <aside className="shell-right">{right}</aside>}
      {has(detail) && <aside className="shell-detail">{detail}</aside>}
      <div className="shell-overlay">{overlay}</div>
    </div>
  );
}
