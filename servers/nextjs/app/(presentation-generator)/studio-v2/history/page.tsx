"use client";

import { memo, useEffect, useRef, useState } from "react";
import { ArrowDownToLine, PencilLine, Maximize2, Layers, X } from "lucide-react";
import css from "../studio.module.css";

type Usage = { model: string | null; calls: number; input_tokens: number | null; output_tokens: number | null; elapsed_ms: number };
async function post(action: "export", body: object, signal?: AbortSignal) {
  const response = await fetch("/api/v1/ppt/studio-v2/" + action, {
    method: "POST", credentials: "same-origin", signal,
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  return checked(response);
}

async function checked(response: Response) {
  if (response.redirected || response.status === 401) throw new Error("로그인 후 다시 시도하세요.");
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new Error(typeof error?.detail === "string" ? error.detail : "요청을 처리하지 못했습니다. 입력과 연결을 확인하세요.");
  }
  return response;
}

function Slide({ svg, title, ratio }: { svg: string; title: string; ratio?: number }) {
  // Isolate server images from the editor DOM.
  // eslint-disable-next-line @next/next/no-img-element
  return <img className={css.slide} alt={title} style={{ aspectRatio: ratio }} src={"data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg)} />;
}

function useTicketExport(ticket: string | undefined, setError: (message: string) => void) {
  const [format, setFormat] = useState<"pptx" | "pdf">("pptx");
  const [exportStatus, setExportStatus] = useState<"idle" | "saving" | "waiting" | "timeout" | "done">("idle");
  const exportRequest = useRef<AbortController | null>(null);
  const saving = exportStatus === "saving" || exportStatus === "waiting";

  useEffect(() => () => exportRequest.current?.abort(), []);

  async function download(target: "pptx" | "pdf") {
    if (!ticket || exportRequest.current) return;
    const controller = new AbortController();
    exportRequest.current = controller;
    const { signal } = controller;
    setFormat(target);
    const body = { ticket, format: target };
    setExportStatus("saving");
    setError("");
    try {
      let response = await post("export", body, signal);
      while (response.status === 202) {
        setExportStatus("waiting");
        await new Promise<void>((resolve, reject) => {
          const abort = () => { window.clearTimeout(timer); reject(signal.reason); };
          const timer = window.setTimeout(() => {
            signal.removeEventListener("abort", abort);
            resolve();
          }, 2000);
          signal.addEventListener("abort", abort, { once: true });
          if (signal.aborted) abort();
        });
        response = await post("export", body, signal);
      }
      const blob = await response.blob();
      if (!blob.size || /json|text/i.test(blob.type)) throw new Error(`${target.toUpperCase()} 파일을 받지 못했습니다.`);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = `DevAX-Slides.${target}`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
      setExportStatus("done");
    } catch (e) {
      setExportStatus(signal.aborted ? "timeout" : "idle");
      if (!signal.aborted) setError(e instanceof Error ? e.message : "다운로드에 실패했습니다.");
    } finally {
      exportRequest.current = null;
    }
  }


  const button = <div className={css.row}>{(["pptx", "pdf"] as const).map(target =>
    <button key={target} className={target === "pptx" ? css.primary : undefined} disabled={saving || !ticket}
      type="button" onClick={() => void download(target)}><ArrowDownToLine />{target.toUpperCase()}
      {target === format && saving ? " 준비 중…" : target === format && exportStatus === "timeout" ? " 이어받기" : " 다운로드"}
    </button>)}
    {saving && <button type="button" onClick={() => exportRequest.current?.abort()}>대기 중단</button>}
  </div>;
  const notice = <p role="status">{exportStatus === "timeout" ? "파일 준비는 계속됩니다. 이어받기를 누르면 같은 작업을 확인합니다."
          : exportStatus === "waiting" ? `${format.toUpperCase()} 파일을 준비하고 있습니다.`
          : exportStatus === "done" ? `문서 목록에 저장하고 ${format.toUpperCase()} 다운로드를 시작했습니다.`
          : "다운로드한 자료는 문서 목록에도 저장됩니다."}</p>;
  return { saving, setExportStatus, button, notice };
}

type SourceSlide = {
  number: number; svg?: string; preview_png?: string; width: number; height: number;
  route: "engine" | "hybrid" | "creative"; headline: string | null;
};
type DesignPin = { templateId: string; revision: number; digest: string };
type SourceDesign = { name: string; pin: DesignPin; supportedModes: string[]; kind: string; registrationState: string; fontState: string };
type DocumentState = "queued" | "running" | "partial" | "failed" | "ready";
const directions = { editorial: "콘텐츠 강조", preserve: "원본 중심", template: "템플릿 중심" };
type Variant = keyof typeof directions;
const appliedDirections = { ...directions, legacy: "기존 방식" };
const roleLabels = {
  cover: "표지", contents: "목차", section: "간지", data: "데이터", flow: "흐름도", mixed: "복합 구성", body: "본문",
};
type PageInfo = Pick<SourceSlide, "number" | "width" | "height"> & {
  state: "pending" | "failed" | "ready";
  premium_editable?: boolean;
  premium_balance_available?: boolean;
  role?: keyof typeof roleLabels | null;
  route?: string | null; headline?: string | null; error?: string | null;
};
type DocumentSummary = { ticket: string; title: string; state: DocumentState; edited_page?: number | null; premium_page?: number | null; premium_pages?: number[] };
type Recent = DocumentSummary & { count: number; ready: number; updated_at: string };
const layoutNames = {
  "guided-v1": "제목과 본문 위계 적용 (시험)",
  "adaptive-v7": "도넛 차트 범례와 비율 정렬 (v7 · 시험)",
  "adaptive-v6": "표지와 본문 강조 복원 (v6 · 시험)",
  "adaptive-v5": "밀집 표 여백 개선 (v5)",
  "adaptive-v4": "섹션에 공용 본문 허용 (v4)",
  "adaptive-v3": "표 구분선·배경 맞춤",
  "adaptive-v2": "문단·표 간격 개선",
  "adaptive-v1": "본문 재배치 v1",
  "source-v1": "원본 배치 우선",
};
type BodyLayout = keyof typeof layoutNames;
type SourceResult = DocumentSummary & { variant?: Variant | "legacy"; frame_policy?: "theme" | "registered";
  parent_ticket?: string | null; premium_strategy?: "reflow" | "vectors" | null;
  frame_colors?: boolean; supplemental_fonts?: boolean; body_layout?: BodyLayout | null; template_pin: DesignPin | null; slides: PageInfo[]; usage: Usage };

const documentLabels = { queued: "대기 중", running: "생성 중", partial: "일부 실패", failed: "생성 실패", ready: "생성 완료" };
const pageLabels = { pending: "준비 중", failed: "실패", ready: "완료" };
const routeLabels: Record<string, string> = { engine: "엔진", hybrid: "하이브리드", creative: "크리에이티브" };

function samePin(a?: DesignPin | null, b?: DesignPin | null) {
  return a?.templateId === b?.templateId && a?.revision === b?.revision && a?.digest === b?.digest;
}

async function documents<T>(path: string, signal: AbortSignal, options?: RequestInit): Promise<T> {
  const response = await fetch("/api/v1/ppt/studio-v2/documents" + path, {
    credentials: "same-origin", cache: "no-store", signal, ...options,
  }).catch(() => { throw new Error("서버에 연결할 수 없습니다. 네트워크 연결을 확인해 주세요."); });
  return (await checked(response)).json().catch(() => { throw new Error("문서 응답을 읽을 수 없습니다."); });
}

function documentPath(ticket: string) {
  return "/" + encodeURIComponent(ticket);
}

function validateDocument(next: SourceResult, ticket?: string, previous?: SourceResult) {
  if (!next.ticket || (ticket && next.ticket !== ticket) || !Object.hasOwn(documentLabels, next.state) ||
      !Array.isArray(next.slides) || !next.slides.length || !next.usage ||
      next.slides.some(s => !Number.isSafeInteger(s.number) || s.number < 1 || !Object.hasOwn(pageLabels, s.state) ||
        (next.state === "ready" && s.state !== "ready")) ||
      new Set(next.slides.map(s => s.number)).size !== next.slides.length ||
      (previous && (next.frame_policy !== previous.frame_policy || next.body_layout !== previous.body_layout ||
        !samePin(next.template_pin, previous.template_pin) || previous.slides.length !== next.slides.length ||
        previous.slides.some((s, i) => s.number !== next.slides[i].number)))) {
    throw new Error("문서 또는 페이지 정보가 일치하지 않습니다. 최근 작업에서 다시 열어 주세요.");
  }
}

function useDocumentList<T>(path: string) {
  const [items, setItems] = useState<T[]>();
  const [failed, setFailed] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function load(open: boolean) {
    request.current?.abort();
    setItems(undefined);
    setFailed(false);
    if (!open) return;
    const controller = new AbortController();
    request.current = controller;
    try {
      const data = await documents<{ documents: T[] }>(path, controller.signal);
      if (!Array.isArray(data.documents)) throw new Error();
      if (!controller.signal.aborted) setItems(data.documents);
    } catch {
      if (!controller.signal.aborted) setFailed(true);
    }
  }

  return { items, failed, load };
}

function RecentDocuments({ disabled, resume }: { disabled: boolean; resume: (ticket: string) => void }) {
  const { items, failed, load } = useDocumentList<Recent>("");
  return <details className={css.recent} onToggle={event => void load(event.currentTarget.open)}>
    <summary>최근 작업 이어보기</summary>
    <div className={css.toolbar}>
      <small>내 계정의 최근 작업</small>
      <button type="button" onClick={() => void load(true)}>새로고침</button>
    </div>
    {failed ? <p role="alert">최근 작업을 불러오지 못했습니다. 다시 로그인하거나 새로고침해 주세요.</p>
      : !items ? <p role="status">목록을 불러오는 중…</p>
      : !items.length ? <p>최근 작업이 없습니다.</p>
      : <div className={css.historyList}>{items.map(item =>
        <button type="button" key={item.ticket} disabled={disabled} onClick={event => {
          event.currentTarget.closest("details")?.removeAttribute("open");
          resume(item.ticket);
        }}>
          <strong>{item.title}{item.edited_page && ` · ${item.edited_page}쪽 수정본`}{item.premium_page && ` · ${item.premium_page}쪽 프리미엄`}</strong>
          <span>{documentLabels[item.state]} · {item.ready}/{item.count}장</span>
          <small>{new Date(item.updated_at).toLocaleString("ko-KR")}</small>
        </button>)}</div>}
  </details>;
}

type BoxList = { page: number; revision: string; items: {
  item_id: string; digest: string; text: string; line_count?: number;
}[] };

function SourceTextEdit({ source, number, disabled, open }: {
  source: SourceResult; number: number; disabled: boolean; open: (next: SourceResult) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef<AbortController | null>(null);
  const [boxes, setBoxes] = useState<BoxList>();
  const premium = source.premium_pages?.includes(number);
  const [changes, setChanges] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState("");
  const [saving, setSaving] = useState(false);
  const edits = boxes?.items.filter(item => changes[item.item_id] !== undefined &&
    changes[item.item_id] !== item.text).map(item => ({
      item_id: item.item_id, expected_digest: item.digest, text: changes[item.item_id],
    })) ?? [];
  const invalid = edits.some(item => !item.text.trim() || item.text !== item.text.trim());
  const tooManyLines = boxes?.items.some(item => item.line_count && changes[item.item_id] !== undefined &&
    changes[item.item_id].split("\n").length > item.line_count);
  useEffect(() => () => request.current?.abort(), []);

  async function load() {
    dialog.current?.showModal();
    setFailure("");
    setBoxes(undefined);
    setChanges({});
    const controller = new AbortController();
    request.current = controller;
    try {
      const data = await documents<BoxList>(documentPath(source.ticket) + "/pages/" + number + "/text", controller.signal);
      if (data.page !== number || !data.revision || !Array.isArray(data.items)) throw new Error("페이지 번호를 확인해 주세요.");
      if (!controller.signal.aborted) setBoxes(data);
    } catch (e) {
      if (!controller.signal.aborted) setFailure(e instanceof Error ? e.message : "문안을 불러오지 못했습니다.");
    }
  }

  async function save() {
    if (!boxes || saving || !edits.length || invalid || tooManyLines) return;
    setFailure("");
    setSaving(true);
    const controller = new AbortController();
    request.current = controller;
    try {
      const next = await documents<SourceResult>(documentPath(source.ticket) + "/edit", controller.signal, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision: boxes.revision, page: number, edits }),
      });
      if (controller.signal.aborted) return;
      validateDocument(next, undefined, source);
      if (source.ticket === next.ticket) throw new Error("새 버전의 저장 상태를 확인해 주세요.");
      dialog.current?.close();
      open(next);
    } catch (e) {
      if (!controller.signal.aborted) setFailure(e instanceof Error ? e.message : "변경 내용을 저장하지 못했습니다.");
    } finally {
      setSaving(false);
    }
  }

  return <>
    <button type="button" disabled={disabled} onClick={() => void load()}><PencilLine />
      {premium ? "배치 유지하고 문구 수정" : "이 페이지 문안 수정"}</button>
    <dialog className={css.textEdit} ref={dialog} aria-label="원본 문안 수정"
      onCancel={e => { if (saving) e.preventDefault(); }} onClose={() => request.current?.abort()}>
      <div className={css.toolbar}>
        <h2>원본 {number}쪽 문안</h2>
        <button disabled={saving} type="button" onClick={() => dialog.current?.close()}><X />닫기</button>
      </div>
      <p>{premium
        ? "재배치된 문구만 수정할 수 있습니다. 기존 글자 크기와 줄 수에 맞춰 주세요. 공간을 넘으면 수정본 적용을 보류하고 이전 버전을 유지합니다."
        : "수정한 페이지만 다시 그립니다. 원본은 최근 작업에 남고 프레임, 표, 차트와 이미지는 고정됩니다."}</p>
      {!boxes && !failure && <p role="status">문안을 불러오는 중…</p>}
      {boxes && !boxes.items.length && <p>이 페이지에 수정 가능한 텍스트 상자가 없습니다.</p>}
      <div className={css.boxList}>
        {boxes?.items.map((item, index) => <label key={item.item_id}>
          <span>{index + 1}{item.line_count ? ` · ${item.line_count}줄` : ""}</span>
          <textarea aria-label={`문안 ${index + 1}`} disabled={saving} value={changes[item.item_id] ?? item.text}
            rows={Math.min(7, Math.max(2, item.text.split("\n").length, Math.ceil(item.text.length / 44)))}
            onChange={e => setChanges({ ...changes, [item.item_id]: e.target.value })} />
        </label>)}
      </div>
      {(failure || invalid) && <p className={css.error} role="alert">{failure || "빈 문안이나 양끝 공백을 제거해 주세요."}</p>}
      {tooManyLines && <p className={css.error} role="alert">표시된 줄 수에 맞게 줄바꿈을 줄여 주세요.</p>}
      <div className={css.toolbar}>
        <span>{edits.length}개 변경 · AI 호출 없음</span>
        <button type="button" className={css.primary} disabled={saving || !edits.length || invalid || tooManyLines}
          onClick={() => void save()}>{saving ? "저장 중…" : "새 버전으로 저장"}</button>
      </div>
    </dialog>
  </>;
}

