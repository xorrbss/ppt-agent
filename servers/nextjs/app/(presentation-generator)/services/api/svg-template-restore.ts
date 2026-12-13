import { SvgTemplatesApi, type SvgTemplateCard, type SvgTemplateMode, type SvgTemplatePin } from "./svg-templates";
import { LanguageType, ToneType, VerbosityType, type PresentationConfig } from "../../upload/type";
import { parseDocumentCanvas } from "@/lib/document-canvas";
import type { SourceContentAdmissionSelection } from "@/store/slices/presentationGenUpload";
import { sameSvgTemplatePin } from "../../upload/utils/svgDesignSkillSelection";

const object = (value: unknown): Record<string, unknown> => value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
const own = (value: Record<string, unknown>, key: string) => Object.prototype.hasOwnProperty.call(value, key);
export function savedSvgTemplateSelection(settingsValue: unknown, themeValue: unknown): Pick<PresentationConfig, "svgTemplatePin" | "svgTemplateMode" | "svgTemplateFrameMap"> & { authoredStyle?: string } {
  const settings = object(settingsValue), theme = object(themeValue);
  const explicitStyle = settings.authored_style ?? settings.authoredStyle;
  // An explicit legacy choice, including "default", supersedes a stale theme pin.
  if (typeof explicitStyle === "string") return { authoredStyle: explicitStyle, svgTemplatePin: undefined, svgTemplateMode: undefined, svgTemplateFrameMap: undefined };
  const source = own(settings, "svg_template_pin") || own(settings, "svgTemplatePin") ? settings : theme;
  const raw = source.svg_template_pin ?? source.svgTemplatePin;
  const pin = object(raw), mode = source.svg_template_mode ?? source.svgTemplateMode;
  if (typeof pin.templateId !== "string" || typeof pin.revision !== "number" || !Number.isInteger(pin.revision) || pin.revision < 1 || typeof pin.digest !== "string" || !/^sha256:[a-f0-9]{64}$/.test(pin.digest) || (mode !== "free-design" && mode !== "template-redesign")) return { svgTemplatePin: undefined, svgTemplateMode: undefined, svgTemplateFrameMap: undefined };
  const mapValue = source.svg_template_frame_map ?? source.svgTemplateFrameMap;
  const map = object(mapValue);
  return { svgTemplatePin: pin as unknown as SvgTemplatePin, svgTemplateMode: mode as SvgTemplateMode,
    svgTemplateFrameMap: mapValue && Object.values(map).every(value => typeof value === "string") ? map as Record<string, string> : undefined };
}
export async function restoreSvgDesignSkillSelection(
  settingsValue: unknown,
  template?: SvgTemplateCard,
): Promise<Pick<PresentationConfig, "svgDesignSkillPin" | "svgDesignSkillName">> {
  const settings = object(settingsValue);
  const raw = settings.svg_design_skill_pin ?? settings.svgDesignSkillPin;
  if (raw == null) return { svgDesignSkillPin: undefined, svgDesignSkillName: undefined };

  const { templateId, revision, digest } = object(raw);
  if (typeof templateId !== "string" || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(templateId) ||
      typeof revision !== "number" || !Number.isInteger(revision) || revision < 1 ||
      typeof digest !== "string" || !/^sha256:[a-f0-9]{64}$/.test(digest)) {
    throw new Error("svg_design_skill_pin_mismatch");
  }
  const pin = { templateId, revision, digest };
  const card = template && sameSvgTemplatePin(template.pin ?? undefined, pin) ? template : (await SvgTemplatesApi.version(pin)).template;
  if (!sameSvgTemplatePin(card.pin ?? undefined, pin) || card.hasDesignSkill !== true) {
    throw new Error("svg_design_skill_pin_mismatch");
  }
  return { svgDesignSkillPin: pin, svgDesignSkillName: card.name };
}

export function templateRestoreConfig(selection: ReturnType<typeof savedSvgTemplateSelection>, settingsValue: unknown): PresentationConfig {
  const settings = object(settingsValue);
  const verbosityTouched = Object.values(VerbosityType).includes(settings.verbosity as VerbosityType);
  return { slides: String(settings.n_slides ?? 8), language: Object.values(LanguageType).includes(settings.language as LanguageType) ? settings.language as LanguageType : null, prompt: "", tone: Object.values(ToneType).includes(settings.tone as ToneType) ? settings.tone as ToneType : ToneType.Default, verbosity: Object.values(VerbosityType).includes(settings.verbosity as VerbosityType) ? settings.verbosity as VerbosityType : VerbosityType.Standard, instructions: typeof settings.instructions === "string" ? settings.instructions : "", includeTableOfContents: settings.include_table_of_contents === true, includeTitleSlide: settings.include_title_slide === true, webSearch: settings.web_search === true,
    verbosityTouched,
    commonHeaderMode: selection.svgTemplateMode === "template-redesign" ? "free" : "uniform", commonHeaderCoverException: false, aspectRatio: "16:9", codexGenerationPreset: null,
    svgTemplatePin: selection.svgTemplatePin, svgTemplateMode: selection.svgTemplateMode, svgTemplateFrameMap: selection.svgTemplateFrameMap };
}

/** Restore the owner-admitted source binding together with its selected template. */
export function savedSourceContentSelection(settingsValue: unknown, themeValue: unknown): {
  sourceContentMode: boolean; sourceContentAdmission: SourceContentAdmissionSelection | null;
} {
  const settings = object(settingsValue), theme = object(themeValue);
  const mode = settings.source_mode ?? settings.sourceMode ?? theme.sourceMode;
  if (mode !== "source_content_restyle") return { sourceContentMode: false, sourceContentAdmission: null };
  const pin = object(settings.source_content_manifest_pin ?? settings.sourceContentManifestPin ?? theme.sourceContentManifestPin);
  const policy = object(settings.content_policy ?? settings.contentPolicy ?? theme.contentPolicy);
  if (typeof pin.manifestId !== "string" || !pin.manifestId.trim() || typeof pin.digest !== "string"
    || !/^sha256:[a-f0-9]{64}$/.test(pin.digest) || typeof theme.sourceContentReferenceSnapshotId !== "string"
    || !theme.sourceContentReferenceSnapshotId.trim()) throw new Error("source_content_manifest_invalid");
  if (policy.text !== "verbatim" || policy.preserveAllTableCells !== true || policy.preserveAllChartValues !== true
    || policy.preserveAllImageOccurrences !== true || policy.preserveSourceOrder !== true
    || policy.preserveSourceSlideCount !== true || policy.allowSlideExpansion !== false
    || policy.allowSummarization !== false || policy.overflowPolicy !== "same_page_recompose_or_fail") {
    throw new Error("source_content_preservation_policy_required");
  }
  return { sourceContentMode: true, sourceContentAdmission: {
    manifestPin: { manifestId: pin.manifestId, digest: pin.digest as `sha256:${string}` },
    referenceSnapshotId: theme.sourceContentReferenceSnapshotId,
    ...(theme.sourceContentDocumentCanvas ? { documentCanvas: parseDocumentCanvas(theme.sourceContentDocumentCanvas) } : {}),
  } };
}

export { savedSvgTemplateCanvas, templateSourceCanvasSelector } from "./svg-template-canvas";
