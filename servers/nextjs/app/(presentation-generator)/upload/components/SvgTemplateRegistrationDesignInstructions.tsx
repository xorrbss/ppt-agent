"use client";

import { useId } from "react";
import { useLocale, useTranslations } from "next-intl";
import type { SvgTemplateRegistrationDesign } from "../../services/api/svg-templates";
import SvgTemplateDesignInstructions from "./SvgTemplateDesignInstructions";

export type SvgTemplateRegistrationDesignValue = {
  text: string;
  extract: boolean;
  skillProvider?: "codex";
};

export const initialSvgTemplateRegistrationDesign: SvgTemplateRegistrationDesignValue = {
  text: "",
  extract: false,
};

export function svgTemplateRegistrationDesignPayload(
  value: SvgTemplateRegistrationDesignValue,
): SvgTemplateRegistrationDesign {
  if (value.extract) return value.skillProvider
    ? { extractDesignSkill: true, skillProvider: value.skillProvider }
    : { extractDesignSkill: true };
  return value.text.trim() ? { designInstructions: { text: value.text, source: "user" } } : {};
}

export default function SvgTemplateRegistrationDesignInstructions({
  value,
  onChange,
  onImportingChange,
  importing,
  canExtract,
  referenceOnly,
  disabled,
}: {
  value: SvgTemplateRegistrationDesignValue;
  onChange: (value: SvgTemplateRegistrationDesignValue) => void;
  onImportingChange: (importing: boolean) => void;
  importing: boolean;
  canExtract: boolean;
  referenceOnly?: boolean;
  disabled: boolean;
}) {
  const t = useTranslations("svgTemplatePicker");
  const english = useLocale().startsWith("en");
  const extractionHelpId = useId();

  return <div className="mt-3 space-y-2">
    {!referenceOnly && <>
    <label className="flex gap-2 text-xs">
        <input
          type="checkbox"
          checked={value.extract}
          disabled={disabled || importing || (!canExtract && !value.extract)}
          aria-describedby={extractionHelpId}
          onChange={event => onChange({ text: value.text, extract: event.target.checked })}
        />
        {t("designInstructionsExtract")}
      </label>
      <p id={extractionHelpId} className="text-xs text-slate-600">{t("designInstructionsExtractHelp")}</p>
      {value.extract && <label className="flex items-center gap-2 text-xs">
        <input type="checkbox" disabled={disabled || importing || !canExtract}
          checked={value.skillProvider === "codex"}
          onChange={event => onChange(event.target.checked
            ? { ...value, skillProvider: "codex" }
            : { text: value.text, extract: true })} />
        {english ? "Use the connected Codex subscription for this extraction (Astra 6.3 High)"
          : "이번 추출에 연결된 Codex 구독 사용 (Astra 6.3 High)"}
      </label>}
    </>}
      <p role="status" className="text-xs text-slate-600">
      {!referenceOnly && value.extract ? t("extractRequested") : value.text.trim() ? t("instructionsProvided") : t("instructionsOptional")}
      </p>
    {!referenceOnly && !value.extract && !value.text.trim() && (
      <p className="text-xs text-slate-600">
        {english
          ? "This registers the layout without separate design instructions. To include them, enter text, import a Markdown file or select AI extraction above."
          : "이대로 진행하면 별도 디자인 지침 없이 양식만 등록됩니다. 지침을 추가하려면 직접 입력하거나 Markdown 파일을 가져오거나 위의 AI 추출을 선택하세요."}
      </p>
    )}
    {!referenceOnly && value.extract && value.text.trim() && (
      <p className="text-xs text-amber-800">
        {english
          ? "Your manual instructions are excluded from this request. Turn off AI extraction to use them."
          : "이번 요청에는 직접 입력하거나 가져온 지침이 포함되지 않습니다. 해당 지침을 사용하려면 AI 추출을 해제하세요."}
      </p>
    )}
    {(referenceOnly || !value.extract) ? <SvgTemplateDesignInstructions
      text={value.text}
      disabled={disabled}
      importing={importing}
      onChange={text => onChange({ ...value, text })}
      onImportingChange={onImportingChange}
    /> : null}
  </div>;
}
