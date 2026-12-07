import { useId, useRef, type KeyboardEvent } from "react";

export interface TabItem<T extends string> {
  id: T;
  label: string;
}

/* Tabs with the ARIA pattern: arrow keys move between them, Home and End jump to the ends. The
   ids come from useId, so a label with spaces is still a valid id. */
export function Tabs<T extends string>({
  label,
  items,
  value,
  onChange,
  panelId,
}: {
  label: string;
  items: readonly TabItem<T>[];
  value: T;
  onChange: (next: T) => void;
  panelId?: string;
}) {
  const base = useId();
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});

  function move(index: number) {
    const next = items[(index + items.length) % items.length];
    if (next) {
      onChange(next.id);
      refs.current[next.id]?.focus();
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    if (event.key === "ArrowRight") {
      move(index + 1);
    } else if (event.key === "ArrowLeft") {
      move(index - 1);
    } else if (event.key === "Home") {
      move(0);
    } else if (event.key === "End") {
      move(items.length - 1);
    } else {
      return;
    }
    event.preventDefault();
  }

  return (
    <div role="tablist" aria-label={label} className="tabs">
      {items.map((item, index) => {
        const selected = item.id === value;
        return (
          <button
            key={item.id}
            ref={(node) => {
              refs.current[item.id] = node;
            }}
            type="button"
            role="tab"
            id={`${base}-${item.id}`}
            aria-selected={selected}
            aria-controls={panelId}
            tabIndex={selected ? 0 : -1}
            className={selected ? "tab is-selected" : "tab"}
            onClick={() => onChange(item.id)}
            onKeyDown={(event) => onKeyDown(event, index)}
          >
            {item.label}
          </button>
        );
      })}
    </div>
  );
}
