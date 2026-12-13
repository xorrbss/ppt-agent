"use client";

import { useRef, useState } from "react";
import { DndContext, closestCenter, KeyboardSensor, PointerSensor, useSensor, useSensors } from "@dnd-kit/core";
import { arrayMove, SortableContext, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { GripVertical, Plus, Trash2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { useGenerationCopy } from "../../generation-workspace/generationCopy";

type Outline = { content: string };
type Row = { id: string; outline: Outline };

function OutlineRow({ row, number, onChange, onRemove }: {
  row: Row;
  number: number;
  onChange: (content: string) => void;
  onRemove?: () => void;
}) {
  const copy = useGenerationCopy();
  const t = useTranslations("outlineExtras");
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } =
    useSortable({ id: row.id });
  return (
    <li ref={setNodeRef} style={{ transform: CSS.Transform.toString(transform), transition }}
      className={`relative flex items-start gap-1 bg-white py-2 ${isDragging ? "z-10 shadow-lg" : ""}`}>
      <button ref={setActivatorNodeRef} type="button" {...attributes} {...listeners}
        className="devax-btn devax-btn--ghost shrink-0 touch-none cursor-grab tabular-nums"
        aria-label={t("reorderSlideValue", { value0: number })}>
        <GripVertical className="h-4 w-4" aria-hidden />{number}
      </button>
      <textarea value={row.outline.content} aria-label={copy.page(number)}
        aria-invalid={!row.outline.content.trim()} rows={3}
        onChange={(event) => onChange(event.target.value)}
        className="devax-input min-h-20 min-w-0 flex-1 resize-y text-sm leading-6 [field-sizing:content]" />
      <button type="button" className="devax-btn devax-btn--ghost devax-btn--icon shrink-0"
        onClick={onRemove} disabled={!onRemove} aria-label={t("deleteSlideValue", { value0: number })}>
        <Trash2 className="h-4 w-4" aria-hidden />
      </button>
    </li>
  );
}

// Keep unapplied edits out of Redux so recovery always sees the last accepted outline.
export default function OutlineContent({ outlines, onApply, onCancel }: {
  outlines: Outline[];
  onApply: (next: Outline[]) => void;
  onCancel: () => void;
}) {
  const t = useTranslations("outlineExtras");
  const copy = useGenerationCopy();
  const [rows, setRows] = useState<Row[]>(() => outlines.map((outline, index) => ({ id: `slide-${index}`, outline })));
  const nextId = useRef(rows.length);
  const list = useRef<HTMLOListElement>(null);
  const valid = rows.length > 0 && rows.every(({ outline }) => outline.content.trim().length > 0);
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 5 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );
  function addPage() {
    const id = `slide-${nextId.current++}`;
    setRows((previous) => [...previous, { id, outline: { content: "" } }]);
    requestAnimationFrame(() => list.current?.lastElementChild?.querySelector("textarea")?.focus());
  }

  return (
    <section className="devax-panel px-2 py-3 sm:px-4" aria-label={copy.editingLabel}>
      <div className="flex items-center justify-between gap-2">
        <h2 className="font-semibold">{copy.count(rows.length)}</h2>
        <button type="button" className="devax-btn devax-btn--sm" onClick={addPage}>
          <Plus aria-hidden className="h-4 w-4" />{copy.add}
        </button>
      </div>
      <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={({ active, over }) => {
        if (!over || active.id === over.id) return;
        const from = rows.findIndex(({ id }) => id === active.id);
        const to = rows.findIndex(({ id }) => id === over.id);
        if (from >= 0 && to >= 0) setRows(arrayMove(rows, from, to));
      }}>
        <SortableContext items={rows} strategy={verticalListSortingStrategy}>
          <ol ref={list} className="my-2 max-h-[44dvh] divide-y divide-slate-100 overflow-y-auto p-1">
            {rows.map((row, index) => (
              <OutlineRow key={row.id} row={row} number={index + 1}
                onChange={(content) => setRows((previous) => previous.map((item) => item.id === row.id
                  ? { ...item, outline: { ...item.outline, content } } : item))}
                onRemove={rows.length > 1 ? () => setRows((previous) => previous.filter((item) => item.id !== row.id)) : undefined} />
            ))}
          </ol>
        </SortableContext>
      </DndContext>
      {!valid && <p role="status" className="mb-2 text-xs text-red-700">{copy.empty}</p>}
      <div className="devax-actions justify-end">
        <button type="button" className="devax-btn" onClick={onCancel}>{t("discardChanges")}</button>
        <button type="button" className="devax-btn devax-btn--primary" disabled={!valid}
          onClick={() => onApply(rows.map(({ outline }) => outline))}>{t("applyChanges")}</button>
      </div>
    </section>
  );
}
