import { useTranslations } from "next-intl";
import { isRecord } from "@/lib/guards";

type StatusKey =
  | "svgStatusAvailable" | "svgStatusUnavailable" | "svgStatusPassed" | "svgStatusFailed"
  | "svgStatusStale" | "svgStatusUnmeasured" | "svgStatusCurrent" | "svgStatusPartial"
  | "svgStatusFlagged" | "svgStatusClear";

const statusKeys: Record<string, StatusKey> = {
  available: "svgStatusAvailable", unavailable: "svgStatusUnavailable",
  passed: "svgStatusPassed", failed: "svgStatusFailed", stale: "svgStatusStale",
  unmeasured: "svgStatusUnmeasured", current: "svgStatusCurrent",
  partial: "svgStatusPartial", flagged: "svgStatusFlagged", clear: "svgStatusClear",
};

const deliveryKeys = [
  "cleanPages", "sourcePreservedWarnings", "layoutWarnings", "reviewWarnings",
  "fullContentFallbacks", "missingBodyPlaceholders", "unverifiedPages",
] as const;

export default function SvgQualityStatusSummary({ status }: { status: unknown }) {
  const t = useTranslations("presentationOperationCard");
  if (!isRecord(status)) return null;
  const value = (key: string) => {
    const domain = status[key];
    return t(statusKeys[String(isRecord(domain) ? domain.status : domain)] ?? "svgStatusUnavailable");
  };
  const fidelity = isRecord(status) ? status.currentArtifactFidelity : undefined;
  const fidelityStatus = fidelity && typeof fidelity === "object"
    ? (fidelity as Record<string, unknown>).status : undefined;
  const delivery = isRecord(status.deliveryPages) ? status.deliveryPages : undefined;
  return (
    <>
    <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-2 gap-y-1 text-blue-800" data-testid="svg-quality-status">
      <dt>{t("svgArtifactStatus")}</dt><dd>{value("artifact")}</dd>
      <dt>{t("svgMeasuredStatus")}</dt><dd>{value("measured")}</dd>
      <dt>{t("svgSemanticStatus")}</dt><dd>{value("semanticCurrent")}</dd>
      <dt>{t("svgDesignStatus")}</dt><dd>{value("designFindings")}</dd>
      {(fidelityStatus === "passed" || fidelityStatus === "failed") && <>
        <dt>{t("currentPptxReview")}</dt>
        <dd>{fidelityStatus === "passed" ? t("svgStatusPassed") : t("svgStatusCheckRequired")}</dd>
      </>}
    </dl>
    {delivery && <div className="mt-2" data-testid="svg-delivery-pages">
      <p className="font-medium">{t("svgDeliveryPagesTitle")}</p>
      <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-2 gap-y-1">
        {deliveryKeys.map((key) => {
          const group = delivery[key];
          if (!isRecord(group) || typeof group.pageCount !== "number" ||
              !Number.isInteger(group.pageCount) || group.pageCount < 0) return null;
          const pages = (Array.isArray(group.pageIndices) ? group.pageIndices : [])
            .filter((page): page is number => typeof page === "number" && Number.isInteger(page) && page >= 0)
            .map((page) => page + 1);
          return <div key={key} className="contents">
            <dt>{t(`svgDeliveryPages.${key}`)}</dt>
            <dd>{t("slidesCount", { count: group.pageCount })}
              {key !== "cleanPages" && pages.length > 0 && <span className="break-words">
                {" · "}{t("svgDeliveryPagePositions", { pages: pages.slice(0, 30).join(", ") })}
                {pages.length > 30 ? " …" : ""}
              </span>}
            </dd>
          </div>;
        })}
      </dl>
      <p className="mt-1 text-blue-800">{t("svgDeliveryPagesScope")}</p>
      {isRecord(delivery.missingBodyPlaceholders) &&
        typeof delivery.missingBodyPlaceholders.pageCount === "number" &&
        delivery.missingBodyPlaceholders.pageCount > 0 &&
        <p className="mt-1 font-medium text-amber-900" role="status">{t("svgDeliveryPlaceholderWarning")}</p>}
    </div>}
    </>
  );
}
