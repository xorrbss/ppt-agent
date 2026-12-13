"use client";

import { useId } from "react";
import { useTranslations } from "next-intl";
import type { SvgTemplateRegistrationDesign } from "../../services/api/svg-templates";
import SvgTemplateDesignInstructions from "./SvgTemplateDesignInstructions";

export type SvgTemplateRegistrationDesignValue = {
  text: string;
  extract: boolean;
};

export const initialSvgTemplateRegistrationDesign: SvgTemplateRegistrationDesignValue = {
  text: "",
  extract: false,
};

export function svgTemplateRegistrationDesignPayload(
  value: SvgTemplateRegistrationDesignValue,
): SvgTemplateRegistrationDesign {
  if (value.extract) return { extractDesignSkill: true };
  return value.text.trim() ? { designInstructions: { text: value.text, source: "user" } } : {};
}

export default function SvgTemplateRegistrationDesignInstructions({
  value,
  onChange,
  onImportingChange,
  importing,
  canExtract,
  disabled,
}: {
  value: SvgTemplateRegistrationDesignValue;
  onChange: (value: SvgTemplateRegistrationDesignValue) => void;
  onImportingChange: (importing: boolean) => void;
  importing: boolean;
  canExtract: boolean;
  disabled: boolean;
}) {
  const t = useTranslations("svgTemplatePicker");
  const extractionHelpId = useId();

  return <div className="mt-3 space-y-2">
    <label className="flex gap-2 text-xs">
      <input
        type="checkbox"
        checked={value.extract}
        disabled={disabled || importing || (!canExtract && !value.extract)}
        aria-describedby={extractionHelpId}
        onChange={event => onChange({ ...value, extract: event.target.checked })}
      />
      {t("designInstructionsExtract")}
    </label>
    <p id={extractionHelpId} className="text-xs text-slate-600">{t("designInstructionsExtractHelp")}</p>
    {!value.extract ? <SvgTemplateDesignInstructions
      text={value.text}
      disabled={disabled}
      importing={importing}
      onChange={text => onChange({ ...value, text })}
      onImportingChange={onImportingChange}
    /> : null}
  </div>;
}
