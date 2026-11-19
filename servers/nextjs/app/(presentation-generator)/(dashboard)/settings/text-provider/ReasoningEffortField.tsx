import React from "react";

export const OPENAI_REASONING_EFFORT_FIELD = "OPENAI_REASONING_EFFORT";
// An unset value is sent as "medium" by the server, so the page shows the same.
export const DEFAULT_OPENAI_REASONING_EFFORT = "medium";

const EFFORT_OPTIONS = [
  { value: "low", label: "낮음 (low) · 빠르고 저렴" },
  { value: "medium", label: "보통 (medium) · 기본" },
  { value: "high", label: "높음 (high) · 느리고 비용 증가" },
] as const;

interface ReasoningEffortFieldProps {
  value: string;
  onInputChange: (value: string | boolean, field: string) => void;
}

const ReasoningEffortField = ({ value, onInputChange }: ReasoningEffortFieldProps) => {
  const selected = EFFORT_OPTIONS.some((option) => option.value === value)
    ? value
    : DEFAULT_OPENAI_REASONING_EFFORT;
  return (
    <div className="w-full sm:w-[262px]">
      <label
        htmlFor="openai-reasoning-effort"
        className="block text-sm font-medium text-gray-700 mb-3"
      >
        추론 강도
      </label>
      <select
        id="openai-reasoning-effort"
        value={selected}
        onChange={(event) =>
          onInputChange(event.target.value, OPENAI_REASONING_EFFORT_FIELD)
        }
        className="w-full h-11 px-3 py-2 outline-none border border-zinc-200 rounded-lg bg-white text-sm font-medium text-gray-900 focus:ring-2 focus:ring-zinc-900/10 focus:border-zinc-400 transition-colors hover:border-gray-400"
      >
        {EFFORT_OPTIONS.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </div>
  );
};

export default ReasoningEffortField;
