"use client";

import { useEffect, useRef, useState, type PointerEvent } from "react";
import { useRetainedEdit } from "./DirectEditSession";
import { createPortal } from "react-dom";
import { useStore } from "react-redux";
import { AlignCenter, AlignLeft, AlignRight, Bold, Check, Crop, ImagePlus, Pencil, Undo2, X } from "lucide-react";
import type { AuthoredCanvasContract } from "@/lib/authored-canvas";
import { notify } from "@/components/ui/sonner";
import { setFlaggedSlides, setPresentationData, type PresentationData } from "@/store/slices/presentationGeneration";
import type { RootState } from "@/store/store";
import { normalizeBackendAssetUrls } from "@/utils/api";
import { deriveFlaggedSlideMap } from "../../presentation/utils/flaggedSlides";
import { ImageTools, type ImageDraft } from "./ImageTools";
import {
  EditError, loadHitMap, newAttempt, readCanonical, saveChange,
  type Attempt, type Bounds, type Change, type ElementHit, type HitMap, type Scope,
} from "./api";

type Drag = { mode: "resize" | "move"; x: number; y: number; pointer: number; hit: ElementHit };
const labels = { text: "텍스트", tspan: "텍스트 구간", image: "이미지", rect: "사각형", circle: "원", ellipse: "타원" };
const button = "inline-flex h-8 shrink-0 items-center justify-center gap-1 rounded px-2 text-sm hover:bg-slate-100 focus-visible:ring-2 focus-visible:ring-blue-500 disabled:opacity-40";
const target = ({ tag, path }: ElementHit) => ({ tag, path });

