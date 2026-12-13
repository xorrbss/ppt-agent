"use client";

import { useState } from "react";
import { useLocale } from "next-intl";
import { Button } from "@/components/ui/button";
import type { SvgTemplateAiImprove } from "../../services/api/svg-templates";

const en = {
  title: "Improve with AI",
  suffix: " (AI draft)",
  name: "Draft name",
  level: "Amount of change",
  tidy: "Tidy up spacing and alignment",
  enhance: "Enhance readability and emphasis",
  redesign: "Rethink the overall design",
  guidance: "Instructions (optional)",
  notice: "The original stays unchanged. Review the separate draft and publish it yourself when ready.",
  confirm: "I understand this uses AI and may incur charges.",
  create: "Create AI draft",
  pending: "Requesting draft…",
  failed: "Could not confirm draft creation. Check the template list before retrying to avoid duplicate usage.",
};

const ko = {
  title: "AI 자동 개선",
  suffix: " (AI 개선안)",
  name: "초안 이름",
  level: "개선 범위",
  tidy: "정돈 · 간격과 정렬 다듬기",
  enhance: "개선 · 가독성과 강조 효과 높이기",
  redesign: "재설계 · 전반적인 디자인 바꾸기",
  guidance: "요청 사항 (선택)",
  notice: "원본은 그대로 유지됩니다. 별도 초안을 검토한 후 직접 발행하세요.",
  confirm: "AI 사용량이 차감되며 비용이 발생할 수 있음을 확인했습니다.",
  create: "AI 개선 초안 만들기",
  pending: "초안 요청 중…",
  failed: "초안 생성 여부를 확인할 수 없습니다. 중복 사용을 피하려면 템플릿 목록을 확인한 후 다시 시도하세요.",
};

export default function SvgTemplateAiImprove({ sourceName, disabled, onCreate }: {
  sourceName: string;
  disabled: boolean;
  onCreate: (name: string, settings: SvgTemplateAiImprove, failureMessage: string) => Promise<void>;
}) {
  const copy = useLocale().startsWith("en") ? en : ko;
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(() => sourceName.slice(0, 160 - copy.suffix.length) + copy.suffix);
  const [level, setLevel] = useState<SvgTemplateAiImprove["level"]>("enhance");
  const [guidance, setGuidance] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [pending, setPending] = useState(false);
  const canCreate = confirmed && !disabled && !pending && !!name.trim() && name.length <= 160 && guidance.length <= 500;

  return <div>
    <Button type="button" size="sm" variant="outline" disabled={disabled || pending} aria-expanded={open}
      onClick={() => { setOpen(!open); setConfirmed(false); }}>
      {copy.title}
    </Button>
    {open && <form className="mt-2 rounded border bg-slate-50 p-3" onSubmit={async event => {
      event.preventDefault();
      if (!canCreate) return;
      setConfirmed(false);
      setPending(true);
      const text = guidance.trim();
      try {
        await onCreate(name.trim(), text ? { level, guidance: text } : { level }, copy.failed);
      } finally {
        setPending(false);
      }
    }}>
      <fieldset disabled={disabled || pending} className="min-w-0 space-y-3">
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
        <label className="flex items-start gap-2">
          <input type="checkbox" required checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />
          {copy.confirm}
        </label>
        <Button type="submit" size="sm" disabled={!canCreate}>{pending ? copy.pending : copy.create}</Button>
      </fieldset>
    </form>}
  </div>;
}
