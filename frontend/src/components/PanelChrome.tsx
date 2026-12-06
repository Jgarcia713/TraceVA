// Panel collapse controls shared by the layout and the panels.

/** Focus `selector` after React has rendered the panel change. */
function moveFocus(selector: string) {
  requestAnimationFrame(() => document.querySelector<HTMLElement>(selector)?.focus());
}

/** A collapsed panel: a narrow strip with its name; activating it reopens the panel. */
export function Rail({ label, controls, onOpen }: { label: string; controls: string; onOpen: () => void }) {
  return (
    <button
      type="button"
      className="rail"
      aria-expanded={false}
      aria-controls={controls}
      onClick={() => {
        onOpen();
        // The rail disappears: keep keyboard focus in the reopened panel.
        moveFocus(`#${controls} .collapse`);
      }}
    >
      <span className="rail-label">{label}</span>
      <span className="visually-hidden"> (show panel)</span>
    </button>
  );
}

export function CollapseButton({ label, controls, onCollapse }: { label: string; controls: string; onCollapse: () => void }) {
  return (
    <button
      type="button"
      className="link collapse"
      aria-expanded={true}
      aria-controls={controls}
      onClick={() => {
        onCollapse();
        // This button is hidden with its panel: move focus to the rail that replaces it.
        moveFocus(`.rail[aria-controls="${controls}"]`);
      }}
    >
      Hide<span className="visually-hidden"> {label}</span>
    </button>
  );
}