export function SvgDirectEditor({ scope, canvas, protectedPreview }: {
  scope: Scope & { panel: HTMLDivElement };
  canvas: AuthoredCanvasContract;
  protectedPreview: boolean;
}) {
  const store = useStore<RootState>();
  const [map, setMap] = useState<HitMap | null>(null);
  const [focused, select] = useState<ElementHit | null>(null);
  const { entry, retain, release } = useRetainedEdit(scope);
  const matches = !!map && entry?.digest === map.source_digest;
  const selected = matches ? entry?.target ?? focused : focused;
  const draft = matches ? entry?.text ?? null : null;
  const imageDraft = matches ? entry?.image ?? null : null;
  function setImageDraft(image: ImageDraft) {
    if (map && selected) retain(map.source_digest, selected, null, null, false, undefined, image);
  }
  const [ghost, setGhost] = useState<Bounds | null>(null);
  const [swap, setSwap] = useState(false);
  const [message, setMessage] = useState("");
  const [requestActive, setBusy] = useState(false);
  const busy = requestActive || !!entry?.saving;
  const pending = matches ? entry?.attempt ?? null : null;
  const [reload, setReload] = useState(false);
  const inFlight = useRef(false);
  const drag = useRef<Drag | null>(null);
  const layer = useRef<HTMLDivElement>(null);
  const { widthPx: width, heightPx: height } = canvas;
  const { presentationId, slideId, index, revision, svg } = scope;

  useEffect(() => {
    const abort = new AbortController();
    const deck = store.getState().presentationGeneration.presentationData;
    const reason = deck?.direct_edit_unavailable?.[slideId];
    if (!deck || protectedPreview || reason) {
      if (protectedPreview || reason === "svg_direct_fixed_glyph") {
        setMessage("고정 글리프 미리보기는 직접 편집할 수 없습니다.");
      } else if (reason === "svg_local_edit_source_preservation_unsupported") {
        setMessage("원본을 보존하는 페이지는 직접 편집할 수 없습니다.");
      } else if (reason === "svg_direct_native_protected") {
        setMessage("표·차트 등 원본 개체를 보호하기 위해 이 페이지의 직접 편집이 제한됩니다.");
      } else {
        setMessage("현재 페이지는 직접 편집할 수 없습니다.");
      }
      return;
    }
    loadHitMap({ presentationId, slideId, index, revision, svg }, deck, abort.signal)
      .then(value => { if (!abort.signal.aborted) setMap(value); })
      .catch(error => {
        if (abort.signal.aborted) return;
        setMessage(error instanceof EditError ? error.message : "편집 정보를 확인할 수 없습니다.");
        setReload(error instanceof EditError && error.reload);
      });
    return () => abort.abort();
  }, [index, presentationId, protectedPreview, revision, slideId, store, svg]);

  function reset() {
    clearEditor();
  }
  function clearEditor(owner?: Attempt) {
    drag.current = null;
    select(null);
    release(owner);
    setGhost(null);
    setSwap(false);
    setMessage("");
  }

  function applyReadback(deck: PresentationData) {
    const current = store.getState().presentationGeneration;
    if (current.presentationData?.id !== deck.id || current.isStreaming ||
        (current.presentationData.revision ?? -1) > (deck.revision ?? -1)) return;
    store.dispatch(setPresentationData(deck));
    store.dispatch(setFlaggedSlides(deriveFlaggedSlideMap(deck)));
  }

  async function refresh() {
    setBusy(true);
    try {
      applyReadback(normalizeBackendAssetUrls(await readCanonical(scope, revision)));
    } catch {
      setMessage("최신 문서를 불러오지 못했습니다. 다시 시도하세요.");
    } finally {
      setBusy(false);
    }
  }

  async function save(change: Change, retry?: Attempt) {
    if (!map || inFlight.current || reload || (pending && !retry)) return;
    const attempt = retry ?? newAttempt(change);
    retain(map.source_digest, selected, draft, attempt, true, undefined, imageDraft);
    inFlight.current = true;
    setBusy(true);
    setMessage("");
    try {
      const deck = await saveChange(scope, map, attempt);
      applyReadback(deck);
      notify.success(`${index + 1}쪽 변경 사항을 저장했습니다.`);
      clearEditor(attempt);
    } catch (error) {
      setGhost(null);
      if (error instanceof EditError) {
        if (draft !== null || imageDraft) retain(map.source_digest, selected, draft, null, false, attempt, imageDraft);
        else release(attempt);
        setMessage(error.message);
        setReload(error.reload);
      } else {
        retain(map.source_digest, selected, draft, attempt, false, attempt, imageDraft);
        setMessage("저장 결과를 확인하지 못했습니다. 같은 작업의 상태를 다시 확인하세요.");
      }
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  const locked = busy || reload || !!pending;
  function startText(hit: ElementHit) {
    if (locked || draft !== null || imageDraft) return;
    select(hit);
    setSwap(false);
    if (!hit.actions.includes("text") || hit.text == null) {
      setMessage("원문과 한 곳으로 연결된 본문 텍스트만 바꿀 수 있습니다.");
      return;
    }
    setMessage("");
    if (map) retain(map.source_digest, hit, hit.text);
  }

  function begin(event: PointerEvent<HTMLButtonElement>, hit: ElementHit, mode: Drag["mode"]) {
    if (event.button !== 0 || locked || draft !== null || imageDraft || !event.isPrimary) return;
    event.stopPropagation();
    if (swap && selected) {
      if (hit !== selected && hit.actions.includes("swap_images") &&
          String(hit.path.slice(0, -1)) === String(selected.path.slice(0, -1))) {
        setSwap(false);
        void save({ action: "swap_images", ...target(selected), other_path: hit.path });
      } else {
        setMessage("같은 그룹의 다른 이미지를 선택하세요.");
      }
      return;
    }
    select(hit);
    setMessage("");
    if (!hit.actions.includes(mode)) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { x: event.clientX, y: event.clientY, mode, hit, pointer: event.pointerId };
  }

  function track(event: PointerEvent, finish: boolean) {
    const state = drag.current;
    if (!state || event.pointerId !== state.pointer || !layer.current) return;
    if (finish) drag.current = null;
    const dx = event.clientX - state.x, dy = event.clientY - state.y;
    if (Math.hypot(dx, dy) < 4) { setGhost(null); return; }
    const rect = layer.current.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const shiftX = Math.round(dx * width / rect.width), shiftY = Math.round(dy * height / rect.height);
    transformHit(state, shiftX, shiftY, finish);
  }

  function keyboardTransform(event: React.KeyboardEvent<HTMLButtonElement>, hit: ElementHit, resizeHandle = false) {
    if (hit !== selected || locked || swap || draft !== null || imageDraft || drag.current ||
        event.altKey || event.ctrlKey || event.metaKey) return;
    const mode = resizeHandle || event.shiftKey ? "resize" : "move";
    const dx = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
    const dy = event.key === "ArrowUp" ? -1 : event.key === "ArrowDown" ? 1 : 0;
    if (!(dx || dy) || !hit.actions.includes(mode)) return;
    event.preventDefault();
    event.stopPropagation();
    if (!event.repeat) transformHit({ hit, mode }, dx, dy, true);
  }

  function transformHit(state: Pick<Drag, "hit" | "mode">, shiftX: number, shiftY: number, finish: boolean) {
    const [x, y, w, h] = state.hit.bounds;
    if (state.mode === "move") {
      const mx = Math.max(-x, Math.min(shiftX, width - x - w));
      const my = Math.max(-y, Math.min(shiftY, height - y - h));
      if (!mx && !my) { setGhost(null); return; }
      setGhost([x + mx, y + my, w, h]);
      if (finish) void save({ action: "move", ...target(state.hit), dx: mx, dy: my });
    } else {
      let nextW = Math.max(1, Math.min(w + shiftX, width - x));
      let nextH = Math.max(1, Math.min(h + shiftY, height - y));
      if (state.hit.tag === "circle") {
        const side = Math.abs(shiftX) > Math.abs(shiftY) ? nextW : nextH;
        nextW = nextH = Math.min(side, width - x, height - y);
      }
      if (nextW === w && nextH === h) { setGhost(null); return; }
      setGhost([x, y, nextW, nextH]);
      if (finish) void save({ action: "resize", ...target(state.hit), width: nextW, height: nextH });
    }
  }

  const box = ([x, y, w, h]: Bounds) => ({
    left: `${100 * x / width}%`, top: `${100 * y / height}%`,
    width: `${100 * w / width}%`, height: `${100 * h / height}%`,
  });
  const bounds = ghost ?? selected?.bounds;
  const textEditing = selected && draft !== null;
  const unsavedText = textEditing && draft !== selected?.text;
  const panelPosition = bounds && bounds[1] > height / 2 ? "top-2" : "bottom-2";
  const panel = busy || message || selected || pending || map?.undo;

  return (
    <div ref={layer} data-testid="svg-direct-editor"
      className="absolute inset-0"
      onPointerMove={event => track(event, false)}
      onPointerUp={event => track(event, true)}
      onPointerCancel={() => { drag.current = null; setGhost(null); }}
      onPointerDown={event => {
        if (event.target === event.currentTarget && map && !locked && draft === null && !imageDraft) reset();
      }}
      onDoubleClick={event => {
        if (event.target === event.currentTarget && map && !locked && draft === null && !imageDraft)
          setMessage("프레임과 보호된 요소 또는 지원하지 않는 구조는 편집할 수 없습니다.");
      }}
      onKeyDown={event => {
        if (event.key === "Escape" && !locked && map) { event.stopPropagation(); reset(); }
      }}
    >
      {map?.elements.map(hit => (
        <button type="button" key={hit.path.join(".")} data-svg-path={hit.path.join(".")}
          aria-label={hit.text || labels[hit.tag]} aria-pressed={hit === selected}
          disabled={locked || draft !== null || !!imageDraft}
          style={{ ...box(hit.bounds), borderRadius: ["circle", "ellipse"].includes(hit.tag) ? "50%" : 0 }}
          className={`absolute m-0 border-0 bg-transparent p-0 hover:outline hover:outline-2 hover:outline-blue-400 focus-visible:outline-blue-600 ${hit.text ? "cursor-text" : "cursor-move"} ${hit === selected ? "touch-none" : ""}`}
          onPointerDown={event => begin(event, hit, "move")}
          onKeyDown={event => keyboardTransform(event, hit)}
          aria-description={[
            hit.actions.includes("move") && "선택 후 방향키로 이동",
            hit.actions.includes("resize") && "선택 후 Shift와 방향키로 크기 조절",
          ].filter(Boolean).join(". ") || undefined}
          onClick={event => { if (event.detail === 0) select(hit); }}
          onDoubleClick={() => { if (hit.text) startText(hit); }}
        />
      ))}
      {selected && bounds && (
        <div style={box(bounds)} className="pointer-events-none absolute border-2 border-blue-600 bg-blue-500/5">
          {selected.actions.includes("resize") && !locked && !swap && !imageDraft && !textEditing && (
            <button type="button" aria-label="방향키로 크기 조절" title="드래그 또는 방향키로 크기 조절"
              onKeyDown={event => keyboardTransform(event, selected, true)}
              className="pointer-events-auto absolute -bottom-2 -right-2 h-5 w-5 touch-none cursor-nwse-resize rounded border-2 border-blue-600 bg-white"
              onPointerDown={event => begin(event, selected, "resize")} />
          )}
        </div>
      )}
      {panel && createPortal(
        <div className={`absolute inset-x-2 ${panelPosition} flex justify-center font-sans text-slate-800`}
          onKeyDown={event => {
            event.stopPropagation();
            if (event.key === "Escape" && !locked && map) {
              if (unsavedText || imageDraft) setMessage("편집 내용을 버리려면 취소를 누르세요.");
              else reset();
            }
          }}>
          <div className="pointer-events-auto max-w-full rounded-lg border border-slate-200 bg-white p-1.5 text-sm shadow-lg">
            {busy ? <span role="status" className="px-2">검증 및 저장 상태 확인 중…</span> :
              <div className="flex flex-wrap items-center justify-center gap-1">
                {message && <span role="status" className="max-w-md px-2 text-xs text-slate-700">{message}</span>}
                {pending && <button type="button" className={button} onClick={() => void save(pending.change, pending)}>상태 확인</button>}
                {reload && <button type="button" className={button} onClick={() => void refresh()}>다시 불러오기</button>}
                {!locked && (selected && map && imageDraft ? (
                  <ImageTools scope={scope} hit={selected} map={map} draft={imageDraft}
                    update={setImageDraft} save={save} cancel={reset} button={button} />
                ) : selected && textEditing ? (
                  <form className="flex min-w-0 flex-1 items-center gap-1" onSubmit={event => {
                    event.preventDefault();
                    if (draft?.trim() && selected.text && draft !== selected.text)
                      void save({ ...target(selected), action: "text", old_text: selected.text, new_text: draft });
                  }}>
                    {unsavedText && <span role="status" className="shrink-0 px-1 text-xs text-amber-800">저장 전</span>}
                    <input autoFocus value={draft ?? ""}
                      onKeyDown={event => {
                        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
                          event.preventDefault();
                          if (!event.nativeEvent.isComposing) event.currentTarget.form?.requestSubmit();
                        }
                      }} maxLength={4096} aria-label="본문 텍스트 편집"
                      className="h-9 w-80 min-w-0 max-w-full select-text rounded border border-blue-500 bg-white px-2"
                onChange={event => {
                  if (map) retain(map.source_digest, selected, event.target.value);
                }} />
                    <button className={button} aria-label="저장" aria-keyshortcuts="Control+s Meta+s" title="저장 (Ctrl+S)" disabled={!draft?.trim() || draft === selected.text}><Check size={16} />저장</button>
                    <button type="button" className={button} onClick={reset}>취소</button>
                  </form>
                ) : <>
                  {selected && <span className="px-2 text-xs">{labels[selected.tag]}</span>}
                  {selected && !swap && <span className="text-xs text-slate-600">
                    {selected.actions.includes("move") && "방향키 이동 "}
                    {selected.actions.includes("resize") && "Shift + 방향키 크기 조절"}
                  </span>}
                  {selected?.actions.includes("text") && <button className={button} type="button" onClick={() => startText(selected)}><Pencil size={14} />문구 수정</button>}
                  {selected?.actions.includes("format") && <TextFormat key={selected.path.join(".")} hit={selected} save={save} />}
                  {selected?.tag === "image" && <>
                    {selected.actions.includes("swap_images") && <button type="button" className={button} onClick={() => setSwap(!swap)}>
                      {swap ? "다른 이미지 선택 · 취소" : "이미지 맞교환"}
                    </button>}
                    {!swap && (selected.image_tools ? <>
                      <button type="button" className={button} onClick={() => {
                        setMessage("");
                        setImageDraft({ mode: "replace" });
                      }}><ImagePlus size={15} />이미지 교체</button>
                      <button type="button" className={button} onClick={() => {
                        setMessage("");
                        setImageDraft({ mode: "crop", margins: { left: 0, top: 0, right: 0, bottom: 0 } });
                      }}><Crop size={15} />자르기</button>
                    </> : <span className="px-1 text-xs text-slate-500">이미지 교체·자르기 제한</span>)}
                  </>}
                  {map?.undo && !textEditing && !imageDraft && <button className={button} type="button" onClick={() => void save({ action: "undo", operation_id: map.undo! })}><Undo2 size={15} />직전 편집 되돌리기</button>}
                  {map && !textEditing && !imageDraft && (selected || message) && <button type="button" aria-label="선택 해제" className={button} onClick={reset}><X size={15} /></button>}
                </>)}
              </div>}
          </div>
        </div>, scope.panel)}
    </div>
  );
}

function TextFormat({ hit, save }: { hit: ElementHit; save: (change: Change) => void }) {
  const [size, setSize] = useState(String(hit.font_size ?? ""));
  const change = { ...target(hit), action: "format" as const };
  return <>
    <form className="flex items-center gap-1" onSubmit={event => {
      event.preventDefault();
      if (Number(size) > 0 && Number(size) !== hit.font_size) save({ ...change, font_size: Number(size) });
    }}>
      <input type="number" aria-label="글자 크기(px)" min={1} max={512} step="any" required value={size}
        onChange={event => setSize(event.target.value)} className="h-8 w-16 rounded border px-1" />
      <button aria-label="글자 크기 적용" className={button} disabled={Number(size) === hit.font_size}><Check size={14} /></button>
    </form>
    <button type="button" className={button} aria-label="굵게" onClick={() => save({ ...change, weight: "700" })}><Bold size={15} /></button>
    <button type="button" className={button} onClick={() => save({ ...change, weight: "400" })}>보통</button>
    {([["start", "왼쪽", AlignLeft], ["middle", "가운데", AlignCenter], ["end", "오른쪽", AlignRight]] as const)
      .map(([anchor, title, Icon]) => <button type="button" key={anchor} className={button} aria-label={title + " 정렬"}
        onClick={() => save({ ...change, anchor })}><Icon size={15} /></button>)}
    {["#172554", "#2563eb", "#b91c1c", "#ffffff"].map(fill =>
      <button type="button" key={fill} aria-label={`글자색 ${fill}`} style={{ backgroundColor: fill }}
        className="h-5 w-5 rounded-full border border-slate-300" onClick={() => save({ ...change, fill })} />)}
  </>;
}
