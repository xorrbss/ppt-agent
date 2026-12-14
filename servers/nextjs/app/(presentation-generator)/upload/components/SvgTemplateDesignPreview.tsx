"use client";

import { useEffect, useRef, useState } from "react";
import { useLocale } from "next-intl";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { resolveBackendAssetUrl } from "@/utils/api";
import { ApiError } from "../../services/api/api-error-handler";
import { SvgTemplatesApi, type SvgTemplateCard, type SvgTemplateDesignPreview, type SvgTemplatePin } from "../../services/api/svg-templates";
import { matchesTemplatePin, validTemplateCard } from "./SvgDesignSkillSelection";

type Example = "timeline" | "table";

function sampleContent(example: Example, en: boolean) {
  const page = example === "timeline" ? {
    type: "timeline", kicker: en ? "Project" : "프로젝트", title: en ? "Launch schedule" : "서비스 출시 일정",
    lead: en ? "Three stages prepare the release." : "세 단계로 출시를 준비합니다.",
    takeaway: en ? "Review feedback after launch." : "출시 후 사용자 의견을 검토합니다.",
    items: en ? [
      { title: "Plan", metric: "Week 1", body: "Set goals", detail: "Agree on scope" },
      { title: "Pilot", metric: "Week 2", body: "Run trials", detail: "Resolve issues" },
      { title: "Launch", metric: "Week 3", body: "Open access", detail: "Collect feedback" },
    ] : [
      { title: "기획", metric: "1주 차", body: "목표 설정", detail: "범위 확정" },
      { title: "시범 운영", metric: "2주 차", body: "사용성 확인", detail: "오류 수정" },
      { title: "출시", metric: "3주 차", body: "서비스 공개", detail: "의견 수집" },
    ],
  } : {
    type: "table", kicker: en ? "Operations" : "운영 현황", title: en ? "Budget allocation" : "항목별 예산 구성",
    lead: en ? "Development takes half the budget." : "개발비가 전체 예산의 절반입니다.",
    takeaway: en ? "Review spending each month." : "매달 항목별 집행액을 점검합니다.",
    columns: en ? ["Category", "Budget (USD)"] : ["항목", "예산(만원)"],
    rows: en ? [["Development", "500"], ["Operations", "300"], ["Training", "200"], ["Total", "1000"]]
      : [["개발", "500"], ["운영", "300"], ["교육", "200"], ["합계", "1000"]],
  };
  return JSON.stringify(page);
}

function samePin(actual: SvgTemplatePin | null, expected: SvgTemplatePin) {
  return matchesTemplatePin(actual, expected.templateId)
    && actual.revision === expected.revision && actual.digest === expected.digest;
}

function validResult(result: SvgTemplateDesignPreview, pin: SvgTemplatePin) {
  if (!result || !samePin(result.templatePin, pin)) return false;
  if (result.scope === "none") return result.state === "review" && !result.previewUrl;
  if (typeof result.previewUrl !== "string" || !result.previewUrl.startsWith("data:image/png;base64,iVBORw0KGgo")) return false;
  return (result.scope === "page" && result.state === "ready") ||
    (result.scope === "component" && result.state === "review");
}

function reason(code: unknown, en: boolean) {
  switch (code) {
    case "svg_template_design_review_required":
      return en ? "This revision needs design review." : "이 버전에는 승인된 디자인 분석이 없습니다. 등록 검토를 확인해 주세요.";
    case "svg_template_component_unavailable":
      return en ? "This example does not fit. Try another." : "이 예시를 양식에 맞게 배치할 수 없습니다. 다른 예시를 선택해 주세요.";
    case "svg_template_narrative_review_required":
      return en ? "Only part of the body is shown. Check the remaining text." : "본문 일부만 배치했습니다. 나머지 문구는 별도 확인이 필요합니다.";
    case "svg_template_preview_quality_failed":
      return en ? "The layout failed the display checks." : "배치 품질 검사에서 문제가 발견되어 이미지를 표시할 수 없습니다.";
    case "svg_template_canvas_preparation_required":
      return en ? "Prepare the canvas first." : "선택 영역에서 페이지 크기 준비를 먼저 완료해 주세요.";
    case "svg_template_preview_render_unavailable":
    case 503:
      return en ? "Preview is temporarily unavailable." : "지금은 미리보기를 만들 수 없습니다. 잠시 후 다시 시도해 주세요.";
    case "svg_template_frame_required":
      return en ? "This version has no fixed frame." : "이 버전은 고정 프레임이 없는 스타일 전용 양식입니다.";
    case "svg_template_pin_stale":
    case "svg_template_archived":
    case "svg_template_design_pin_conflict":
    case 409:
    case 404:
      return en ? "Check this version in the refreshed list." : "승인 버전을 확인할 수 없습니다. 목록을 새로 고쳐 주세요.";
    case 401:
    case 403:
      return en ? "Check your access to this template." : "로그인 상태와 양식 접근 권한을 확인해 주세요.";
    default:
      return en ? "Could not verify the preview. Try again." : "미리보기 결과를 확인할 수 없습니다. 다시 시도해 주세요.";
  }
}

type Props = { card: SvgTemplateCard; historyPin?: SvgTemplatePin; disabled: boolean };

