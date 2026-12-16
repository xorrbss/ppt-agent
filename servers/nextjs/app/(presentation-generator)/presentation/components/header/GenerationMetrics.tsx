"use client";

import { useEffect, useState } from "react";
import { Activity } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { isRecord } from "@/lib/guards";

type Usage = {
  available: boolean;
  models: string[];
  elapsedSeconds: number | null;
  requests: number | null;
  retries: number | null;
  followups?: {
    kind: "recovery" | "retry" | "resume";
    requests: number | null;
    inputTokens: number | null;
    outputTokens: number | null;
    reportedUsdMicros: number | null;
  }[];
  inputTokens: number | null;
  cachedTokens: number | null;
  outputTokens: number | null;
  estimatedUsdMicros: number | null;
  reportedUsdMicros: number | null;
};

const number = (value: number | null) => value == null ? "미확인" : value.toLocaleString("ko-KR");
const usd = (amount: number | null) => amount == null ? "미확인" : "$" + (amount / 1e6).toFixed(5);

async function pageResult(slide: unknown): Promise<string> {
  const content = isRecord(slide) && isRecord(slide.content) ? slide.content : null;
  const receipt = content && isRecord(content.svgReceipt) ? content.svgReceipt : null;
  const render = receipt?.template_render;
  const quality = receipt?.quality;
  const proof = isRecord(quality) ? quality.template_preservation : null;
  if (!isRecord(render) || !isRecord(proof) || render.comparison_guidance !== "svg-comparison-guidance/v7"
    || typeof content?.svg !== "string" || !render.page_context_digest
    || render.page_context_digest !== proof.page_context_digest || render.svg_digest !== proof.svg_digest
    || !window.crypto?.subtle) return "미확인";
  const svg = new TextEncoder().encode(JSON.stringify({svg: content.svg}));
  const bytes = new Uint8Array(await crypto.subtle.digest("SHA-256", svg));
  const digest = "sha256:" + Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
  if (digest !== proof.svg_digest) return "현재 SVG와 생성 기록이 다름";
  const part = render.template_component;
  if (!isRecord(part)) return "v7 선택 · 적용 결과 미확인";
  if (part.outcome === "author_fallback") return "v7 선택 · 대체 렌더링";
  if (part.outcome === "expanded") return "v7 적용" + (typeof part.pattern === "string" ? " · " + part.pattern : "");
  return "v7 선택 · 적용 결과 미확인";
}

export default function GenerationMetrics({ id, presentation }: { id: string; presentation: unknown }) {
  const [local, setLocal] = useState(false);
  const [open, setOpen] = useState(false);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [pages, setPages] = useState<string[]>([]);
  const [problem, setProblem] = useState(false);
  useEffect(() => {
    setLocal(["localhost", "127.0.0.1", "[::1]"].includes(location.hostname));
  }, []);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    const { signal } = controller;
    setProblem(false);
    setUsage(null);
    setPages([]);
    fetch("/api/v1/ppt/presentation/" + encodeURIComponent(id) + "/generation-metrics", {
      credentials: "same-origin", cache: "no-store", signal,
    }).then(async response => {
      if (!response.ok) throw new Error();
      const body = await response.json();
      if (!signal.aborted) setUsage(body);
    }).catch(() => { if (!signal.aborted) setProblem(true); });
    return () => controller.abort();
  }, [id, open]);

  useEffect(() => {
    if (!open) return;
    let stale = false;
    const slides: unknown[] = isRecord(presentation) && Array.isArray(presentation.slides) ? presentation.slides : [];
    Promise.all(slides.map(slide => pageResult(slide).catch(() => "미확인")))
      .then(results => { if (!stale) setPages(results); });
    return () => { stale = true; };
  }, [presentation, open]);

  if (!local || !id) return null;
  return <>
    <button type="button" className="flex h-8 shrink-0 items-center gap-1 rounded-md px-2 text-xs font-medium text-slate-700 hover:bg-slate-100" onClick={() => setOpen(true)} aria-label="생성 정보" title="생성 정보">
      <Activity size={16} /><span className="hidden xl:inline">생성 정보</span>
    </button>
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>생성 정보</DialogTitle>
          <DialogDescription>최초 생성 작업에 기록된 사용량과 현재 슬라이드를 확인합니다.</DialogDescription>
        </DialogHeader>
        {problem ? <p>정보를 불러오지 못했습니다.</p> : !usage ? <p>확인 중…</p> : !usage.available ? <p>연결된 생성 기록이 없습니다.</p> :
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
            <dt>호출 모델</dt><dd className="break-words text-right">{usage.models.join(", ") || "미확인"}</dd>
            <dt>작업 시간</dt><dd className="text-right">{usage.elapsedSeconds == null ? "미확인" : number(usage.elapsedSeconds) + "초"}</dd>
            <dt>모델 요청 / 작업 재시도</dt><dd className="text-right">{number(usage.requests)} / {number(usage.retries)}</dd>
            <dt>입력 / 출력 토큰</dt><dd className="text-right">{number(usage.inputTokens)} / {number(usage.outputTokens)}</dd>
            <dt>캐시 입력 토큰</dt><dd className="text-right">{number(usage.cachedTokens)}</dd>
            <dt>등록 단가 기준 추정액</dt><dd className="text-right">{usd(usage.estimatedUsdMicros)}</dd>
            <dt>사용량 기준 보고액</dt><dd className="text-right">{usd(usage.reportedUsdMicros)}</dd>
          </dl>}
        {usage?.available && !!usage.followups?.length && (
          <section className="rounded-lg bg-slate-50 p-3 text-sm">
            <h3 className="font-semibold">합계에 포함된 추가 요청</h3>
            {usage.followups.map(part => (
              <div key={part.kind} className="mt-2">
                <div className="flex justify-between gap-3">
                  <span>{{ recovery: "보정·복구", retry: "모델 재시도", resume: "작업 재개" }[part.kind]} {number(part.requests)}회</span>
                  <span>{usd(part.reportedUsdMicros)}</span>
                </div>
                <p className="text-xs text-slate-600">입력 {number(part.inputTokens)} · 출력 {number(part.outputTokens)} 토큰</p>
              </div>
            ))}
          </section>
        )}
        <p className="text-xs text-slate-500">구독 잔여량과 실제 청구액은 제공자 계정에서 확인하세요. 기록이 불완전한 항목은 미확인으로 표시합니다.</p>
        {pages.length > 0 && <div><h3 className="mb-2 font-semibold">페이지별 디자인</h3>
          {pages.map((value, i) => <div key={i} className="flex justify-between gap-3 border-t py-2 text-sm"><span>{i + 1}쪽</span><span>{value}</span></div>)}
        </div>}
      </DialogContent>
    </Dialog>
  </>;
}
