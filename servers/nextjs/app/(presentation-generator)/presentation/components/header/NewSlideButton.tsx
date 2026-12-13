"use client";

import { Plus } from "lucide-react";

export default function NewSlideButton({ label, disabledReason, onAdd }: {
  label: string;
  disabledReason?: string;
  onAdd?: () => void;
}) {
  return (
    <span title={disabledReason} className="inline-flex shrink-0">
      <button type="button" className="devax-btn devax-btn--primary devax-btn--sm !whitespace-nowrap"
        disabled={Boolean(disabledReason) || !onAdd} onClick={onAdd} data-testid="new-slide-button"
        aria-label={disabledReason ? `${label}, ${disabledReason}` : undefined}>
        <Plus className="size-4" aria-hidden="true" />
        {label}
      </button>
    </span>
  );
}