export default function SvgTemplateDesignPreview({ card, historyPin, disabled }: Props) {
  const pin = historyPin ?? card.pin;
  if (card.provider !== "user" || card.registrationState === "archived" ||
      !validTemplateCard(card) || !matchesTemplatePin(pin, card.templateId)) return null;
  if (historyPin ? pin.revision > (card.headRevision ?? card.pin?.revision ?? 0)
    : card.registrationState !== "ready" || card.kind !== "framed" || !card.supportedModes.includes("template-redesign")) return null;
  return <PreviewDialog key={JSON.stringify([pin.templateId, pin.revision, pin.digest, disabled])}
    name={card.name} pin={pin} history={!!historyPin} disabled={disabled} />;
}

function PreviewDialog({ name, pin, history, disabled }: {
  name: string; pin: SvgTemplatePin; history: boolean; disabled: boolean;
}) {
  const en = useLocale().startsWith("en");
  const [open, setOpen] = useState(false);
  const label = en ? "Design preview" : "디자인 미리보기";
  return <Dialog open={open && !disabled} onOpenChange={setOpen}>
    <DialogTrigger asChild>
      <Button type="button" variant="outline" size="sm" disabled={disabled} aria-label={`${label} · ${name} v${pin.revision}`}>
        {history ? (en ? "Preview" : "미리보기") : label}
      </Button>
    </DialogTrigger>
    {open && !disabled && <DialogContent className="max-w-3xl gap-4 p-5 sm:p-6">
      <DialogHeader className="pr-8">
        <DialogTitle className="break-words">{name} · v{pin.revision}</DialogTitle>
        <DialogDescription>{en ? "Compare the registered image with a sample page. Only sample data is used, with no AI calls."
          : "등록 이미지와 예시를 적용한 페이지를 비교하세요. 예시만 사용하며 AI를 호출하지 않습니다."}</DialogDescription>
      </DialogHeader>
      <PreviewPanel key={String(en)} pin={pin} history={history} en={en} />
    </DialogContent>}
  </Dialog>;
}

function PreviewPanel({ pin, history, en }: { pin: SvgTemplatePin; history: boolean; en: boolean }) {
  const [active, setActive] = useState<Example | "original">("original");
  const [result, setResult] = useState<SvgTemplateDesignPreview | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function show(next: Example | "original") {
    request.current?.abort();
    setActive(next);
    setError("");
    setResult(null);
    setPending(next !== "original");
    if (next === "original") return;
    const controller = new AbortController();
    request.current = controller;
    const { signal } = controller;
    try {
      // A history entry contains only a pin. The head's kind may have changed.
      if (history) {
        const { template } = await SvgTemplatesApi.version(pin, signal);
        if (signal.aborted) return;
        if (!validTemplateCard(template) || template.provider !== "user" || template.registrationState === "archived" ||
            template.templateId !== pin.templateId || !samePin(template.pin, pin)) {
          setError(reason(409, en));
          return;
        }
        if (template.kind !== "framed" || !template.supportedModes.includes("template-redesign")) {
          setError(reason("svg_template_frame_required", en));
          return;
        }
      }
      const preview = await SvgTemplatesApi.designPreview(pin, sampleContent(next, en), signal);
      if (signal.aborted) return;
      if (!validResult(preview, pin)) setError(reason(undefined, en));
      else setResult(preview);
    } catch (cause) {
      if (signal.aborted) return;
      const code = cause instanceof ApiError && (cause.code || cause.detail);
      setError(reason(typeof code === "string" && code.startsWith("svg_template_") ? code :
        cause instanceof ApiError ? cause.status : undefined, en));
    } finally {
      if (!signal.aborted) setPending(false);
    }
  }

  const original = active === "original";
  const image = original ? resolveBackendAssetUrl(`/api/v1/ppt/svg-templates/v1/${encodeURIComponent(pin.templateId)}/versions/${pin.revision}/preview`) : result?.previewUrl;
  const caption = original ? (en ? "Original frame or registered reference" : "원본 프레임 또는 등록 참고 이미지")
    : result?.scope === "page" ? (en ? "Complete sample page" : "완성 페이지 예시")
    : result?.scope === "component" ? (en ? "Partial body" : "본문 일부") : "";
  return <>
    <div className="flex flex-wrap gap-2">
      {(["original", "timeline", "table"] as const).map((key, index) =>
        <Button key={key} type="button" size="sm" variant={active === key ? "default" : "outline"}
          aria-pressed={active === key} disabled={pending && active === key} onClick={() => void show(key)}>
          {(en ? ["Registered image", "Schedule", "Budget"] : ["등록 이미지", "일정 예시", "예산 구성 예시"])[index]}
        </Button>)}
    </div>
    <div aria-live="polite" aria-busy={pending} className="space-y-2 text-sm">
      {pending && <p role="status" className="animate-pulse py-12 text-center">{en ? "Rendering the sample…" : "선택한 예시를 배치하고 있습니다…"}</p>}
      {error ? <p role="alert" className="text-rose-700">{error}</p> : <>
        {image && <figure className="space-y-2">
          <figcaption className="font-medium">{caption}</figcaption>
          <img key={active} src={image} alt={caption} className="max-h-[55dvh] w-full rounded-lg border bg-slate-50 object-contain"
            onError={() => setError(en ? "Image unavailable." : "이미지를 불러올 수 없습니다.")} />
        </figure>}
        {result?.state === "review" && <p className="text-amber-800">{reason(result.reasonCode, en)}</p>}
      </>}
    </div>
  </>;
}
