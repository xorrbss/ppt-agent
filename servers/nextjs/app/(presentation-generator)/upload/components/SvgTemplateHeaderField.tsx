"use client";
import { useTranslations } from "next-intl";
import type { SvgTemplateHeaderField as HeaderField } from "../../services/api/svg-templates";

const keys: HeaderField["key"][] = ["fixed", "title", "governing", "chapter_number", "chapter_title", "breadcrumb", "breadcrumb_number", "requirement_id", "page_number", "section_number"];

export default function SvgTemplateHeaderField({ value, disabled, onChange, runCounts = [] }: {
  value?: HeaderField; disabled: boolean; onChange: (field?: HeaderField) => void; runCounts?: number[];
}) {
  const t = useTranslations("svgTemplatePicker");
  return <div className="ml-5 flex flex-wrap items-center gap-2">
    <label className="text-xs">{t("headerFieldRole")}<select className="ml-2 rounded border p-1" disabled={disabled} value={value?.key ?? "auto"} onChange={event => {
      const key = event.target.value;
      const keepFormats = value?.key !== "fixed" && value?.key !== "governing" && key !== "governing";
      onChange(key === "auto" ? undefined : key === "fixed" ? { key } : { ...(keepFormats ? value : undefined), key: key as HeaderField["key"], hide_when_missing: key === "governing" ? true : keepFormats && value?.key ? value.hide_when_missing : true });
    }}>
      <option value="auto">{t("headerFieldAuto")}</option>
      {keys.map(key => <option key={key} value={key}>{t(`headerField_${key}`)}</option>)}
    </select></label>
    {value && value.key !== "fixed" && !value.run_templates ? <label className="text-xs">{t("headerFieldFormat")}<input className="ml-2 w-64 rounded border p-1" disabled={disabled} maxLength={500} value={value.text_template ?? ""} placeholder={`{${value.key}}`} onChange={event => onChange({ ...value, text_template: event.target.value || null })} /></label> : null}
    {value && value.key !== "fixed" && runCounts.reduce((sum, count) => sum + count, 0) > 1 ? <label className="flex gap-2 text-xs"><input type="checkbox" disabled={disabled} checked={!!value.run_templates} onChange={event => onChange({ ...value, text_template: null, run_templates: event.target.checked ? Array.from({ length: runCounts.reduce((sum, count) => sum + count, 0) }, (_, index) => index === 0 ? `{${value.key}}` : "") : null })} />{t("headerRunStyles")}</label> : null}
    {value && value.key !== "fixed" && value.run_templates ? <div className="w-full space-y-1"><p className="text-xs text-slate-600">{t("headerRunHelp")}</p>{value.run_templates.map((pattern, index) => <label key={index} className="block text-xs">{t("headerRunFormat", { index: index + 1 })}<input className="ml-2 w-64 rounded border p-1" disabled={disabled} maxLength={500} value={pattern} onChange={event => onChange({ ...value, run_templates: value.run_templates!.map((item, at) => at === index ? event.target.value : item) })} /></label>)}</div> : null}
    {value && value.key !== "fixed" ? <label className="flex gap-2 text-xs"><input type="checkbox" disabled={disabled || value.key === "governing"} checked={value.key === "governing" || (value.hide_when_missing ?? false)} onChange={event => onChange({ ...value, hide_when_missing: event.target.checked })} />{t("headerHideWhenMissing")}</label> : null}
    {value?.key === "requirement_id" ? <p className="text-xs text-slate-600">{t("headerFieldRequirementHint")}</p> : null}
    {value?.key === "governing" ? <p className="text-xs text-slate-600">{t("headerFieldGoverningHint")}</p> : null}
  </div>;
}
