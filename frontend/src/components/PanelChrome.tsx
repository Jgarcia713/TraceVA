// Panel collapse controls shared by the layout and the panels.
/** A collapsed panel: a narrow strip with its name; activating it reopens the panel. */
export function Rail({ label, controls, onOpen }: { label: string; controls: string; onOpen: () => void }) {
  return (
    <button type="button" className="rail" aria-expanded={false} aria-controls={controls} onClick={onOpen}>
      <span className="rail-label">{label}</span>
      <span className="visually-hidden"> (show panel)</span>
    </button>
  );
}

export function CollapseButton({ label, controls, onCollapse }: { label: string; controls: string; onCollapse: () => void }) {
  return (
    <button type="button" className="link collapse" aria-expanded={true} aria-controls={controls} onClick={onCollapse}>
      Hide<span className="visually-hidden"> {label}</span>
    </button>
  );
}
