"use client";

import { memo, useEffect, useRef, useState } from "react";
import { ArrowDownToLine, ChartLine, FileUp, PencilLine, Maximize2, Layers, ListOrdered, Plus, Table2, Trash2, Undo2, X } from "lucide-react";
import css from "./studio.module.css";

type Mode = "engine" | "hybrid" | "creative";
type Kind = "trend" | "table" | "steps";
type Page = {
  id: string; title: string; message: string; message_binding?: "last_vs_target" | null; kind: Kind;
  labels: string[]; values: number[]; unit: string; target: number | null;
  columns: string[]; rows: string[][]; steps: string[]; emphasis_column?: number | null;
  layout: string | null; locked: boolean;
};
type Draft = Omit<Page, "values" | "target"> & { values: string[]; target: string };
type Usage = { model: string | null; calls: number; input_tokens: number | null; output_tokens: number | null; elapsed_ms: number };
type Result = {
  slides: { page: Page; svg: string; selected: string; candidates: { id: string; score: number; reason: string; svg: string }[] }[];
  ticket: string; usage: Usage;
};
type RenderRequest = { pages: Draft[]; mode: Mode; explicit: boolean; previousTicket?: string };

const kinds = { trend: "추세 차트", table: "표", steps: "단계" };
const icons = { trend: ChartLine, table: Table2, steps: ListOrdered };
const modes = { engine: "Engine", hybrid: "Hybrid", creative: "Creative" };
const empty = { labels: [], values: [], unit: "", target: "", columns: [], rows: [], steps: [], layout: null, locked: false };
const example: Draft[] = [
  { ...empty, id: "s1", title: "1분기 고객 유지율", message: "3월 실적 97% · 목표 대비 +1%p", message_binding: "last_vs_target", kind: "trend",
    labels: ["1월", "2월", "3월"], values: ["91", "94", "97"], unit: "%", target: "96" },
  { ...empty, id: "s2", title: "권역별 상담 현황", message: "상담 86건 중 수도권이 42건으로 가장 많았습니다.", kind: "table",
    emphasis_column: 1, columns: ["권역", "상담", "완료", "진행 중"], rows: [["수도권", "42", "39", "3"], ["중부권", "26", "24", "2"], ["남부권", "18", "17", "1"]] },
  { ...empty, id: "s3", title: "다음 분기 실행 계획", message: "이탈 징후를 조기에 파악하고 상담 후 변화를 추적합니다.", kind: "steps",
    steps: ["이탈 위험 고객 선별", "맞춤 상담 진행", "유지율 변화 점검"] },
];

function asDraft({ page, selected }: Result["slides"][number]): Draft {
  return { ...page, values: page.values.map(String), target: page.target?.toString() ?? "", layout: selected };
}

function asPage(d: Draft): Page {
  function numeric(value: string) {
    if (!value.trim() || !Number.isFinite(Number(value))) throw new Error("차트 수치와 목표에 숫자를 입력하세요.");
    return Number(value);
  }
  return { ...d, values: d.values.map(numeric), target: d.target.trim() ? numeric(d.target) : null };
}

