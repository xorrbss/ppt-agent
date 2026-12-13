"use client";

import { useEffect, useId, useRef, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import type { SvgTemplateDesignInstructions as Instructions } from "../../services/api/svg-templates";

export default function SvgTemplateDesignInstructions({
  text,
  onChange,
  onImportingChange,
  importing,
  disabled,
  source,
}: {
  text: string;
  onChange: (text: string) => void;
  onImportingChange: (importing: boolean) => void;
  importing: boolean;
  disabled: boolean;
  source?: Instructions["source"];
}) {
  const t = useTranslations("svgTemplatePicker");
  const english = useLocale().startsWith("en");
  const origin = source === "generated" ? (english ? "AI-generated style" : "AI 생성 스타일")
    : source === "improved" ? (english ? "AI-improved instructions" : "AI 개선 지침") : null;
  const help = source === "extracted" ? t("designInstructionsExtracted") : origin
    ? `${origin} · ${english ? "Review before publishing. Saved edits are attributed to you." : "발행 전에 검토하세요. 수정해 저장하면 사용자 작성으로 표시됩니다."}`
    : source === "user" ? (english ? "User-written instructions" : "사용자 작성 지침") : null;
  const helpId = useId();
  const [importFailed, setImportFailed] = useState(false);
  const importRequest = useRef(0);
  useEffect(() => () => { importRequest.current += 1; }, []);

  const importMarkdown = async (file: File) => {
    const request = ++importRequest.current;
    setImportFailed(false);
    onImportingChange(true);
    let imported: string | undefined;
    try {
      if (!/\.(?:md|markdown)$/i.test(file.name)) throw new Error("invalid_markdown_extension");
      const decoded = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
      if (!decoded.trim() || decoded.includes("\u0000")) throw new Error("invalid_markdown_text");
      imported = decoded;
    } catch {
      if (importRequest.current === request) setImportFailed(true);
    }
    if (importRequest.current !== request) return;
    onImportingChange(false);
    if (imported !== undefined) onChange(imported);
  };

  return <fieldset disabled={disabled || importing} className="space-y-2 text-xs disabled:opacity-60">
    <label className="block">
      {t("designInstructions")}
      <textarea
        aria-describedby={help ? helpId : undefined}
        className="mt-1 block w-full rounded border p-2"
        rows={5}
        value={text}
        onChange={event => { setImportFailed(false); onChange(event.target.value); }}
      />
    </label>
    {help ? <p id={helpId} className="text-slate-600">{help}</p> : null}
    <label className="block">
      {t("designInstructionsImport")}
      <input
        className="mt-1 block w-full"
        type="file"
        accept=".md,.markdown"
        onChange={event => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) void importMarkdown(file);
        }}
      />
    </label>
    {importFailed ? <p role="alert" className="text-rose-700">{t("designInstructionsImportFailed")}</p> : null}
  </fieldset>;
}
