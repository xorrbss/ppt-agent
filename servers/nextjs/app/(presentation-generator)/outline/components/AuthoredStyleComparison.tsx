"use client";

import { useState } from "react";

import {
  DEFAULT_AUTHORED_STYLE,
  type AuthoredStyleSummary,
} from "@/app/(presentation-generator)/services/api/authored";

const MAX_COMPARISON_STYLES = 3;
const HEX_COLOR = /^#[0-9a-f]{6}$/i;

function readableTextColor(background: string): string {
  const [red, green, blue] = [1, 3, 5].map((offset) => {
    const channel = Number.parseInt(background.slice(offset, offset + 2), 16) / 255;
    return channel <= 0.04045
      ? channel / 12.92
      : ((channel + 0.055) / 1.055) ** 2.4;
  });
  const luminance = red * 0.2126 + green * 0.7152 + blue * 0.0722;
  return luminance > 0.179 ? "#000000" : "#FFFFFF";
}

interface AuthoredStyleComparisonProps {
  styles: AuthoredStyleSummary[];
  comparisonText: string;
  selectedStyleId: string;
  onApply: (styleId: string) => void;
}

export default function AuthoredStyleComparison({
  styles,
  comparisonText,
  selectedStyleId,
  onApply,
}: AuthoredStyleComparisonProps) {
  // The catalogue normalizer can insert this fallback without a server entry.
  const candidates = styles.filter(
    (style) =>
      style !== DEFAULT_AUTHORED_STYLE &&
      HEX_COLOR.test(style.preview.bg) &&
      HEX_COLOR.test(style.preview.accent),
  );
  const [comparisonIds, setComparisonIds] = useState(() =>
    candidates.slice(0, MAX_COMPARISON_STYLES).map((style) => style.id),
  );

  if (candidates.length === 0) return null;

  return (
    <details className="mb-4 rounded-xl border border-slate-200 bg-white">
      <summary className="devax-focus cursor-pointer rounded-xl px-4 py-3 text-sm font-semibold text-slate-900">
        현재 입력으로 스타일 비교
      </summary>
      <div className="border-t border-slate-200 p-4">
        <p className="mb-4 text-sm leading-6 text-slate-600">
          최대 3개 스타일의 등록 색상을 같은 입력에 적용한 로컬 미리보기입니다.
          글꼴은 기본 표시 글꼴을 사용합니다. 실제 AI 생성 결과가 아닙니다.
        </p>
        <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,220px),1fr))] gap-4">
          {candidates.slice(0, MAX_COMPARISON_STYLES).map((_, index) => {
            const style = candidates.find(
              (candidate) => candidate.id === comparisonIds[index],
            );
            const isSelected = style?.id === selectedStyleId;

            return (
              <div
                key={index}
                className="flex min-w-0 flex-col gap-3 rounded-lg border border-slate-200 p-3"
              >
                <label className="grid gap-1 text-xs font-medium text-slate-700">
                  비교 스타일 {index + 1}
                  <select
                    className="devax-focus min-h-10 min-w-0 rounded-md border border-slate-300 bg-white px-2 text-sm text-slate-900"
                    value={style?.id ?? ""}
                    onChange={(event) => {
                      const styleId = event.target.value;
                      setComparisonIds((previous) =>
                        previous.map((id, slot) => (slot === index ? styleId : id)),
                      );
                    }}
                  >
                    <option value="">비교하지 않음</option>
                    {candidates.map((candidate) => (
                      <option
                        key={candidate.id}
                        value={candidate.id}
                        disabled={
                          candidate.id !== style?.id && comparisonIds.includes(candidate.id)
                        }
                      >
                        {candidate.name}
                      </option>
                    ))}
                  </select>
                </label>
                {style && (
                  <>
                    <div
                      role="region"
                      aria-label={`${style.name} 입력 미리보기`}
                      tabIndex={0}
                      className="devax-focus h-40 overflow-auto whitespace-pre-wrap break-words rounded-md border border-t-4 p-3 text-sm leading-6"
                      style={{
                        backgroundColor: style.preview.bg,
                        borderTopColor: style.preview.accent,
                        color: readableTextColor(style.preview.bg),
                      }}
                    >
                      {comparisonText}
                    </div>
                    <ul aria-label="등록 팔레트" className="flex flex-wrap gap-1.5">
                      {style.preview.palette
                        .filter((color) => HEX_COLOR.test(color))
                        .map((color) => (
                          <li
                            key={color}
                            aria-label={color}
                            title={color}
                            className="h-4 w-4 rounded border border-black/15"
                            style={{ backgroundColor: color }}
                          />
                        ))}
                    </ul>
                    <button
                      type="button"
                      aria-label={`${style.name} ${isSelected ? "적용됨" : "적용"}`}
                      disabled={isSelected}
                      onClick={() => onApply(style.id)}
                      className="devax-focus min-h-10 rounded-md border border-slate-300 px-3 text-sm font-semibold text-slate-800 hover:bg-slate-50 disabled:bg-slate-100 disabled:text-slate-600"
                    >
                      {isSelected ? "적용됨" : "이 스타일 적용"}
                    </button>
                  </>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </details>
  );
}
