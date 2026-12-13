"use client";

import { useId, useRef, useState } from "react";
import { Sparkles } from "lucide-react";
import { v4 as uuid } from "uuid";
import { Button } from "@/components/ui/button";
import type { SvgTemplateGenerateStyleRequest } from "../../services/api/svg-templates";

const ko = {
  title: "AI로 스타일 만들기",
  description: "PPTX 없이 색상, 글꼴, 분위기를 설명하세요. 고정 프레임이 없는 스타일 초안이 만들어집니다.",
  show: "스타일 설명 입력", hide: "접기", name: "스타일 이름", prompt: "스타일 설명 (4~2,000자)",
  example: "예) 짙은 남색 제목과 넓은 여백을 사용하고 핵심 수치는 청록색으로 강조해 주세요.",
  usage: "AI 사용량이 차감되며 비용이 발생할 수 있음을 확인했습니다.",
  create: "스타일 초안 생성", pending: "요청 중…", retry: "같은 요청 다시 확인",
  uncertain: "접수 여부를 확인할 수 없습니다. 입력을 그대로 두고 재시도하면 같은 요청을 확인합니다. 다른 내용으로 제출하면 새 요청입니다.",
  accepted: "요청을 접수했습니다. 아래 검토 영역이나 템플릿 목록에서 진행 상태를 확인하세요.",
  another: "새 스타일 작성", failed: "생성에 실패했습니다. 새 요청을 시작하면 AI 사용량이 다시 발생할 수 있습니다.",
  guide: "생성된 스타일 지침을 확인하고 직접 발행하세요. 자동으로 발행되지 않습니다.",
  confirm: "스타일 지침을 검토했습니다.", publish: "스타일 발행",
};

const en: typeof ko = {
  title: "Create a style with AI",
  description: "Describe colors, typography and tone without uploading a PPTX. The draft has no fixed frames.",
  show: "Describe a style", hide: "Collapse", name: "Style name", prompt: "Description (4–2,000 characters)",
  example: "For example, use navy headings, generous margins and teal accents for key numbers.",
  usage: "I understand this uses AI and may incur charges.",
  create: "Generate style draft", pending: "Submitting…", retry: "Retry same request",
  uncertain: "Submission could not be confirmed. Retry unchanged to check the same request. Submitting different inputs starts a new request.",
  accepted: "Request received. Check progress in the review area below or in the template list.",
  another: "Start a new style", failed: "Generation failed. Starting a new request may use additional AI credits.",
  guide: "Review the style instructions and publish manually. Drafts are never published automatically.",
  confirm: "I reviewed the style instructions.", publish: "Publish style",
};

export const styleGenerationCopy = (locale: string) => locale.startsWith("en") ? en : ko;

export default function SvgTemplateGenerateStyle({ copy, disabled, failedOperationId, onGenerate }: {
  copy: typeof ko;
  disabled: boolean;
  failedOperationId?: string;
  onGenerate: (request: SvgTemplateGenerateStyleRequest) => Promise<string | undefined>;
}) {
  const formId = useId();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [prompt, setPrompt] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [pending, setPending] = useState(false);
  const [attempt, setAttempt] = useState<SvgTemplateGenerateStyleRequest>();
  const [accepted, setAccepted] = useState<string>();
  const submitting = useRef(false);
  const title = name.trim();
  const description = prompt.trim();
  const retry = attempt?.name === title && attempt.prompt === description;
  const valid = title.length > 0 && title.length <= 60 && description.length >= 4 && description.length <= 2000;
  const canSubmit = valid && confirmed && !disabled && !pending && !accepted;

  return <div className="min-w-0 rounded-lg border border-violet-200 p-3">
    <Sparkles className="mb-2 h-5 w-5 text-violet-600" aria-hidden="true" />
    <p className="text-sm font-medium">{copy.title}</p>
    <p className="mt-1 text-xs text-slate-600">{copy.description} {copy.guide}</p>
    {accepted ? <div className="mt-2 space-y-2 text-xs">
      <p role="status">{failedOperationId === accepted ? copy.failed : copy.accepted}</p>
      <Button type="button" size="sm" variant="outline" disabled={disabled} onClick={() => {
        setAccepted(undefined); setAttempt(undefined); setConfirmed(false); setOpen(true);
        if (failedOperationId !== accepted) { setName(""); setPrompt(""); }
      }}>{copy.another}</Button>
    </div> : <>
      <Button type="button" variant="outline" size="sm" className="mt-2" disabled={pending}
        aria-controls={formId} aria-expanded={open} onClick={() => { setOpen(!open); setConfirmed(false); }}>
        {open ? copy.hide : copy.show}
      </Button>
      <form hidden={!open} id={formId} aria-label={copy.title} onSubmit={async event => {
        event.preventDefault();
        if (!canSubmit || submitting.current) return;
        submitting.current = true;
        setPending(true); setConfirmed(false);
        try {
          const request = retry ? attempt : { name: title, prompt: description, requestId: uuid() };
          setAttempt(request);
          setAccepted(await onGenerate(request));
        } finally {
          submitting.current = false;
          setPending(false);
        }
      }}>
        <fieldset disabled={disabled || pending} className="mt-3 min-w-0 space-y-3 text-xs">
          <label className="block">{copy.name} ({name.length}/60)
            <input className="mt-1 w-full rounded border p-2" required maxLength={60} value={name}
              onChange={event => { setName(event.target.value); setConfirmed(false); }} />
          </label>
          <label className="block">{copy.prompt} ({prompt.length}/2000)
            <textarea className="mt-1 block w-full rounded border p-2" required minLength={4} maxLength={2000}
              rows={5} placeholder={copy.example} value={prompt}
              onChange={event => { setPrompt(event.target.value); setConfirmed(false); }} />
          </label>
          {attempt && !pending && <p role="alert" className="text-amber-800">{copy.uncertain}</p>}
          <label className="flex items-start gap-2">
            <input type="checkbox" required checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />
            {copy.usage}
          </label>
          <Button type="submit" size="sm" disabled={!canSubmit}>{pending ? copy.pending : retry ? copy.retry : copy.create}</Button>
        </fieldset>
      </form>
    </>}
  </div>;
}
