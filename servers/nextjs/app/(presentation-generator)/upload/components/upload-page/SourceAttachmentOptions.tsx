import type { SourceContentAnalysisSummary } from "../../../services/api/source-content/contract";
import { useUploadComposerCopy } from "./useUploadComposerCopy";

type SourceAttachmentOptionsProps = {
  canPreserve: boolean;
  preserving: boolean;
  rewriting: boolean;
  onSelect: (preserve: boolean) => void;
};

export function SourceAttachmentOptions({
  canPreserve, preserving, rewriting, onSelect,
}: SourceAttachmentOptionsProps) {
  const copy = useUploadComposerCopy();
  return (
    <fieldset className="mt-4 min-w-0 text-sm">
      <legend className="font-medium text-slate-800">{copy.role}</legend>
      {!canPreserve && (
        <p className="mt-1 text-sm text-slate-600" role="status">{copy.referenceOnly}</p>
      )}
      <div className={canPreserve ? "mt-2 grid gap-2 sm:grid-cols-2" : "mt-2"}>
        {(canPreserve ? [true, false] : [false]).map((preserve) => (
          <label key={String(preserve)} className="flex cursor-pointer items-start gap-2 rounded-xl border border-slate-200 p-3 has-[:checked]:border-violet-400 has-[:checked]:bg-violet-50/50">
            <input
              type="radio"
              name="attachment-role"
              value={preserve ? "preserve" : "reference"}
              checked={preserve ? preserving : rewriting}
              onChange={() => onSelect(preserve)}
              className="devax-focus mt-1 shrink-0 accent-violet-700"
              data-testid={preserve ? "source-content-mode-checkbox" : "source-content-rewrite"}
            />
            <span>
              <span className="block font-medium text-slate-900">{preserve ? copy.preserve : copy.rewrite}</span>
              <span className="mt-1 block text-xs leading-5 text-slate-600">
                {preserve ? copy.preserveHint : copy.rewriteHint}
              </span>
            </span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}

export function SourceAnalysisStatus({
  summary, analyzing, showWarnings = true, masterPaused = false,
}: {
  summary: SourceContentAnalysisSummary | null;
  analyzing: boolean;
  showWarnings?: boolean;
  masterPaused?: boolean;
}) {
  const copy = useUploadComposerCopy();
  return (
    <div role="status" className="mt-2 space-y-1 text-sm leading-5 text-slate-600" data-testid="source-content-selection-summary">
      {analyzing ? <p>{copy.analyzing}</p> : !summary ? <p>{copy.beforeAnalysis}</p> : (
        <div data-testid="source-content-analysis-summary">
          <p className="font-medium text-slate-800">{copy.analyzed}</p>
          <dl className="flex flex-wrap gap-x-4 gap-y-1">
            {[
              [copy.pages, summary.sourceUnits], [copy.text, summary.textBlocks],
              [copy.tables, summary.tables], [copy.images, summary.imageOccurrences],
              [copy.charts, summary.charts], [copy.fallback, summary.rasterFallbackBlocks],
            ].map(([label, count]) => (
              <div key={label} className="flex gap-1"><dt>{label}</dt><dd className="font-semibold">{count}</dd></div>
            ))}
          </dl>
          {showWarnings && summary.charts > 0 && <p className="text-amber-800">{copy.chartWarning}</p>}
          {showWarnings && summary.rasterFallbackBlocks > 0 && <p className="text-amber-800">{copy.fallbackWarning}</p>}
        </div>
      )}
      {masterPaused && <p>{copy.masterPaused}</p>}
    </div>
  );
}