const ActivePage = memo(function ActivePage({ ticket, number, headline }: { ticket: string; number: number; headline?: string | null }) {
  const [slide, setSlide] = useState<SourceSlide>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    documents<SourceSlide>(documentPath(ticket) + "/pages/" + number + "?preview=true", signal).then(page => {
      if (signal.aborted) return;
      if (page.number !== number || (!page.svg?.trim() && !page.preview_png?.startsWith("iVBOR")) ||
          !Number.isFinite(page.width) || page.width <= 0 || !Number.isFinite(page.height) || page.height <= 0)
        throw new Error("원본 페이지와 미리보기 정보가 일치하지 않습니다.");
      setSlide(page);
    }).catch(e => {
      if (!signal.aborted) setError(e instanceof Error ? e.message : "미리보기를 가져오지 못했습니다.");
    });
    return () => controller.abort();
  }, [ticket, number, attempt]);

  if (error) return <div className={css.error} role="alert">{error}
    <button onClick={() => { setError(""); setAttempt(a => a + 1); }}>미리보기 다시 불러오기</button>
  </div>;
  if (!slide) return <div className={css.emptyPreview} role="status">원본 {number}쪽 미리보기 불러오는 중…</div>;
  const title = slide.headline || headline || `원본 ${number}쪽`;
  const ratio = slide.width / slide.height;
  const image = slide.preview_png
    // eslint-disable-next-line @next/next/no-img-element
    ? <img className={css.slide} alt={title} style={{ aspectRatio: ratio }} src={"data:image/png;base64," + slide.preview_png} />
    : <Slide svg={slide.svg!} ratio={ratio} title={title} />;
  return <>
    <div className={css.toolbar}>
      <strong>원본 {number}쪽 · {routeLabels[slide.route] ?? slide.route} {(slide.headline || headline) && " · " + (slide.headline || headline)}</strong>
      <button onClick={() => dialog.current?.showModal()}><Maximize2 />확대</button>
    </div>
    <div className={css.stage}>{image}</div>
    <dialog className={css.zoom} ref={dialog} aria-label="슬라이드 확대">
      <div className={css.toolbar}><strong>원본 {number}쪽</strong>
        <button onClick={() => dialog.current?.close()}><X />닫기</button>
      </div>
      {image}
    </dialog>
  </>;
});

