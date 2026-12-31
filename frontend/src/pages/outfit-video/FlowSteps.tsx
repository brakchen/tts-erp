export interface FlowStepItem {
  id: string;
  label: string;
  description?: string;
}

export default function FlowSteps({ label, items, current, canSelect, onSelect }: {
  label: string;
  items: readonly FlowStepItem[];
  current: number;
  canSelect: (index: number) => boolean;
  onSelect: (index: number) => void;
}) {
  return <ol className="ov-flow" aria-label={label}>
    {items.map((item, index) => {
      const state = index === current ? 'current' : index < current ? 'done' : 'upcoming';
      const selectable = index !== current && canSelect(index);
      return <li className={`ov-flow-node is-${state}`} key={item.id}>
        <button type="button" className="ov-flow-link" aria-current={index === current ? 'step' : undefined}
          disabled={!selectable && index !== current} onClick={() => { if (selectable) onSelect(index); }}>
          <span className="ov-flow-number" aria-hidden="true">{state === 'done' ? '✓' : String(index + 1).padStart(2, '0')}</span>
          <span className="ov-flow-copy">
            <strong>{item.label}</strong>
            {item.description && <small>{item.description}</small>}
          </span>
        </button>
      </li>;
    })}
  </ol>;
}
