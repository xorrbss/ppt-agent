"use client";

import { useSearchParams } from "next/navigation";
import React, { useEffect, useState } from "react";

type Sample = { id: string; title: string; data: string };

function parseSamples(text: string): Sample[] {
  const input = JSON.parse(text);
  if (!input || typeof input !== "object" || Array.isArray(input)) throw new Error();
  const entries = Object.entries(input);
  if (!entries.length) throw new Error();
  return entries.map(([id, record]) => {
    if (
      !id.trim() || !record || typeof record !== "object" || Array.isArray(record) ||
      !("title" in record) || typeof record.title !== "string" || !record.title.trim()
    ) throw new Error();
    return { id, title: record.title, data: JSON.stringify(record) };
  });
}

export function LocalPromptSamples({
  prompt, onApply,
}: {
  prompt: string;
  onApply: (prompt: string, count: number) => void;
}) {
  const enabled = useSearchParams()?.get("samples") === "1";
  const [local, setLocal] = useState(false);
  const [samples, setSamples] = useState<Sample[]>([]);
  const [selected, setSelected] = useState<Sample[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);

  useEffect(() => {
    setLocal(["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname));
  }, []);

  if (!enabled || !local) return null;

  async function load(file: File) {
    setLoading(true);
    setSamples([]);
    setSelected([]);
    setError(false);
    try {
      if (file.size > 1024 * 1024) throw new Error();
      setSamples(parseSamples(await file.text()));
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }

  function apply() {
    if (prompt && !window.confirm("현재 입력한 내용을 선택한 샘플로 바꿀까요?")) return;
    onApply([
      `아래 자료를 순서대로 자료당 한 장씩 총 ${selected.length}장의 슬라이드로 만들어 주세요. 표지와 목차는 제외하고 원문의 문구, 수치, 단위, 표와 항목 간 관계를 유지해 주세요.`,
      ...selected.map(({ data }, i) => `슬라이드 ${i + 1}\n${data}`),
    ].join("\n\n"), selected.length);
  }

  return (
    <details open className="mb-3 rounded-lg border border-slate-200 p-3 text-sm text-slate-700">
      <summary className="cursor-pointer font-medium">로컬 샘플 불러오기</summary>
      <input
        className="my-2 block w-full text-xs"
        type="file"
        accept=".json,application/json"
        aria-label="샘플 JSON 파일"
        disabled={loading}
        onChange={({ currentTarget }) => {
          const file = currentTarget.files?.[0];
          currentTarget.value = "";
          if (file) void load(file);
        }}
      />
      {error && <p role="alert">제목이 있는 샘플을 ID별로 담은 JSON 파일(1MB 이하)을 선택해 주세요.</p>}
      {samples.length > 0 && (
        <>
          <p className="text-xs">선택한 순서대로 입력합니다. 적용하면 일반 초안으로 저장됩니다.</p>
          <div className="my-2 max-h-44 overflow-y-auto">
            {samples.map((sample) => {
              const index = selected.indexOf(sample);
              return (
                <label key={sample.id} className="flex cursor-pointer items-center gap-2 py-1">
                  <input
                    type="checkbox"
                    checked={index >= 0}
                    onChange={() => setSelected((items) => items.includes(sample)
                      ? items.filter((item) => item !== sample)
                      : [...items, sample])}
                  />
                  <span className="truncate">
                    {index >= 0 && `${index + 1}장 · `}#{sample.id} {sample.title}
                  </span>
                </label>
              );
            })}
          </div>
          <button type="button" disabled={!selected.length} onClick={apply}
            className="rounded-md bg-slate-800 px-3 py-1.5 text-white disabled:opacity-40">
            선택한 {selected.length}건 적용
          </button>
        </>
      )}
    </details>
  );
}
