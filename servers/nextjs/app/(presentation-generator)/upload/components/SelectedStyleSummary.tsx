"use client";

import { useEffect, useId, useState } from "react";
import { ChevronDown } from "lucide-react";
import { useTranslations } from "next-intl";
import { useSelector } from "react-redux";

import AuthoredStylesApi, {
  canonicalAuthoredStyleId,
  DEFAULT_AUTHORED_STYLE,
  type AuthoredStyleSummary,
} from "../../services/api/authored";
import type { RootState } from "@/store/store";
import type { PresentationConfig } from "../type";

interface SelectedStyleSummaryProps {
  expanded: boolean;
  onChange: () => void;
  config?: Pick<
    PresentationConfig,
    | "svgTemplatePin"
    | "svgTemplateMode"
    | "svgTemplateName"
    | "svgTemplateKind"
    | "svgDesignSkillPin"
    | "svgDesignSkillName"
    | "svgDesignReferenceSnapshotId"
    | "svgDesignReferencePending"
  >;
}

export default function SelectedStyleSummary({
  expanded,
  onChange,
  config: currentConfig,
}: SelectedStyleSummaryProps) {
  const t = useTranslations("upload");
  const tTemplate = useTranslations("svgTemplatePicker");
  const tSkill = useTranslations("svgDesignSkill");
  const tReference = useTranslations("uploadExtras");
  const titleId = useId();
  const {
    authoredStyle,
    companyStandard,
    config: storedConfig,
    sourceContentMode,
    svgTemplateSelection,
  } = useSelector((state: RootState) => state.pptGenUpload);
  const config = currentConfig ?? storedConfig;
  const [styles, setStyles] = useState<AuthoredStyleSummary[] | null>(null);
  const [stylesFailed, setStylesFailed] = useState(false);

  const savedTemplate = config?.svgTemplatePin && config.svgTemplateMode ? {
    name: config.svgTemplateName ?? tTemplate("savedTemplateName"),
    kind: config.svgTemplateKind ?? "framed",
    mode: config.svgTemplateMode,
  } : null;
  const template = svgTemplateSelection ?? savedTemplate;
  let activeDesign: { name: string; description?: string } | undefined;
  if (config?.svgDesignSkillPin) {
    activeDesign = {
      name: tSkill("selected", { name: config.svgDesignSkillName ?? tSkill("fallbackName") }),
    };
  } else if (template) {
    activeDesign = {
      name: template.name,
      description: template.kind === "framed"
        ? tTemplate(template.mode === "template-redesign" ? "modeTemplateRedesign" : "modeFreeDesign")
        : tTemplate("summaryKindStyle"),
    };
  } else if (companyStandard && !sourceContentMode) {
    activeDesign = { name: companyStandard.name, description: t("simplify.useCompanyTemplate") };
  } else if (config?.svgDesignReferencePending) {
    activeDesign = { name: tReference("svgReferenceRegistrationRequired") };
  } else if (config?.svgDesignReferenceSnapshotId) {
    activeDesign = { name: tReference("svgReferenceRegistered") };
  }
  const loading = !activeDesign && styles === null;

  useEffect(() => {
    if (!loading) return;
    let cancelled = false;
    setStylesFailed(false);

    AuthoredStylesApi.getStyles()
      .then((nextStyles) => {
        if (cancelled) return;
        setStyles(nextStyles);
      })
      .catch(() => {
        if (!cancelled) {
          setStylesFailed(true);
          setStyles([]);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [loading]);

  const styleId = canonicalAuthoredStyleId(styles ?? [], authoredStyle || DEFAULT_AUTHORED_STYLE.id);
  const selectedStyle = styles?.find((style) => style.id === styleId) ?? (
    styleId === DEFAULT_AUTHORED_STYLE.id ? DEFAULT_AUTHORED_STYLE : undefined
  );
  const design = activeDesign ?? (stylesFailed ? {
    name: tTemplate("catalogUnavailable"),
    description: undefined,
  } : styles?.length === 0 ? {
    name: tTemplate(sourceContentMode ? "selectRegisteredDesign" : "automaticDesign"),
    description: tTemplate(sourceContentMode ? "sourceRequiresDesign" : "noBuiltInStyles"),
  } : {
    name: loading ? t("simplifyStyleLoading") : selectedStyle?.name ?? styleId,
    description: loading ? undefined : selectedStyle?.description,
  });

  return (
    <section
      aria-labelledby={titleId}
      className="devax-panel flex flex-wrap items-center justify-between gap-3 px-3 py-2.5"
      data-testid="selected-style-summary"
    >
      <div className="min-w-0 flex-1">
        <h2 id={titleId} className="text-xs font-medium text-[var(--devax-muted)]">
          {t("simplifyStyleLabel")}
        </h2>
        <p className="break-words text-sm font-semibold" aria-live="polite">
          {sourceContentMode && <span>{tTemplate("sourceRedesign")} · </span>}
          {design.name}
        </p>
        {design.description ? (
          <p className="break-words text-xs text-[var(--devax-muted)]">{design.description}</p>
        ) : null}
      </div>
      <button
        id="upload-design-toggle"
        type="button"
        onClick={onChange}
        aria-expanded={expanded}
        aria-controls="authored-style-catalog"
        className="devax-btn devax-btn--sm group shrink-0"
        data-testid="change-authored-style"
      >
        {expanded ? t("simplifyStyleDone") : t("simplifyStyleChange")}
        <ChevronDown className="size-4 group-aria-expanded:rotate-180" aria-hidden="true" />
      </button>
    </section>
  );
}