type Review = {
  status: "local" | "reserved" | "completed" | "unavailable" | "invalid_response" | "unverified";
  metrics: { text_elements: number; min_font_px: number | null; low_contrast: number };
  usage: Usage; reused?: boolean;
  issues: { code: string; message: string; suggestion: string; origin: string }[];
  limitations: string[];
};

function PageReview({ ticket, number }: { ticket: string; number: number }) {
  const [review, setReview] = useState<Review>();
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState("");
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  async function inspect(ai: boolean) {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setWaiting(true);
    setError("");
    try {
      const detail = await documents<Review>(documentPath(ticket) + "/pages/" + number + "/review",
        controller.signal, { method: ai ? "POST" : "GET" });
      if (!controller.signal.aborted) setReview(detail);
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "검수 결과를 가져오지 못했습니다.");
    } finally {
      if (!controller.signal.aborted) setWaiting(false);
      active.current = null;
    }
  }
  return <details className={css.usage} onToggle={event => {
    if (event.currentTarget.open && !review && !error) void inspect(false);
  }}>
    <summary>원본 {number}쪽 배치 검사 및 AI 검수</summary>
    {waiting && <p role="status">이 페이지의 배치를 확인하고 있습니다.</p>}
    {error && <p className={css.error} role="alert">{error}</p>}
    {review && <>
      <p>텍스트 {review.metrics.text_elements}개 · 최소 {review.metrics.min_font_px ?? "—"}px · 낮은 대비 {review.metrics.low_contrast}개</p>
      {review.issues.map((issue, i) => <p key={i}><strong>{issue.origin === "ai" ? "AI" : "자동 검사"}</strong> {issue.message} {issue.suggestion}</p>)}
      {review.limitations.map((text, i) => <p key={i}>{text}</p>)}
      {review.status === "reserved" && <p>검수를 접수했습니다. 중복 호출을 막기 위해 새 요청은 보내지 않습니다.</p>}
      {(review.status === "reserved" || error) && <button disabled={waiting} onClick={() => void inspect(false)}>저장된 결과 확인</button>}
      {review.status === "local" && !error && <>
        <p>이 페이지에서 최대 64개 텍스트의 위치와 크기, 글자 수만 전송합니다. AI 사용량이 발생하며 원문과 디자인은 유지됩니다.</p>
        <button type="button" disabled={waiting} onClick={() => void inspect(true)}>이 페이지만 AI 검수</button>
      </>}
      {review.status === "completed" && <p>AI 검수 완료 · {review.reused ? "저장된 결과" : "새 결과"} · 입력 {review.usage.input_tokens ?? "—"} · 출력 {review.usage.output_tokens ?? "—"} 토큰</p>}
      {review.status === "invalid_response" && <p>AI 응답 형식을 확인할 수 없어 자동 검사만 표시합니다.</p>}
    </>}
  </details>;
}

