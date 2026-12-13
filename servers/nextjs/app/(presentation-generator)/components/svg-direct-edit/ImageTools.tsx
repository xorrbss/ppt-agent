"use client";

import { useEffect, useState } from "react";
import { Check } from "lucide-react";
import { EditError, loadImageOptions, type Change, type ElementHit, type HitMap,
  type ImageOptions, type Margins, type Scope } from "./api";

export type ImageDraft =
  | { mode: "crop"; margins: Margins }
  | { mode: "replace"; attachmentId?: string };

const edges = [["left", "왼쪽", "right"], ["right", "오른쪽", "left"],
  ["top", "위", "bottom"], ["bottom", "아래", "top"]] as const;

export function ImageTools({ scope, hit, map, draft, update, save, cancel, button }: {
  scope: Scope;
  hit: ElementHit;
  map: HitMap;
  draft: ImageDraft;
  update: (draft: ImageDraft) => void;
  save: (change: Change) => void;
  cancel: () => void;
  button: string;
}) {
  const [options, setOptions] = useState<ImageOptions | null>(null);
  const [error, setError] = useState("");
  const { presentationId, slideId, index, revision, svg } = scope;
  useEffect(() => {
    const controller = new AbortController();
    loadImageOptions({ presentationId, slideId, index, revision, svg }, hit, map, controller.signal)
      .then(data => { if (!controller.signal.aborted) setOptions(data); })
      .catch(reason => {
        if (!controller.signal.aborted)
          setError(reason instanceof EditError ? reason.message : "이미지 정보를 확인하지 못했습니다.");
      });
    return () => controller.abort();
  }, [hit, map, presentationId, slideId, index, revision, svg]);

  const selected = draft.mode === "replace" ? options?.choices.find(item => item.id === draft.attachmentId) : null;
  const margins = draft.mode === "crop" ? draft.margins : null;
  const ready = !!options && (margins ? Object.values(margins).some(value => value > 0) : !!selected);
  function submit() {
    if (!options || !ready) return;
    const target = { tag: "image" as const, path: hit.path, original_id: options.original.id,
      original_sha256: options.original.sha256 };
    if (margins) save({ ...target, action: "crop_image", ...margins });
    else if (selected) save({ ...target, action: "replace_image", attachment_id: selected.id,
      attachment_sha256: selected.sha256 });
  }

  return (
    <div role="group" aria-label={margins ? "이미지 자르기" : "이미지 교체"}
      className="flex max-w-full flex-col gap-2 p-1">
      {!options ? <span role="status">{error || "이미지 확인 중…"}</span> :
        margins ? (
          <div className="flex flex-wrap items-center justify-center gap-3">
            <div className="relative overflow-hidden rounded bg-slate-100">
              <img src={"data:image/png;base64," + options.original.png} alt="자를 이미지"
                className="block max-h-32 max-w-44" draggable={false} />
              <div className="pointer-events-none absolute border-2 border-blue-600"
                style={{ left: margins.left + "%", right: margins.right + "%", top: margins.top + "%",
                  bottom: margins.bottom + "%", boxShadow: "0 0 0 200px rgb(15 23 42 / 55%)" }} />
            </div>
            <div className="grid gap-1">
              <span className="text-xs text-slate-600">제거할 가장자리 비율</span>
              {edges.map(([key, label, opposite]) => (
                <label key={key} className="flex items-center gap-2 text-xs">
                  <span className="w-9">{label}</span>
                  <input type="range" min={0} max={99 - margins[opposite]} value={margins[key]}
                    className="w-28 accent-blue-600" onChange={event =>
                      update({ mode: "crop", margins: { ...margins, [key]: event.target.valueAsNumber } })} />
                  <span className="w-8 text-right tabular-nums">{margins[key]}%</span>
                </label>
              ))}
            </div>
          </div>
        ) : options.choices.length ? (
          <>
            <span className="text-xs text-slate-600">이 문서에 첨부된 이미지에서 선택하세요.</span>
            <div className="flex max-w-md gap-2 overflow-x-auto p-1">
              {options.choices.map((item, i) => (
                <button type="button" key={item.id} aria-pressed={selected === item}
                  className="h-20 w-20 shrink-0 rounded border bg-slate-50 aria-pressed:ring-2 aria-pressed:ring-blue-600"
                  onClick={() => update({ mode: "replace", attachmentId: item.id })}>
                  <img src={"data:image/png;base64," + item.png} alt={`첨부 이미지 ${i + 1}`}
                    className="h-full w-full object-contain" draggable={false} />
                </button>
              ))}
            </div>
          </>
        ) : <span role="status">교체할 수 있는 다른 첨부 이미지가 없습니다.</span>}
      <div className="flex justify-end gap-1">
        <button type="button" className={button} onClick={cancel}>취소</button>
        <button type="button" className={button} disabled={!ready} onClick={submit}>
          <Check size={15} />{margins ? "자르기 저장" : "교체 저장"}
        </button>
      </div>
    </div>
  );
}
