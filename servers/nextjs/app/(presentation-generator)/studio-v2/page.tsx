"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowDownToLine, ChartLine, Layers, ListOrdered, Plus, Table2, Trash2, Undo2, X } from "lucide-react";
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
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal,
  });
  if (response.redirected || response.status === 401) throw new Error("로그인 후 다시 시도하세요.");
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new Error(typeof error?.detail === "string" ? error.detail : "요청을 처리하지 못했습니다. 입력과 연결을 확인하세요.");
  }
  return response;
}

function Slide({ svg, title }: { svg: string; title: string }) {
  // Isolate server images from the editor DOM.
  // eslint-disable-next-line @next/next/no-img-element
  return <img className={css.slide} alt={title} src={"data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg)} />;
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

export default function StudioV2() {
  const [pages, setPages] = useState(example);
  const [index, setIndex] = useState(0);
  const [mode, setMode] = useState<Mode>("engine");
  const [result, setResult] = useState<Result>();
  const [usage, setUsage] = useState<{ mode: Mode; data: Usage }>();
  const [pending, setPending] = useState<RenderRequest | null>({ pages: example, mode: "engine", explicit: false });
  const submitted = useRef<RenderRequest | null>(null);
  const [error, setError] = useState("");
  const [dirty, setDirty] = useState(true);
  const [exportStatus, setExportStatus] = useState<"idle" | "saving" | "waiting" | "timeout" | "done">("idle");
  const exportRequest = useRef<AbortController | null>(null);
  const saving = exportStatus === "saving" || exportStatus === "waiting";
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

  useEffect(() => () => exportRequest.current?.abort(), []);

  async function download() {
    if (!result || dirty || pending || exportRequest.current) return;
    const controller = new AbortController();
    exportRequest.current = controller;
    const { signal } = controller;
    const deadline = window.setTimeout(() => controller.abort(), 150000);
    const body = { ticket: result.ticket };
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
      if (!blob.size || /json|text/i.test(blob.type)) throw new Error("PPTX 파일을 받지 못했습니다.");
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = "DevAX-Slides.pptx";
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
      setExportStatus("done");
    } catch (e) {
      setExportStatus(signal.aborted ? "timeout" : "idle");
      if (!signal.aborted) setError(e instanceof Error ? e.message : "다운로드에 실패했습니다.");
    } finally {
      window.clearTimeout(deadline);
      exportRequest.current = null;
    }
  }

  const u = usage?.data;
  return <main className={css.studio}>
    <header className={css.header}>
      <div className={css.brand}><span><Layers /></span>DevAX Slides <small>V2</small></div>
      <div className={css.row}>
        <button disabled={busy || !history.length} onClick={() => {
          const previous = history[history.length - 1];
          setHistory(history.slice(0, -1));
          if (previous) update(previous.pages, previous.index, false, previous.ticket);
        }}><Undo2 />실행 취소</button>
        <button className={css.primary} disabled={dirty || !!pending || saving || !result} onClick={download}><ArrowDownToLine />{saving ? "준비 중…" : exportStatus === "timeout" ? "다운로드 이어받기" : "PPTX 다운로드"}</button>
      </div>
    </header>
    <div className={css.editor}>
      <aside className={css.rail}>
        <h2>슬라이드 <small>{pages.length} / 10</small></h2>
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
          return <button key={kind} disabled={busy || pages.length >= 10} onClick={() => add(kind)}><Icon />{kinds[kind]}<Plus /></button>;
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
        <p role="status">{exportStatus === "timeout" ? "150초 동안 기다렸습니다. 다운로드 이어받기를 누르면 기존 작업을 다시 확인합니다."
          : exportStatus === "waiting" ? "PPTX를 만드는 중입니다. 2초마다 완료 여부를 확인합니다."
          : exportStatus === "done" ? "문서 목록에 저장하고 PPTX 다운로드를 시작했습니다."
          : "PPTX를 다운로드하면 기존 문서 목록에도 저장됩니다."}</p>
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
  </main>;
}
