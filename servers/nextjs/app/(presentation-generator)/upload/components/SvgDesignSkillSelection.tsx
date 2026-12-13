"use client";

import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import type { SvgTemplateCard } from "../../services/api/svg-templates";
import type { PresentationConfig } from "../type";
import { sameSvgTemplatePin, svgDesignSkillConflict } from "../utils/svgDesignSkillSelection";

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
  if (card.registrationState !== "ready" || card.hasDesignSkill !== true || !pin) return null;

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
