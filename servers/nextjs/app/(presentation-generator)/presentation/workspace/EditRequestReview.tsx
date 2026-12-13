import { useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import SlideScale from "../../components/PresentationRender";
import { parseQualityReviewSlideRange, type SlideRangeParseResult } from "./workspaceChatPanelUtils";
import type { EditDeck, SlideReference } from "./workspaceEditTarget";

export type ReviewDeck = { presentation: EditDeck; presentationId: string; revision?: number };

export function EditRequestReview({ deck, slides, command, files, onCancel, onConfirm }: {
  deck: ReviewDeck;
  slides: SlideReference[];
  command: string;
  files: string[];
  onCancel: () => void;
  onConfirm: (selection?: SlideRangeParseResult) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const all = `1-${slides.length}`;
  const [range, setRange] = useState("");
  const [view, setView] = useState(0);
  useLayoutEffect(() => {
    const node = dialog.current!;
    node.showModal();
    return () => node.close();
  }, []);

  let selection: SlideRangeParseResult | undefined;
  try {
    selection = parseQualityReviewSlideRange(range, slides.length);
  } catch {
    // Keep incomplete input visible while the user types.
  }
  const indices = selection?.indices ?? [];
  const active = indices.includes(view) ? view : indices[0];
  const source = deck.presentation.slides;
  const slide = Array.isArray(source) && active !== undefined ? source[active] : null;
  const error = !range.trim() ? "여러 쪽을 입력하거나 전체 선택을 누르세요. 예: 1, 3-5"
    : !selection ? `1~${slides.length}쪽 사이에서 중복 없이 입력하세요.`
    : indices.length < 2 ? "한 페이지만 수정하려면 돌아가서 해당 페이지를 고정하세요." : null;
  const whole = indices.length === slides.length;
  return createPortal(
    <dialog ref={dialog} aria-label="여러 페이지 수정 미리보기"
      className="m-auto max-h-[90dvh] w-[min(94vw,640px)] overflow-y-auto rounded-2xl bg-white p-5 text-sm text-slate-800 shadow-xl backdrop:bg-slate-950/50"
      onKeyDown={event => event.stopPropagation()}
      onCancel={event => { event.preventDefault(); onCancel(); }}>
      <h2 className="text-lg font-semibold">AI 수정 요청 미리보기</h2>
      <p className="mt-1 text-xs text-slate-600">현재 페이지와 요청을 확인하세요. 전송하면 AI가 선택한 범위에서 수정하고 저장합니다.</p>
      <p className="my-3 max-h-28 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-50 p-3">{command}</p>
      {files.length > 0 && <p className="mb-3 break-words">첨부 파일 · {files.join(", ")}</p>}
      <div className="flex items-center gap-2">
        <label className="flex min-w-0 flex-1 items-center gap-2">
          <span className="shrink-0 font-medium">수정할 쪽</span>
          <input autoFocus value={range} onChange={event => setRange(event.target.value)}
            onFocus={event => event.target.select()} placeholder="예: 1, 3-5"
            aria-invalid={!!range.trim() && !!error} aria-describedby="edit-range-status"
            className="h-10 min-w-0 flex-1 rounded-md border border-slate-300 px-3" />
        </label>
        <button type="button" className="h-10 rounded-md border px-3" onClick={() => setRange(all)}>전체 선택</button>
      </div>
      <p id="edit-range-status" role="status" className={`my-2 text-xs ${range.trim() && error ? "text-red-700" : "text-slate-600"}`}>
        {error ?? `총 ${slides.length}쪽 중 ${indices.length}쪽 선택 · 아래 번호를 누르면 현재 화면을 볼 수 있습니다.`}
      </p>
      <div className="flex max-h-24 flex-wrap gap-1 overflow-y-auto">
        {indices.map(index => <button key={slides[index].id} type="button"
          aria-pressed={active === index} onClick={() => setView(index)}
          className="min-h-9 rounded-md border px-2 aria-pressed:border-blue-700 aria-pressed:bg-blue-700 aria-pressed:text-white">
          {index + 1}쪽
        </button>)}
      </div>
      {slide && <figure className="mt-3">
        <figcaption className="mb-1 text-xs text-slate-600">수정 전 · {active + 1}쪽</figcaption>
        <div className="pointer-events-none overflow-hidden rounded-lg border">
          <SlideScale key={slide.id} slide={slide} theme={deck.presentation.theme} isClickable={false}
            preferAuthoredHtml resolveSvgAssets />
        </div>
      </figure>}
      <div className="sticky bottom-0 mt-3 flex justify-end gap-2 bg-white py-1">
        <button type="button" onClick={onCancel} className="min-h-11 rounded-lg border px-4">돌아가기</button>
        <button type="button" disabled={!!error || !slide}
          onClick={() => { if (selection && !error) onConfirm(whole ? undefined : selection); }}
          className="min-h-11 rounded-lg bg-blue-700 px-4 font-medium text-white disabled:opacity-50">
          {error ? "수정 요청" : `${whole ? "전체" : "선택한"} ${indices.length}쪽 수정 요청`}
        </button>
      </div>
    </dialog>, document.body,
  );
}
