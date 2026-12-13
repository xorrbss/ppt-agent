"use client";

import { Download, ArrowUpRight } from "lucide-react";
import { useId, useRef, useState } from "react";
import { useLocale, useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useExportArtifactDownload, useWorkspaceExportDownloadView } from "../../workspace/WorkspaceExportDownloads";

import { useExportUnavailable, type ExportFormat } from "../../workspace/exportAvailability";

type ExportResult = NonNullable<ReturnType<typeof useWorkspaceExportDownloadView>>["results"][number];

function ExportResultRow({ result, blocked, unavailableId, onExport }: {
  result: ExportResult;
  unavailableId?: string;
  blocked: boolean;
  onExport: () => void;
}) {
  const view = useWorkspaceExportDownloadView();
  const { artifact, latest, kind } = result;
  const format = kind === "export.pdf" ? "PDF" : "PPTX";
  const ko = useLocale().startsWith("ko");
  const t = useTranslations("presentationOperationCard");
  const current = view?.confirmed && view.currentRevision !== undefined;
  const stale = artifact && current && artifact.sourceRevision !== view?.currentRevision;
  const download = useExportArtifactDownload(current && !stale ? artifact : undefined);
  const failed = ["failed", "dead_letter", "deadline_exceeded"].includes(latest.status);
  const retryBlocked = failed && latest.retryable === false &&
    (latest.expectedRevision === undefined || latest.expectedRevision === view?.currentRevision);
  const unavailable = latest.status === "succeeded" && latest.operationId !== artifact?.operationId;
  if (!artifact && !failed && !unavailable) return null;
  return <section aria-label={format} className="space-y-2 border-t pt-3 text-xs">
    <p className="font-medium">{format}</p>
    {failed && <p role="status">{ko ? "최근 내보내기에 실패했습니다." : "The last export failed."}</p>}
    {unavailable && <p role="status">{ko ? "최근 파일을 받을 수 없습니다." : "The latest file is unavailable."}</p>}
    {artifact && <p className="break-all text-slate-600">
      {latest.operationId !== artifact.operationId && (ko ? "이전 내보내기 · " : "Previous export · ")}
      {artifact.fileName}{t("sourceRevisionSuffix", { revision: artifact.sourceRevision })}
    </p>}
    {stale && <p>{t("staleArtifact")}</p>}
    {download.expired && <p role="status">{t("exportExpired")}</p>}
    {download.failed && <p role="alert">{ko ? "파일을 확인하거나 다운로드할 수 없습니다." : "The file could not be verified or downloaded."}</p>}
    <div className="flex flex-wrap gap-2">
      {artifact && !stale && !download.expired && <Button type="button" size="sm" variant="outline"
        data-testid="recent-export-download" disabled={!current || download.downloading}
        onClick={() => void download.download()}>
        {format} {download.downloading ? (ko ? "파일 확인 중" : "Verifying file") :
          download.failed ? (ko ? "다운로드 재시도" : "Retry download") : t("download")}
      </Button>}
      {!retryBlocked && (stale || failed || unavailable || download.expired || download.failed) &&
      <Button type="button" size="sm" variant="outline" disabled={!current || blocked || !!unavailableId || download.downloading}
        aria-describedby={unavailableId}
          onClick={onExport}>
          {format} {ko ? "최신 저장본 다시 내보내기" : "Export latest saved version again"}
        </Button>}
    </div>
  </section>;
}

interface ExportMenuProps {
  exportDisabled: boolean;
  workspaceCommandsEnabled: boolean;
  onExportPptx: () => Promise<void>;
  onExportPdf: () => Promise<void>;
  /** Includes the server's per-format export restrictions when available. */
  presentation?: unknown;
  /** An export operation for this presentation is already running or queued. */
  exportOperationInFlight?: boolean;
}

