import type { SvgTemplatePin } from "../../services/api/svg-templates";
import type { PresentationConfig } from "../type";

export function sameSvgTemplatePin(left?: SvgTemplatePin, right?: SvgTemplatePin): boolean {
  return Boolean(left && right && left.templateId === right.templateId &&
    left.revision === right.revision && left.digest === right.digest);
}

export function svgDesignSkillConflict(config: Pick<PresentationConfig,
  "svgDesignSkillPin" | "svgTemplatePin" | "svgDesignReferenceSnapshotId" | "svgDesignReferencePending"
>, raster = false) {
  if (!config.svgDesignSkillPin) return undefined;
  if (raster) return "rasterConflict";
  if (config.svgDesignReferenceSnapshotId || config.svgDesignReferencePending) return "referenceConflict";
  if (config.svgTemplatePin && !sameSvgTemplatePin(config.svgDesignSkillPin, config.svgTemplatePin)) {
    return "templateConflict";
  }
  return undefined;
}
