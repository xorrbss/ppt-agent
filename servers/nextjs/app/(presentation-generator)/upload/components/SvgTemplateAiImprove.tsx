"use client";

import { useEffect, useId, useState } from "react";
import { useLocale } from "next-intl";
import { Button } from "@/components/ui/button";
import type { SvgTemplateAiImprove } from "../../services/api/svg-templates";

const en = {
  title: "Request AI design suggestions",
  source: "Published source",
  selected: "Selected scope",
  accepted: "Separate draft requested. Review it in the template list before publishing.",
  suffix: " (AI draft)",
  name: "Draft name",
  level: "Amount of change",
  tidy: "Tidy up spacing and alignment",
  enhance: "Adjust visual hierarchy and contrast",
  redesign: "Redesign the body layout and reading order",
  guidance: "Instructions (optional)",
  notice: "Local readability corrections are separate. Only the Create AI draft button requests new design instructions. The source frames and published version stay unchanged.",
  confirm: "I understand this uses AI and may incur charges.",
  create: "Create AI draft",
  pending: "Requesting draft…",
  failed: "Could not confirm draft creation. Check the template list before retrying to avoid duplicate usage.",
};

const ko = {
  title: "AI 디자인 개선 요청",
  source: "기준이 되는 등록본",
  selected: "선택한 범위",
  accepted: "별도 초안을 요청했습니다. 템플릿 목록에서 검토한 후 직접 등록하세요.",
  suffix: " (AI 개선안)",
  name: "초안 이름",
  level: "개선 범위",
  tidy: "정돈 · 간격과 정렬 다듬기",
  enhance: "개선 · 정보의 위계와 대비 조정",
  redesign: "재설계 · 본문 배치와 읽는 순서 재구성",
  guidance: "요청 사항 (선택)",
  notice: "가독성 자동 보정과 별개로, ‘AI 개선 초안 만들기’를 눌러야 새 디자인 지침을 요청합니다. 원본 양식과 등록된 버전은 유지됩니다.",
  confirm: "AI 사용량이 차감되며 비용이 발생할 수 있음을 확인했습니다.",
  create: "AI 개선 초안 만들기",
  pending: "초안 요청 중…",
  failed: "초안 생성 여부를 확인할 수 없습니다. 중복 사용을 피하려면 템플릿 목록을 확인한 후 다시 시도하세요.",
};

export default function SvgTemplateAiImprove({ sourceName, sourceRevision, disabled, onCreate }: {
  sourceName: string;
  sourceRevision: number;
  disabled: boolean;
  onCreate: (name: string, settings: SvgTemplateAiImprove, failureMessage: string) => Promise<boolean>;
}) {
  const copy = useLocale().startsWith("en") ? en : ko;
  const formId = useId();
  const [acceptedName, setAcceptedName] = useState("");
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(() => sourceName.slice(0, 160 - copy.suffix.length) + copy.suffix);
  const [level, setLevel] = useState<SvgTemplateAiImprove["level"]>("enhance");
  const [guidance, setGuidance] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [pending, setPending] = useState(false);
  const canCreate = confirmed && !disabled && !pending && !!name.trim() && name.length <= 160 && guidance.length <= 500;

  useEffect(() => {
    if (disabled) setConfirmed(false);
  }, [disabled]);

  const createDraft = async () => {
    if (!canCreate) return;
    setConfirmed(false);
    setPending(true);
    setAcceptedName("");
    const text = guidance.trim();
    try {
      const accepted = await onCreate(name.trim(), text ? { level, guidance: text } : { level }, copy.failed);
      if (accepted) {
        setAcceptedName(name.trim());
        setOpen(false);
      }
    } finally {
      setPending(false);
    }
  };

  return <div>
    <Button type="button" size="sm" variant="outline" disabled={disabled || pending} aria-expanded={open} aria-controls={open ? formId : undefined}
      onClick={() => { setOpen(!open); setAcceptedName(""); setConfirmed(false); }}>
      {copy.title}
    </Button>
    {acceptedName && <p role="status" className="mt-2 break-words text-xs text-emerald-800">{acceptedName} · {copy.accepted}</p>}
    {open && <form id={formId} className="mt-2 rounded border bg-slate-50 p-3" onSubmit={event => event.preventDefault()}>
      <fieldset disabled={disabled || pending} className="min-w-0 space-y-3">
        <p className="break-words font-medium">{copy.source} · {sourceName} · v{sourceRevision}</p>
        <p className="leading-relaxed">{copy.notice}</p>
        <label className="block">{copy.name}
          <input className="mt-1 w-full rounded border p-2" required maxLength={160} value={name}
            onChange={event => { setName(event.target.value); setConfirmed(false); }} />
        </label>
        <fieldset className="space-y-1">
          <legend className="mb-1 font-medium">{copy.level}</legend>
          {(["tidy", "enhance", "redesign"] as const).map(option => (
            <label key={option} className="flex items-center gap-2">
              <input type="radio" name="level" checked={level === option}
                onChange={() => { setLevel(option); setConfirmed(false); }} />
              {copy[option]}
            </label>
          ))}
        </fieldset>
        <label className="block">{copy.guidance} ({guidance.length}/500)
          <textarea className="mt-1 block w-full rounded border p-2" rows={3} maxLength={500} value={guidance}
            onChange={event => { setGuidance(event.target.value); setConfirmed(false); }} />
        </label>
        <p role="status" className="font-medium">{copy.selected} · {copy[level]}</p>
        <label className="flex items-start gap-2">
          <input type="checkbox" required checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />
          {copy.confirm}
        </label>
        <Button type="button" onClick={() => void createDraft()} size="sm" disabled={!canCreate}>{pending ? copy.pending : copy.create}</Button>
      </fieldset>
    </form>}
  </div>;
}