const ExportMenu = ({
  exportDisabled,
  workspaceCommandsEnabled,
  onExportPptx,
  onExportPdf,
  presentation,
  exportOperationInFlight = false,
}: ExportMenuProps) => {
  const t = useTranslations("exportMenu");
  const tOperation = useTranslations("presentationOperationCard");
  const ko = useLocale().startsWith("ko");
  const exportView = useWorkspaceExportDownloadView();
  const [open, setOpen] = useState(false);
  const submissionPending = useRef(false);
  const [submitting, setSubmitting] = useState(false);
  const statusId = useId();
  const pdfUnavailableId = useId();
  const pptxUnavailableId = useId();
  const exportTriggerRef = useRef<HTMLButtonElement>(null);
  const closeExportOptions = () => {
    setOpen(false);
    requestAnimationFrame(() => exportTriggerRef.current?.focus());
  };

  const { pdf: pdfReason, pptx: pptxReason } = useExportUnavailable(presentation, exportView?.pdfUnavailable);
  const runExport = async (format: ExportFormat) => {
    if (blocked || submissionPending.current || (format === "pdf" ? pdfReason : pptxReason)) return;
    const run = format === "pdf" ? onExportPdf : onExportPptx;
    closeExportOptions();
    submissionPending.current = true;
    setSubmitting(true);
    try {
      await run();
    } catch {
      // The workspace shows the durable request error and retry action.
    } finally {
      submissionPending.current = false;
      setSubmitting(false);
    }
  };

  const blocked = exportDisabled || exportOperationInFlight || Boolean(exportView?.active) || submitting;
  const results = exportView?.results ?? [];
  const triggerDisabled = blocked && !results.some(({ artifact, latest }) =>
    artifact || ["succeeded", "failed", "dead_letter", "deadline_exceeded"].includes(latest.status));
  const triggerReason = triggerDisabled && exportOperationInFlight
    ? t("triggerDisabledExportInFlightAria")
    : workspaceCommandsEnabled || results.length
      ? t("triggerAria")
      : t("triggerDisabledAria");
  const operation = exportView?.active;
  const format = operation?.operationType === "export.pdf" ? "PDF" : "PPTX";
  const activeLabel = operation && (
    !exportView?.confirmed ? (ko ? "상태 확인 중" : "Checking status") :
      operation.status === "queued" ? (ko ? "대기 중" : "Queued") :
      operation.status === "running" ? (ko ? "내보내는 중" : "Exporting") :
      operation.status === "cancelling" ? (ko ? "취소 중" : "Cancelling") :
      tOperation("unknown")
  );
  const progress = exportView?.confirmed && operation?.status === "running" &&
    typeof operation.progress === "number" && Number.isFinite(operation.progress) &&
    operation.progress >= 0 && operation.progress <= 100 ? Math.round(operation.progress) : undefined;
  const formatButtonClass = "h-auto min-h-10 w-full justify-between gap-3 whitespace-normal rounded-lg px-3 py-2.5 text-xs text-black hover:bg-[#F6F6F9] focus-visible:ring-[#B8B3F5]";

  return <div className="flex min-w-0 items-center gap-2">
  {(activeLabel || submitting || exportView?.autoDownloadFailed) && (
    <span id={statusId} className="text-xs text-slate-600" role="status">
      {activeLabel ? `${format} · ${activeLabel}${progress === undefined ? "" : ` · ${progress}%`}` :
        submitting ? (ko ? "내보내기 요청 중" : "Requesting export") :
        (ko ? "자동 다운로드를 시작할 수 없습니다" : "Automatic download could not start")}
    </span>
  )}
  <Popover open={open} onOpenChange={setOpen}>
    <PopoverTrigger asChild><Button ref={exportTriggerRef} type="button" variant="toolbar" size="toolbar" disabled={triggerDisabled} data-testid="export-trigger" aria-label={triggerReason} aria-describedby={activeLabel || submitting || exportView?.autoDownloadFailed ? statusId : undefined} title={exportOperationInFlight ? triggerReason : undefined}>
      <Download className="h-4 w-4" aria-hidden="true" /> {t("trigger")}
    </Button></PopoverTrigger>
    <PopoverContent align="end" className="w-[min(22rem,calc(100vw-2rem))] max-h-[calc(100vh-2rem)] overflow-y-auto rounded-[18px] space-y-3 p-4">
      <div className="space-y-2" aria-label={t("formatGroup")} role="group">
        <p className="text-sm font-medium">{t("chooseFormat")}</p>
        {exportView?.confirmed && exportView.currentRevision !== undefined &&
          <p className="text-xs text-slate-600">{ko ? "최신 저장본" : "Latest saved version"} · v{exportView.currentRevision}</p>}
        <p className="text-xs text-slate-600">{ko ? "PPTX는 지원하는 텍스트, 표, 차트를 편집할 수 있습니다. PDF는 보기와 인쇄용입니다." : "PPTX keeps supported text, tables and charts editable. PDF is for viewing and printing."}</p>
        <Button onClick={() => void runExport("pdf")} disabled={blocked || !!pdfReason} aria-describedby={pdfReason ? pdfUnavailableId : undefined} data-testid="export-pdf" variant="ghost" className={formatButtonClass}>
          PDF <ArrowUpRight className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        </Button>
        {pdfReason && <p id={pdfUnavailableId} className="px-3 text-xs text-slate-500">{pdfReason}</p>}
        <Button onClick={() => void runExport("pptx")} disabled={blocked || !!pptxReason} aria-describedby={pptxReason ? pptxUnavailableId : undefined} data-testid="export-pptx" variant="ghost" className={formatButtonClass}>
          PPTX <ArrowUpRight className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        </Button>
        {pptxReason && <p id={pptxUnavailableId} className="px-3 text-xs text-slate-500">{pptxReason}</p>}
      </div>
      {results.map(result => <ExportResultRow key={result.kind} result={result} blocked={blocked}
        unavailableId={result.kind === "export.pdf"
          ? (pdfReason ? pdfUnavailableId : undefined)
          : (pptxReason ? pptxUnavailableId : undefined)}
        onExport={() => void runExport(result.kind === "export.pdf" ? "pdf" : "pptx")} />)}
    </PopoverContent>
  </Popover>
  </div>;
};

export default ExportMenu;
