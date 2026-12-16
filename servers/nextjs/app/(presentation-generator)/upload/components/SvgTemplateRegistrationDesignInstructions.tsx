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
    {(referenceOnly || !value.extract) ? <SvgTemplateDesignInstructions
      text={value.text}
      disabled={disabled}
      importing={importing}
      onChange={text => onChange({ ...value, text })}
      onImportingChange={onImportingChange}
    /> : null}
  </div>;
}
