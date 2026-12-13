"use client";

import { NotebookPen, PenLine, Sparkles, Wand2 } from "lucide-react";
import type { ComponentType } from "react";

interface WorkspaceSuggestion {
  id: string;
  Icon: ComponentType<{ className?: string }>;
  iconClassName: string;
  /** Seeded into the composer rather than sent, so the user can edit first. */
  prompt: string;
}

const SUGGESTIONS: WorkspaceSuggestion[] = [
  {
    id: "generate",
    Icon: Wand2,
    iconClassName: "text-violet-600",
    prompt: "핵심 메시지가 드러나도록 본문 정리하기",
  },
  {
    id: "improve",
    Icon: Sparkles,
    iconClassName: "text-blue-600",
    prompt: "본문의 흐름을 자연스럽게 다듬기",
  },
  {
    id: "rewrite",
    Icon: PenLine,
    iconClassName: "text-emerald-600",
    prompt: "이 내용을 전문적으로 다시 작성하기",
  },
  {
    id: "notes",
    Icon: NotebookPen,
    iconClassName: "text-amber-600",
    prompt: "본문을 읽기 쉽게 짧은 문장으로 나누기",
  },
];

interface WorkspaceSuggestionsProps {
  disabled?: boolean;
  wholeDeck?: boolean;
  collapsed?: boolean;
  onSelect: (prompt: string) => void;
}

export function WorkspaceSuggestions({
  disabled = false,
  wholeDeck = false,
  collapsed = false,
  onSelect,
}: WorkspaceSuggestionsProps) {
  return (
    <details open={!collapsed} className="mb-2 mt-3" data-testid="workspace-suggestions">
      <summary className="mb-2 cursor-pointer text-xs font-medium text-slate-600">
        {wholeDeck ? "전체 수정 추천" : "페이지 수정 추천"}
      </summary>
      <div className="flex flex-wrap gap-1.5">
        {SUGGESTIONS.map(({ id, Icon, iconClassName, prompt }) => (
          <button
            key={id}
            type="button"
            disabled={disabled}
            onClick={() => onSelect(prompt)}
            data-testid={`workspace-suggestion-${id}`}
            className="flex items-center gap-3 rounded-xl border border-slate-200 bg-white px-3 py-2 text-left transition-colors hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Icon className={`h-3.5 w-3.5 shrink-0 ${iconClassName}`} />
            <span className="text-xs text-slate-700">{prompt}</span>
          </button>
        ))}
      </div>
    </details>
  );
}