async function post(action: "render" | "export", body: object, signal?: AbortSignal) {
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

function replace<T>(items: T[], i: number, item: T) {
  return items.map((value, index) => index === i ? item : value);
}

function DataEditor({ page: p, edit }: { page: Draft; edit: (change: Partial<Draft>) => void }) {
  const remove = (name: string, disabled: boolean, onClick: () => void) =>
    <button aria-label={name + " 삭제"} disabled={disabled} onClick={onClick}><X size={15} /></button>;
  if (p.kind === "trend") return <>
    <div className={css.row}>
      <label>단위<input value={p.unit} onChange={e => edit({ unit: e.target.value })} /></label>
      <label>목표선<input inputMode="decimal" placeholder="없음" value={p.target} onChange={e => edit({ target: e.target.value })} /></label>
    </div>
    {p.labels.map((label, i) => <div key={i} className={css.row}>
      <input aria-label={`항목 ${i+1}`} placeholder="항목" value={label} onChange={e => edit({ labels: replace(p.labels, i, e.target.value) })} />
      <input aria-label={`수치 ${i+1}`} inputMode="decimal" placeholder="수치" value={p.values[i]} onChange={e => edit({ values: replace(p.values, i, e.target.value) })} />
      {remove(`항목 ${i+1}`, p.labels.length <= 2, () => edit({ labels: p.labels.filter((_, j) => j !== i), values: p.values.filter((_, j) => j !== i) }))}
    </div>)}
    <button onClick={() => edit({ labels: [...p.labels, "새 항목"], values: [...p.values, "0"] })}><Plus />항목 추가</button>
  </>;
  if (p.kind === "steps") return <>
    {p.steps.map((step, i) => <div className={css.row} key={i}>
      <strong>{i+1}</strong><input aria-label={`단계 ${i+1}`} value={step} onChange={e => edit({ steps: replace(p.steps, i, e.target.value) })} />
      {remove(`단계 ${i+1}`, p.steps.length <= 2, () => edit({ steps: p.steps.filter((_, j) => j !== i) }))}
    </div>)}
    <button onClick={() => edit({ steps: [...p.steps, "새 단계"] })}><Plus />단계 추가</button>
  </>;
  return <>
    <div className={css.grid}>
      {[p.columns, ...p.rows].map((row, i) => <div key={i} className={css.row}>
        {row.map((cell, j) => <input key={j} aria-label={`${i ? i+"행" : "제목"} ${j+1}열`} value={cell}
          onChange={e => {
            const next = replace(row, j, e.target.value);
            edit(i ? { rows: replace(p.rows, i-1, next) } : { columns: next });
          }} />)}
        {i > 0 && remove(i+"행", p.rows.length <= 1, () => edit({ rows: p.rows.filter((_, r) => r !== i-1) }))}
      </div>)}
    </div>
    <div className={css.row}>
      <button onClick={() => edit({ rows: [...p.rows, p.columns.map(() => "")] })}>+ 행</button>
      <button onClick={() => edit({ columns: [...p.columns, "새 열"], rows: p.rows.map(row => [...row, ""]) })}>+ 열</button>
      <button disabled={p.columns.length <= 2} onClick={() => edit({ emphasis_column: p.emphasis_column === p.columns.length-1 ? null : p.emphasis_column, columns: p.columns.slice(0,-1), rows: p.rows.map(row => row.slice(0,-1)) })}>끝 열 삭제</button>
    </div>
  </>;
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
function canUseFrame(item?: SourceDesign) {
  return item?.kind === "framed" && item.registrationState === "ready" && item.fontState === "ready";
}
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

function parseSelection(value: string) {
  const input = value.trim();
  if (!input || input === "전체") return { text: "", count: 0, ranges: [] };
  const ranges: { start: number; end: number }[] = [];
  let count = 0;
  for (const part of input.split(",")) {
    const match = /^(\d+)(?:\s*-\s*(\d+))?$/.exec(part.trim());
    if (!match) return "페이지 번호는 쉼표로 구분하고 범위는 하이픈으로 연결하세요.";
    const start = Number(match[1]);
    const end = Number(match[2] ?? match[1]);
    if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 1 || end < start)
      return "양의 정수를 입력하고 범위는 작은 번호부터 적어 주세요.";
    ranges.push({ start, end });
    count += end - start + 1;
  }
  const ordered = [...ranges].sort((a, b) => a.start - b.start);
  if (ordered.some(({ start }, i) => i > 0 && start <= ordered[i - 1].end))
    return "같은 페이지가 두 번 선택되었습니다.";
  return { text: input.replace(/\s/g, ""), count, ranges };
}

function matchesSelection(slides: PageInfo[], pages: Exclude<ReturnType<typeof parseSelection>, string>) {
  if (!pages.count) return slides.every((slide, i) => slide.number === i + 1);
  if (slides.length !== pages.count) return false;
  let range = 0;
  let expected = pages.ranges[0].start;
  return slides.every(slide => {
    if (slide.number !== expected) return false;
    if (expected === pages.ranges[range].end && range + 1 < pages.ranges.length) {
      range++;
      expected = pages.ranges[range].start;
    } else expected++;
    return true;
  });
}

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

function PriorPresentations({ source, designs, disabled, select }: {
  source: SourceResult; designs: SourceDesign[]; disabled: boolean; select: (id: string) => void;
}) {
  const { items, failed, load } = useDocumentList<PriorDeck>(documentPath(source.ticket) + "/prior-presentations");
  return <details className={css.prior} onToggle={event => void load(event.currentTarget.open)}>
    <summary>같은 원본으로 만든 V1 문서 찾기</summary>
    {failed ? <p role="alert">이전 문서를 확인할 수 없습니다. <button type="button" onClick={() => void load(true)}>다시 조회</button></p>
      : !items ? <p role="status">이전 문서를 찾는 중…</p>
      : !items.length ? <p>이 원본의 최근 문서에서 등록본을 확인할 수 있는 V1 문서를 찾지 못했습니다.</p>
      : <>
        <p>같은 PPTX에서 시작한 최근 20건 중 등록본을 확인한 문서입니다. 페이지 범위와 편집 내용은 다를 수 있습니다.
          V1 편집기에서 저장하면 해당 문서에 반영됩니다. 새 작업에는 템플릿만 선택되며 본문은 V2가 배치합니다.</p>
        <ul>{items.map(deck => {
          const candidate = designs.find(d => d.pin.templateId === deck.pin.templateId);
          const available = samePin(candidate?.pin, deck.pin) && canUseFrame(candidate);
          return <li key={deck.id}>
            <strong>{deck.title || "제목 없는 문서"} · {deck.count}장</strong>
            <small>{deck.template_name} · v{deck.pin.revision} · {samePin(source.template_pin, deck.pin)
              ? "현재 결과와 같은 등록본" : "현재 결과와 다른 등록본"} · {new Date(deck.updated_at).toLocaleDateString("ko-KR")}</small>
            <div className={css.toolbar}>
              <a href={`/presentation?id=${encodeURIComponent(deck.id)}&driver=${encodeURIComponent(deck.driver)}`}
                target="_blank" rel="noopener noreferrer" aria-label={`${deck.title || "이 문서"} V1 편집기에서 열기 (새 탭)`}>V1 편집기 열기 ↗</a>
              {available ? <button type="button" disabled={disabled}
                onClick={() => select(deck.pin.templateId)}>새 작업에 이 템플릿 선택</button>
                : <small>현재 목록에서 이 등록본을 사용할 수 없습니다.</small>}
            </div>
          </li>;
        })}</ul>
      </>}
  </details>;
}

function SourceWorkspace() {
  const [file, setFile] = useState<File>();
  const [selection, setSelection] = useState("");
  const [brand, setBrand] = useState("");
  const [designs, setDesigns] = useState<SourceDesign[]>([]);
  const [designId, setDesignId] = useState("");
  const [catalogError, setCatalogError] = useState(false);
  const design = designs.find(item => item.pin.templateId === designId);
  const pin = design?.pin;
  const [variant, setVariant] = useState<Variant>("editorial");
  const [layout, setLayout] = useState<BodyLayout | "style">("style");
  const designSelect = useRef<HTMLSelectElement>(null);
  function selectDesign(id: string, body: BodyLayout = "adaptive-v2") {
    setDesignId(id);
    setLayout(canUseFrame(designs.find(item => item.pin.templateId === id)) ? body : "style");
  }
  const framed = !!pin && layout !== "style";
  const [mode, setMode] = useState<"auto" | "engine">("engine");
  const [result, setResult] = useState<SourceResult>();
  const [active, setActive] = useState<number>();
  const [error, setError] = useState("");
  const [syncError, setSyncError] = useState("");
  const [pending, setPending] = useState<"create" | "resume" | "retry" | "premium" | "balance">();
  const [premiumStrategy, setPremiumStrategy] = useState<"reflow" | "vectors">("reflow");
  const request = useRef<AbortController | null>(null);
  const polling = useRef<AbortController | null>(null);
  const { saving, setExportStatus, button, notice } = useTicketExport(
    !pending && result?.state === "ready" ? result.ticket : undefined, setError);
  const pages = parseSelection(selection);
  const invalidFile = file && (!/\.pptx$/i.test(file.name) || !file.size);
  const busy = !!pending || saving;
  const invalid = !file || !!invalidFile || typeof pages === "string" || (!!designId && !pin);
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
        if (!controller.signal.aborted) setCatalogError(true);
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

  async function openDocument(action: "create" | "resume" | "retry" | "premium" | "balance", ticket?: string) {
    if (busy || request.current) return;
    let options: RequestInit | undefined;
    let path = ticket ? documentPath(ticket) : "";
    if (action === "create") {
      if (invalid || !file || typeof pages === "string") return;
      const data = new FormData();
      data.append("file", file);
      data.append("pages", pages.text);
      data.append("brand", brand.trim());
      if (pin) data.append("template_pin", JSON.stringify(pin));
      data.append("mode", mode);
      data.append("variant", framed ? "template" : variant);
      if (framed) {
        data.append("frame_policy", "registered");
        data.append("body_layout", layout);
      }
      options = { method: "POST", body: data };
    } else if (!ticket) return;
    else if (action === "balance") {
      if (!current?.premium_balance_available || result?.state !== "ready" || result.ticket !== ticket) return;
      path += "/pages/" + current.number + "/balance";
      options = { method: "POST" };
    } else if (action === "premium") {
      if (!current || result?.state !== "ready" || result.ticket !== ticket) return;
      path += "/pages/" + current.number + "/premium?strategy=" + premiumStrategy;
      options = { method: "POST" };
    } else if (action === "retry") {
      if (!result || running || (!failed && result.state !== "failed") || result.ticket !== ticket) return;
      path += "/retry";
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
      const child = action === "premium" || action === "balance";
      validateDocument(next, child ? undefined : ticket,
        action === "retry" || child ? result : undefined);
      if (action === "balance" && (!current || next.ticket === ticket || next.edited_page !== current.number ||
          next.parent_ticket !== ticket || !next.premium_pages?.includes(current.number)))
        throw new Error("여백을 조정한 버전과 원본 페이지가 일치하지 않습니다.");
      if (action === "premium" && (next.ticket === ticket || next.premium_page !== current?.number ||
          next.premium_strategy !== premiumStrategy || next.parent_ticket !== ticket))
        throw new Error("선택한 페이지의 새 버전을 확인하지 못했습니다.");
      if (action === "create") {
        if (!samePin(next.template_pin, pin)) throw new Error("선택한 디자인 버전과 결과가 일치하지 않습니다.");
        if (framed && (next.frame_policy !== "registered" || next.body_layout !== layout))
          throw new Error("선택한 프레임과 본문 배치가 결과에 반영되지 않았습니다.");
        if (typeof pages === "string" || !matchesSelection(next.slides, pages))
          throw new Error("선택한 페이지와 결과가 일치하지 않습니다.");
      }
      if (child || (action === "resume" && ticket === result?.parent_ticket &&
          current && next.slides.some(slide => slide.number === current.number))) setActive(current?.number);
      else if (action !== "retry") setActive(next.premium_page ?? next.edited_page ?? next.slides.find(s => s.state === "ready")?.number);
      setResult(next);
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "문서 요청을 처리하지 못했습니다.");
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setPending(undefined);
    }
  }

  return <div className={css.source}>
    <form onSubmit={event => { event.preventDefault(); void openDocument("create"); }}>
      <RecentDocuments disabled={busy} resume={ticket => void openDocument("resume", ticket)} />
      <fieldset disabled={busy} className={css.settings}>
        <legend>새 PPTX 만들기</legend>
        <label className={css.upload}>
          <FileUp aria-hidden="true" />
          <strong>{file?.name || "PPTX 파일 선택"}</strong>
          <span>{file ? "다른 파일 선택" : "컴퓨터에서 불러오기"}</span>
          <input type="file" aria-label="원본 PPTX 파일" accept=".pptx" required
            onChange={event => setFile(event.target.files?.[0])} />
        </label>
        {invalidFile && <p role="alert" className={css.warning}>내용이 있는 .pptx 파일을 선택하세요.</p>}
        <label htmlFor="source-pages">가져올 페이지</label>
        <input id="source-pages" value={selection} placeholder="전체 또는 1, 3-5"
          aria-describedby="page-hint" aria-invalid={!!selection && typeof pages === "string"}
          onChange={event => setSelection(event.target.value)} />
        <p id="page-hint" className={selection && typeof pages === "string" ? css.warning : undefined}>
          {typeof pages === "string" ? pages : pages.count ? `입력 순서대로 ${pages.count}장 생성` : "비워 두거나 ‘전체’를 입력하면 모든 페이지를 만듭니다."}
        </p>
        <label htmlFor="source-design">템플릿</label>
        <select id="source-design" ref={designSelect} value={designId} onChange={event => selectDesign(event.target.value)}>
          <option value="">Studio 기본</option>
          {designs.map(({ name, pin: item }) =>
            <option key={item.templateId} value={item.templateId}>{name} · v{item.revision}</option>)}
        </select>
        {catalogError && <small role="status">등록 디자인 목록을 불러오지 못했습니다.</small>}
        {pin && <>
          <label htmlFor="source-layout">적용 범위</label>
          <select id="source-layout" aria-describedby="source-layout-hint" value={layout} onChange={event => setLayout(event.target.value as BodyLayout | "style")}>
            {canUseFrame(design) &&
              <optgroup label="등록 프레임과 글꼴 포함">{Object.entries(layoutNames).map(([value, name]) =>
                <option key={value} value={value}>{name}</option>)}</optgroup>}
            <option value="style">스타일만 적용</option>
          </select>
          <p id="source-layout-hint" aria-live="polite">
            {layout === "guided-v1"
              ? "등록된 프레임과 글꼴을 유지하면서 핵심 문장과 설명을 구분합니다. 확인된 본문 예시가 없으면 원본의 제목 구조와 글자 크기를 따릅니다."
              : layout === "adaptive-v7"
              ? "v6의 표지와 본문 강조를 유지하고, 공간이 충분한 도넛 차트에서 각 항목과 비율을 한 줄에 표시합니다."
              : layout === "adaptive-v6"
              ? "등록된 표지와 본문 색을 바탕으로 제목, 핵심 수치와 단계 구분을 강조합니다. 섹션 전용 프레임이 없을 때만 공용 본문 프레임을 사용합니다. 등록된 고정 문구는 유지됩니다."
              : layout === "adaptive-v5"
              ? "v5를 선택하면 v4와 같이 섹션 전용 프레임이 없을 때만 공용 본문 프레임 사용을 승인합니다. 밀집된 표가 페이지 대부분을 차지하면 가능한 경우 핵심 요약 문구와 하단 로고를 재배치해 표 여백을 확보합니다. 페이지 구성에 따라 여백이 그대로일 수 있습니다."
              : layout === "adaptive-v4"
                ? "v4는 v3의 표 구분선·배경 맞춤을 유지하며 표지와 목차에는 등록된 전용 프레임을 적용합니다. v4를 직접 선택하면 섹션 전용 프레임이 없을 때만 공용 본문 프레임 사용을 승인합니다. v4로 자동 전환되지 않습니다."
                : framed
                  ? "등록된 로고와 표어 등 고정 문구가 그대로 남습니다. 새 주제와 맞지 않으면 ‘스타일만 적용’을 선택하세요. 원본 크기와 페이지 유형에 따라 프레임 적용이 제한됩니다."
                  : "등록된 머리글과 바닥글을 가져오지 않고 제목, 표와 강조 색상에 스타일을 적용합니다."}
          </p>
        </>}
        {!framed && <>
        <label htmlFor="source-variant">디자인 방향</label>
        <select id="source-variant" name="variant" value={variant} aria-describedby="variant-hint"
          onChange={event => setVariant(event.target.value as Variant)}>
          {Object.entries(directions).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        <p id="variant-hint" className={css.variantHint} aria-live="polite">
          {variant === "preserve" ? "원본 제목과 요소의 비율을 우선하며 배치는 달라질 수 있습니다."
            : variant === "template" ? "선택한 템플릿이나 Studio 기본 스타일의 여백과 정렬 기준을 따릅니다."
            : mode === "auto" ? "표와 차트를 강조하고, 원문에 근거가 있으면 AI가 핵심 제목을 제안할 수 있습니다."
            : "원본 제목을 유지하고 표와 차트가 돋보이도록 배치합니다."}
        </p>
        </>}
        <label htmlFor="source-brand">브랜드 <span>선택 사항</span></label>
        <input id="source-brand" maxLength={48} value={brand} placeholder="브랜드 이름"
          aria-describedby={framed ? "source-brand-hint" : undefined} onChange={event => setBrand(event.target.value)} />
        {framed && <p id="source-brand-hint">
          비워 두면 등록된 로고와 문구를 그대로 사용합니다. 입력한 브랜드는 각 프레임의 고정 문구와 정확히 일치해야 하며 기존 문구를 덮어쓰지 않습니다.
        </p>}
        <fieldset className={css.choice}>
          <legend>생성 방식</legend>
          <label><input type="radio" name="source-mode" checked={mode === "engine"} onChange={() => setMode("engine")} />빠른 생성</label>
          <label><input type="radio" name="source-mode" checked={mode === "auto"} onChange={() => setMode("auto")} />AI 자동</label>
        </fieldset>
        <p>{mode === "auto" ? "페이지에 따라 AI 모델에 자료를 전송할 수 있으며 비용이 발생할 수 있습니다." : "AI 모델을 호출하지 않고 엔진으로만 만듭니다."}</p>
        <button className={css.primary} type="submit" disabled={invalid}>
          {pending === "create" ? "파일 전송 중…" : (typeof pages === "string" ? "슬라이드" : pages.count ? pages.count + "장" : "전체 페이지") + " 생성"}
        </button>
      </fieldset>
    </form>
    <section className={css.preview} aria-label="생성 결과">
      <div className={css.toolbar}>
        <h2>미리보기 {!pending && result && current && <small>{result.slides.indexOf(current)+1} / {result.slides.length}</small>}</h2>
        {button}
      </div>
      {error && <div className={css.error} role="alert">{error}</div>}
      {pending ? <div className={css.emptyPreview} role="status">
          <strong>{pending === "balance" ? "문구와 도형의 여백을 조정하고 있습니다" : pending === "premium" ? "선택한 페이지의 새 디자인을 요청하고 있습니다" : pending === "create" ? "원본 파일을 보내고 있습니다" : pending === "retry" ? "실패한 페이지만 다시 요청하고 있습니다" : "작업을 불러오고 있습니다"}</strong>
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
          <PriorPresentations key={result.ticket} source={result} designs={designs} disabled={busy}
            select={id => {
              selectDesign(id, layout === "style" ? result.body_layout ?? "adaptive-v2" : layout);
              designSelect.current?.focus();
            }} />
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
          {result.state === "ready" && (result.body_layout === "adaptive-v2" || result.body_layout === "adaptive-v3" ||
            result.body_layout === "adaptive-v4" || result.body_layout === "adaptive-v5" || result.body_layout === "adaptive-v6" ||
            result.body_layout === "adaptive-v7" || result.body_layout === "guided-v1") &&
            (result.premium_pages?.includes(current.number)
              ? <p>{current.premium_editable ? "프리미엄 배치와 도형을 유지한 채 독립 문구를 수정할 수 있습니다."
                : "이 페이지의 구성은 고정되어 있습니다. 문안은 이전 버전에서 수정하세요."}</p>
              : <details className={css.usage}>
                <summary>프리미엄 디자인 · 원본 {current.number}쪽</summary>
                <label htmlFor="premium-strategy">디자인 범위</label>
                <select id="premium-strategy" value={premiumStrategy} disabled={busy} aria-describedby="premium-scope"
                  onChange={event => setPremiumStrategy(event.target.value as "reflow" | "vectors")}>
                  <option value="reflow">본문 재구성</option>
                  <option value="vectors">기존 배치에 벡터 추가</option>
                </select>
                <p id="premium-scope" aria-live="polite">{premiumStrategy === "reflow"
                  ? "독립된 본문 문구의 위치, 크기, 색과 도형을 함께 설계합니다. 표·차트·사진과 등록 프레임은 유지합니다."
                  : "글자와 개체를 그대로 두고 본문 여백에 도형을 추가합니다."}</p>
                <p>두 안을 비교해 검사에 통과한 안을 새 버전으로 저장합니다. 일부 문안과 배치 정보를 전송합니다.</p>
                <p>Astra 6.3 Low 최대 1회 · 입력 24,576 · 출력 4,096 토큰 한도</p>
                <button type="button" disabled={busy} onClick={() => void openDocument("premium", result.ticket)}>
                  {current.number}쪽 {premiumStrategy === "reflow" ? "본문 재구성" : "벡터 추가"}
                </button>
                </details>)}
          {result.premium_page && result.state === "partial" && <p>프리미엄 적용을 보류했습니다. 최근 작업에서 이전 버전을 열 수 있습니다.</p>}
          {running && <p>완료된 페이지부터 볼 수 있습니다. 나중에 최근 작업에서 다시 열 수 있습니다.</p>}
          {syncError && <p className={css.error} role="alert">{syncError}</p>}
          {!result.premium_page && !running && (failed > 0 || result.state === "failed") && <div className={css.toolbar}>
            <p>{failed ? "실패한 쪽을 선택하면 원인을 볼 수 있습니다. 재시도 시 AI 사용 비용이 발생할 수 있습니다." : "모든 페이지를 만들었지만 문서 저장이 중단됐습니다."}</p>
            <button className={css.primary} disabled={busy} onClick={() => void openDocument("retry", result.ticket)}>
              {failed ? `실패한 ${failed}장만 다시 시도` : "문서 저장 마무리"}
            </button>
          </div>}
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
        <strong>생성한 페이지가 여기에 표시됩니다</strong>
        <p>PPTX 파일을 선택해 새로 만들거나 최근 작업을 열어 보세요.</p>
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

export default function StudioV2() {
  const [source, setSource] = useState(true);
  const [pages, setPages] = useState(example);
  const [index, setIndex] = useState(0);
  const [mode, setMode] = useState<Mode>("engine");
  const [result, setResult] = useState<Result>();
  const [usage, setUsage] = useState<{ mode: Mode; data: Usage }>();
  const [pending, setPending] = useState<RenderRequest | null>(null);
  const submitted = useRef<RenderRequest | null>(null);
  const [error, setError] = useState("");
  const [dirty, setDirty] = useState(true);
  const { saving, setExportStatus, button, notice } = useTicketExport(dirty || pending ? undefined : result?.ticket, setError);
  const [compare, setCompare] = useState(false);
  const [history, setHistory] = useState<{ pages: Draft[]; index: number; ticket?: string }[]>([]);
  const nextId = useRef(example.length+1);
  const page = pages[index];
  const creative = page.layout === "creative";
  const current = result?.slides.find(s => s.page.id === page.id);
  const busy = saving || !!pending?.explicit;

  function remember() {
    setHistory(previous => [...previous.slice(-49), { pages, index, ticket: pending?.previousTicket ?? result?.ticket }]);
  }

  function update(next: Draft[], active = index, save = true, previousTicket = pending?.previousTicket ?? result?.ticket) {
    if (save) remember();
    setPages(next);
    setIndex(active);
    setDirty(true);
    setCompare(false);
    setError("");
    setExportStatus("idle");
    setPending({ pages: next, mode: "engine", explicit: false, previousTicket });
  }

  function edit(change: Partial<Draft>) {
    if (creative && change.locked === undefined && (page.locked || change.layout === undefined)) return;
    update(replace(pages, index, { ...page, ...change }));
  }

  function add(kind: Kind) {
    const data = kind === "trend" ? { labels: ["항목 1", "항목 2"], values: ["0", "0"] }
      : kind === "table" ? { columns: ["항목", "내용"], rows: [["항목 1", "내용 1"], ["항목 2", "내용 2"]] }
      : { steps: ["첫 단계", "다음 단계", "마지막 단계"] };
    update([...pages, { ...empty, ...data, id: "s"+nextId.current++, kind, title: "새 "+kinds[kind], message: "핵심 메시지를 입력하세요." }], pages.length);
  }

  useEffect(() => {
    if (!pending) return;
    const controller = new AbortController();
    const { signal } = controller;
    const timer = window.setTimeout(async () => {
      if (submitted.current === pending) return;
      submitted.current = pending;
      try {
        const response = await post("render", {
          mode: pending.mode, slides: pending.pages.map(asPage), previous_ticket: pending.previousTicket,
        }, signal);
        const next: Result = await response.json();
        if (signal.aborted) return;
        if (!next.ticket || next.slides.length !== pending.pages.length ||
          next.slides.some((s,i) => !s.svg || s.page.id !== pending.pages[i].id || !s.candidates.some(c => c.id === s.selected))) {
          throw new Error("슬라이드 결과가 올바르지 않습니다.");
        }
        const drafts = next.slides.map(asDraft);
        if (pending.pages.some((p, i) => (p.locked || p.layout === "creative") &&
          (drafts[i].layout !== p.layout || drafts[i].locked !== p.locked))) {
          throw new Error("기존 배치를 유지할 수 없어 결과를 적용하지 않았습니다.");
        }
        setUsage(previous => pending.explicit || !previous ? { mode: pending.mode, data: next.usage } : previous);
        setResult(next);
        setPages(drafts);
        setDirty(false);
      } catch (e) {
        if (!signal.aborted) setError(e instanceof Error ? e.message : "미리보기를 만들 수 없습니다.");
      } finally {
        if (!signal.aborted) setPending(null);
      }
    }, pending.explicit ? 0 : 400);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [pending]);

  const u = usage?.data;
  return <main className={css.studio}>
    <header className={css.header}>
      <div className={css.brand}><span><Layers /></span>DevAX Slides <small>V2</small></div>
      <div className={css.modes} role="group" aria-label="작업 방식">
        <button aria-pressed={source} disabled={busy} onClick={() => setSource(true)}><FileUp />PPTX 가져오기</button>
        <button aria-pressed={!source} onClick={() => setSource(false)}><PencilLine />직접 작성</button>
      </div>
      {!source && <div className={css.row}>
        <button disabled={busy || !history.length} onClick={() => {
          const previous = history[history.length - 1];
          setHistory(history.slice(0, -1));
          if (previous) update(previous.pages, previous.index, false, previous.ticket);
        }}><Undo2 />실행 취소</button>
        {button}
      </div>}
    </header>
    <div hidden={!source}><SourceWorkspace /></div>
    <div hidden={source}>
    <div className={css.editor}>
      <aside className={css.rail}>
        <h2>슬라이드 <small>{pages.length}장</small></h2>
        <div className={css.thumbs}>
          {pages.map((p,i) => {
            const slide = result?.slides.find(s => s.page.id === p.id);
            return <button key={p.id} aria-pressed={index === i} onClick={() => { setIndex(i); setCompare(false); }}>
              {slide ? <Slide svg={slide.svg} title={p.title} /> : <span className={css.placeholder}>{kinds[p.kind]}</span>}
              <span>{i+1} · {p.title}</span>
            </button>;
          })}
        </div>
        <h2>새 슬라이드</h2>
        <div className={css.add}>{(Object.keys(kinds) as Kind[]).map(kind => {
          const Icon = icons[kind];
          return <button key={kind} disabled={busy} onClick={() => add(kind)}><Icon />{kinds[kind]}<Plus /></button>;
        })}</div>
      </aside>
      <section className={css.workspace}>
        <div className={css.toolbar}>
          <div className={css.modes}>{(Object.keys(modes) as Mode[]).map(key =>
            <button key={key} disabled={busy} aria-pressed={mode === key} onClick={() => setMode(key)}>{modes[key]}</button>)}</div>
          <button className={css.primary} disabled={busy} onClick={() => {
            remember();
            setCompare(false);
            setError("");
            setExportStatus("idle");
            setPending({ pages: pages.map(p => p.locked ? p : { ...p, layout: null }), mode, explicit: true, previousTicket: pending?.previousTicket ?? result?.ticket });
          }}>{pending?.explicit ? "생성 중…" : pages.length+"장 생성"}</button>
        </div>
        <p>{mode === "engine" ? "모델 호출 없이 배치를 추천합니다." : "생성을 누르면 전체 자료를 AI 모델에 전송하며 비용이 발생할 수 있습니다."} 편집은 Engine으로만 반영됩니다.</p>
        {notice}
        {error && <div role="alert" className={css.error}>{error}{dirty && <button disabled={busy} onClick={() => update(pages, index, false)}>Engine으로 다시 보기</button>}</div>}
        <div className={css.canvas}>
          <div className={css.toolbar}><strong>{index+1} / {pages.length}　{kinds[page.kind]}</strong>
            <span role="status">{pending ? modes[pending.mode]+" 반영 중…" : dirty ? "변경 미반영" : "미리보기 완료"}</span></div>
          {current ? <Slide svg={current.svg} title={current.page.title} /> : <div className={css.placeholder}>슬라이드 미리보기</div>}
          <div className={css.toolbar}>
            <span>{page.locked ? "배치 고정" : "16:9"} · {current?.selected}</span>
            {(current?.candidates.length ?? 0) > 1 && !page.locked && <button disabled={busy || dirty} aria-expanded={compare} onClick={() => setCompare(!compare)}><Layers />{compare ? "비교 닫기" : "다른 배치 비교"}</button>}
          </div>
          {compare && <div className={css.options}>{current?.candidates.map((c,i) =>
            <button key={c.id} disabled={busy || current.selected === c.id} aria-pressed={current.selected === c.id} onClick={() => edit({ layout: c.id })}>
              <Slide svg={c.svg} title={`배치 ${i+1}`} />
              <strong>{current.selected === c.id ? "현재 배치" : "이 배치 적용"} · {c.score}</strong>{c.reason}
            </button>)}</div>}
        </div>
        {u && <details className={css.usage} open>
          <summary>최근 생성 사용량 · {usage && modes[usage.mode]}</summary>
          <div><span>모델 {u.model ?? "—"}</span><span>호출 {u.calls}회</span><span>입력 {u.input_tokens ?? "—"} 토큰</span><span>출력 {u.output_tokens ?? "—"} 토큰</span><span>{u.elapsed_ms} ms</span></div>
        </details>}
      </section>
      <fieldset disabled={busy} className={css.panel} key={page.id}>
        <h2>슬라이드 편집 <small>{index+1}</small></h2>
        {creative && <div className={css.notice}>
          {page.locked ? "고정된 Creative 슬라이드입니다. 편집하려면 먼저 배치 고정을 해제하세요." : <>
            이 장을 편집하면 Creative 디자인이 Engine 자동 배치로 바뀝니다. 다른 장의 배치는 유지됩니다.
            <button disabled={!!pending} onClick={() => edit({ layout: null })}>이 장만 Engine으로 전환해 편집</button>
          </>}
        </div>}
        <fieldset className={css.fields} disabled={creative}>
          <label>제목<input value={page.title} onChange={e => edit({ title: e.target.value })} /></label>
          {page.kind === "trend" && <label className={css.lock}>
            <input type="checkbox" checked={!!page.message_binding} disabled={!page.target && !page.message_binding}
              onChange={e => edit({ message_binding: e.target.checked ? "last_vs_target" : null })} />
            마지막 실적과 목표 차이를 핵심 문장에 연결
          </label>}
          <label>핵심 메시지<textarea readOnly={!!page.message_binding} rows={3} value={page.message} onChange={e => edit({ message: e.target.value })} /></label>
          <h2>{kinds[page.kind]} 데이터</h2>
          {page.kind === "table" && <label>강조할 데이터 열
            <select value={page.emphasis_column ?? ""} onChange={e => edit({ emphasis_column: e.target.value === "" ? null : Number(e.target.value) })}>
              <option value="">강조 없음</option>
              {page.columns.map((column, i) => <option key={i} value={i}>{column || (i+1)+"열"}</option>)}
            </select>
          </label>}
          <DataEditor page={page} edit={edit} />
        </fieldset>
        <label className={css.lock}><input type="checkbox" checked={page.locked} disabled={!page.layout} onChange={e => edit({ locked: e.target.checked })} />현재 배치 고정</label>
        <p>내보내기 전의 편집 내용은 이 탭에서만 유지됩니다.</p>
        <button disabled={pages.length <= 1 || (creative && page.locked)} onClick={() => update(pages.filter((_,i) => i !== index), Math.min(index,pages.length-2))}><Trash2 />이 장 삭제</button>
      </fieldset>
    </div>
  </div>
  </main>;
}
