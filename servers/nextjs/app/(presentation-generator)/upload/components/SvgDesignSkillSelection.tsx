"use client";

import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import type { SvgTemplateCard, SvgTemplatePin } from "../../services/api/svg-templates";
import { parseDocumentCanvas } from "@/lib/document-canvas";
import type { PresentationConfig } from "../type";
import { sameSvgTemplatePin, svgDesignSkillConflict } from "../utils/svgDesignSkillSelection";

export function matchesTemplatePin(pin: SvgTemplatePin | null, id: string): pin is SvgTemplatePin {
  return !!pin && pin.templateId === id && Number.isSafeInteger(pin.revision) && pin.revision > 0 &&
    typeof pin.digest === "string" && /^sha256:[a-f0-9]{64}$/.test(pin.digest);
}

// Historical versions can have a newer catalog head. Only list and publication responses must match it.
export function validTemplateCard(card: SvgTemplateCard, requireHead = false): boolean {
  if (!card || typeof card.templateId !== "string" || !card.templateId.trim() ||
      typeof card.name !== "string" || !card.name.trim() ||
      (card.provider !== "user" && card.provider !== "builtin") ||
      (card.kind !== "framed" && card.kind !== "style") ||
      !["analyzing", "review-required", "ready", "failed", "archived"].includes(card.registrationState) ||
      !Array.isArray(card.supportedModes) || !card.supportedModes.includes(card.defaultMode) ||
      !card.supportedModes.every(mode => mode === "free-design" || (card.kind === "framed" && mode === "template-redesign")) ||
      (card.previewUrl != null && typeof card.previewUrl !== "string") ||
      (card.headRevision !== undefined && (!Number.isSafeInteger(card.headRevision) || card.headRevision < 0))) return false;
  if (card.sourceCanvas != null) {
    try { parseDocumentCanvas(card.sourceCanvas); } catch { return false; }
  }
  if (card.pin === null) return card.registrationState !== "ready" && (!requireHead || !card.headRevision);
  return matchesTemplatePin(card.pin, card.templateId) &&
    (card.headRevision === undefined || (requireHead ? card.pin.revision === card.headRevision : card.pin.revision <= card.headRevision));
}

interface SelectionProps {
  config: PresentationConfig;
  onConfigChange: (key: keyof PresentationConfig, value: unknown) => void;
}

export function SvgDesignSkillCardAction({ card, config, onConfigChange, disabled }: SelectionProps & {
  card: SvgTemplateCard;
  disabled: boolean;
}) {
  const t = useTranslations("svgDesignSkill");
  const pin = card.pin;
  if (card.registrationState !== "ready" || card.hasDesignSkill !== true || !pin ||
      !matchesTemplatePin(pin, card.templateId) || (card.headRevision !== undefined && card.headRevision !== pin.revision)) return null;

  const selected = sameSvgTemplatePin(config.svgDesignSkillPin, pin);
  return <Button type="button" variant="outline" size="sm" disabled={disabled} aria-pressed={selected}
    onClick={() => {
      onConfigChange("svgDesignSkillPin", { templateId: pin.templateId, revision: pin.revision, digest: pin.digest });
      onConfigChange("svgDesignSkillName", card.name);
    }}>
    {t("choose")}
  </Button>;
}

export function SvgDesignSkillSelection({ config, onConfigChange }: SelectionProps) {
  const t = useTranslations("svgDesignSkill");
  if (!config.svgDesignSkillPin) return null;

  const conflict = svgDesignSkillConflict(config);
  return <div className="space-y-2 rounded-lg bg-slate-50 p-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="text-sm font-medium">{t("selected", { name: config.svgDesignSkillName ?? t("fallbackName") })}</p>
      <Button type="button" variant="ghost" size="sm" onClick={() => {
        onConfigChange("svgDesignSkillPin", undefined);
        onConfigChange("svgDesignSkillName", undefined);
      }}>{t("clear")}</Button>
    </div>
    {conflict ? <p role="alert" className="text-xs text-amber-800">{t(conflict)}</p> : null}
  </div>;
}