type PriorDeck = {
  id: string; title: string | null; count: number; updated_at: string;
  driver: "svg-v1"; template_name: string; pin: DesignPin;
};

function PriorPresentations({ source }: { source: SourceResult }) {
  const { items, failed, load } = useDocumentList<PriorDeck>(documentPath(source.ticket) + "/prior-presentations");
  return <details className={css.prior} onToggle={event => void load(event.currentTarget.open)}>
    <summary>같은 원본으로 만든 V1 문서 찾기</summary>
    {failed ? <p role="alert">이전 문서를 확인할 수 없습니다. <button type="button" onClick={() => void load(true)}>다시 조회</button></p>
      : !items ? <p role="status">이전 문서를 찾는 중…</p>
      : !items.length ? <p>이 원본의 최근 문서에서 등록본을 확인할 수 있는 V1 문서를 찾지 못했습니다.</p>
      : <>
        <p>같은 PPTX에서 시작한 최근 20건 중 등록본을 확인한 문서입니다. 페이지 범위와 편집 내용은 다를 수 있습니다.
          V1 편집기에서 저장하면 해당 문서에 반영됩니다.</p>
        <ul>{items.map(deck => {
          return <li key={deck.id}>
            <strong>{deck.title || "제목 없는 문서"} · {deck.count}장</strong>
            <small>{deck.template_name} · v{deck.pin.revision} · {samePin(source.template_pin, deck.pin)
              ? "현재 결과와 같은 등록본" : "현재 결과와 다른 등록본"} · {new Date(deck.updated_at).toLocaleDateString("ko-KR")}</small>
            <div className={css.toolbar}>
              <a href={`/presentation?id=${encodeURIComponent(deck.id)}&driver=${encodeURIComponent(deck.driver)}`}
                target="_blank" rel="noopener noreferrer" aria-label={`${deck.title || "이 문서"} V1 편집기에서 열기 (새 탭)`}>V1 편집기 열기 ↗</a>
            </div>
          </li>;
        })}</ul>
      </>}
  </details>;
}

function SourceWorkspace() {
  const [designs, setDesigns] = useState<SourceDesign[]>([]);
  const [result, setResult] = useState<SourceResult>();
  const [active, setActive] = useState<number>();
  const [error, setError] = useState("");
  const [syncError, setSyncError] = useState("");
  const [pending, setPending] = useState<"resume" | "balance">();
  const request = useRef<AbortController | null>(null);
  const polling = useRef<AbortController | null>(null);
  const { saving, setExportStatus, button, notice } = useTicketExport(
    !pending && result?.state === "ready" ? result.ticket : undefined, setError);
  const busy = !!pending || saving;
  const running = result?.state === "queued" || result?.state === "running";
  const current = result?.slides.find(s => s.number === active) ??
    result?.slides.find(s => s.state === "ready") ?? result?.slides[0];
  const usage = result?.usage;
  const ready = result?.slides.filter(s => s.state === "ready").length ?? 0;
  const failed = result?.slides.filter(s => s.state === "failed").length ?? 0;
  const applied = ready > 0 && result?.variant && Object.hasOwn(appliedDirections, result.variant)
    ? appliedDirections[result.variant] : null;
  const pageRole = current?.state === "ready" && current.role && Object.hasOwn(roleLabels, current.role)
    ? roleLabels[current.role] : null;
  const usedPin = result?.template_pin;
  const usedDesign = usedPin && designs.find(item => samePin(item.pin, usedPin));

  useEffect(() => () => request.current?.abort(), []);

  useEffect(() => {
    const controller = new AbortController();
    async function loadDesigns() {
      try {
        const response = await fetch("/api/v1/ppt/svg-templates/v1", {
          credentials: "same-origin", cache: "no-store", signal: controller.signal,
        });
        if (!response.ok) throw new Error();
        const { templates } = await response.json();
        if (!controller.signal.aborted) setDesigns(templates.filter((t: SourceDesign) =>
          t.pin?.templateId && !t.pin.templateId.startsWith("builtin:") && t.supportedModes.includes("free-design")));
      } catch {
        if (!controller.signal.aborted) setDesigns([]);
      }
    }
    void loadDesigns();
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!result || !running || pending) return;
    const controller = new AbortController();
    polling.current = controller;
    const { signal } = controller;
    let timer: number;
    async function refresh(previous: SourceResult) {
      if (signal.aborted) return;
      try {
        const next = await documents<SourceResult>(documentPath(previous.ticket), signal);
        if (signal.aborted) return;
        validateDocument(next, previous.ticket, previous);
        setSyncError("");
        setActive(number => number ?? next.slides.find(s => s.state === "ready")?.number);
        setResult(next);
      } catch (e) {
        if (signal.aborted) return;
        setSyncError((e instanceof Error ? e.message : "진행 상황을 가져오지 못했습니다.") + " 잠시 후 다시 확인합니다.");
        timer = window.setTimeout(() => void refresh(previous), 5000);
      }
    }
    timer = window.setTimeout(() => void refresh(result), 2000);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [result, running, pending]);

  async function openDocument(action: "resume" | "balance", ticket?: string) {
    if (!ticket || busy || request.current) return;
    let options: RequestInit | undefined;
    let path = documentPath(ticket);
    if (action === "balance") {
      if (!current?.premium_balance_available || result?.state !== "ready" || result.ticket !== ticket) return;
      path += "/pages/" + current.number + "/balance";
      options = { method: "POST" };
    }

    polling.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setPending(action);
    setError("");
    setSyncError("");
    setExportStatus("idle");
    try {
      const next = await documents<SourceResult>(path, controller.signal, options);
      if (controller.signal.aborted) return;
      const child = action === "balance";
      validateDocument(next, child ? undefined : ticket, child ? result : undefined);
      if (action === "balance" && (!current || next.ticket === ticket || next.edited_page !== current.number ||
          next.parent_ticket !== ticket || !next.premium_pages?.includes(current.number)))
        throw new Error("여백을 조정한 버전과 원본 페이지가 일치하지 않습니다.");
      if (child || (action === "resume" && ticket === result?.parent_ticket &&
          current && next.slides.some(slide => slide.number === current.number))) setActive(current?.number);
      else setActive(next.premium_page ?? next.edited_page ?? next.slides.find(s => s.state === "ready")?.number);
      setResult(next);
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "문서 요청을 처리하지 못했습니다.");
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setPending(undefined);
    }
  }

  return <div className={css.source}>
    <aside className={css.history}>
      <button type="button" className={css.primary} disabled={busy} onClick={() => window.location.assign("/upload")}>V1에서 새로 만들기</button>
      <RecentDocuments disabled={busy} resume={ticket => void openDocument("resume", ticket)} />
    </aside>
    <section className={css.preview} aria-label="생성 결과">
      <div className={css.toolbar}>
        <h2>미리보기 {!pending && result && current && <small>{result.slides.indexOf(current)+1} / {result.slides.length}</small>}</h2>
        {button}
      </div>
      {error && <div className={css.error} role="alert">{error}</div>}
      {pending ? <div className={css.emptyPreview} role="status">
        <strong>{pending === "balance" ? "문구와 도형의 여백을 조정하고 있습니다" : "문서를 불러오고 있습니다"}</strong>
        <progress aria-label="요청 처리 중" />
      </div> : result && current ? <>
        <div className={css.progress}>
          <div>
            <strong>{result.title}{result.edited_page && ` · ${result.edited_page}쪽 수정본`}{result.premium_page && ` · ${result.premium_page}쪽 ${result.premium_strategy === "reflow" ? "본문 재구성" : "벡터 디자인"}`}</strong>
            {result.parent_ticket && <button type="button" disabled={busy}
              onClick={() => void openDocument("resume", result.parent_ticket ?? undefined)}>이전 버전 열기</button>}
            <span role="status">{documentLabels[result.state]} · 완료 {ready}/{result.slides.length}장{failed > 0 && ` · 실패 ${failed}장`}</span>
          </div>
          <progress value={ready} max={result.slides.length} aria-label="생성 완료 페이지" />
          <small>적용 디자인 · {usedPin ? `${usedDesign?.name || usedPin.templateId} · v${usedPin.revision}` : "Studio 기본"}</small>
          {result.frame_policy === "registered" && <small>프레임 적용 · {result.body_layout ? layoutNames[result.body_layout] : "이전 방식"}</small>}
          {result.frame_colors && <small>표와 구성 요소의 색상 정보가 없어 승인된 프레임의 제목색과 강조색을 적용했습니다.</small>}
          {result.supplemental_fonts && <small>등록 글꼴에 없는 문자는 보조 글꼴로 표시합니다. 원문은 그대로 유지됩니다.</small>}
          <PriorPresentations key={result.ticket} source={result} />
          {(applied || pageRole) && <p className={css.appliedDirection} aria-live="polite">
            {applied && <span>적용 방향 · {applied}</span>}
            {pageRole && <span>원본 {current.number}쪽 · {pageRole}</span>}
          </p>}
          {result.state === "ready" && current.premium_balance_available && <div className={css.toolbar}>
            <button type="button" disabled={busy} onClick={() => void openDocument("balance", result.ticket)}>
              여백을 정리한 새 버전 만들기
            </button>
            <small>관련 문구와 도형을 함께 조정합니다. AI 호출 없음</small>
          </div>}
          {result.state === "ready" && (!result.premium_pages?.includes(current.number) || current.premium_editable) && <SourceTextEdit key={result.ticket + ":" + current.number}
            source={result} number={current.number} disabled={busy} open={next => {
              setExportStatus("idle");
              setActive(current.number);
              setError("");
              setSyncError("");
              setResult(next);
            }} />}
          {result.premium_pages?.includes(current.number) && !current.premium_editable &&
            <p>이 페이지의 구성은 고정되어 있습니다. 문안은 이전 버전에서 수정하세요.</p>}
          {result.premium_page && result.state === "partial" && <p>프리미엄 적용을 보류했습니다. 최근 작업에서 이전 버전을 열 수 있습니다.</p>}
          {running && <p>완료된 페이지부터 볼 수 있습니다. 나중에 최근 작업에서 다시 열 수 있습니다.</p>}
          {syncError && <p className={css.error} role="alert">{syncError}</p>}
        </div>
        <div className={css.strip} role="group" aria-label="슬라이드 선택">
          {result.slides.map(slide => <button key={slide.number} aria-pressed={current.number === slide.number}
            data-state={slide.state} onClick={() => setActive(slide.number)}>
            원본 {slide.number}쪽 <span>{pageLabels[slide.state]}</span>
          </button>)}
        </div>
        {current.state === "ready" ?
          <>
            <ActivePage key={result.ticket + ":" + current.number} ticket={result.ticket} number={current.number} headline={current.headline} />
            {result.state === "ready" && <PageReview key={result.ticket + ":" + current.number} ticket={result.ticket} number={current.number} />}
          </>
          : <div className={css.emptyPreview} role="status">
            <Layers aria-hidden="true" />
            <strong>원본 {current.number}쪽 · {pageLabels[current.state]}</strong>
            {current.state === "failed" ? <p className={css.error}>{current.error || "이 페이지를 만들지 못했습니다."}</p>
              : <p>완료되면 미리보기가 표시됩니다.</p>}
          </div>}
      </> : <div className={css.emptyPreview}>
        <Layers aria-hidden="true" />
        <strong>최근 작업에서 열 문서를 선택하세요</strong>
        <p>기존 V2 문서를 확인하고 편집하거나 내보낼 수 있습니다.</p>
      </div>}
      {notice}
      {!pending && usage && <details open className={css.usage}>
        <summary>생성 사용량 · 전체 {result?.slides.length}장</summary>
        <div><span>모델 {usage.model ?? "—"}</span><span>호출 {usage.calls}회</span>
          <span>입력 {usage.input_tokens ?? "—"} 토큰</span><span>출력 {usage.output_tokens ?? "—"} 토큰</span>
          <span>{usage.elapsed_ms} ms</span></div>
      </details>}
    </section>
  </div>;
}

export default function StudioHistory() {
  return <main className={css.studio}>
    <header className={css.header}>
      <div className={css.brand}><span><Layers /></span>DevAX Slides <small>V2 작업 기록</small></div>
    </header>
    <SourceWorkspace />
  </main>;
}
