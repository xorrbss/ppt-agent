import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import type { WorkspaceOperationAnchor } from "./types";
import { APPROVABLE, TERMINAL } from "./WorkspaceOperationLabels";
import { formatTimestamp } from "./WorkspaceOperationResult";
import {
  operationProgressEvidence,
  generationStageMessage,
  type WorkspaceOperationObservation,
} from "./WorkspaceOperationPresentation";
import {
  activeGenerationStep,
  buildGenerationProgress,
  etaMinutes,
  latestGenerationEventEvidence,
  normalizeGenerationStage,
  type GenerationStep,
} from "./generationProgressSteps";
import { useGenerationActivity } from "../../hooks/useGenerationActivity";

const PAGE_COUNTS = { author: "authored", render: "rendered", persist: "persisted" } as const;

function StepMarker({ state, label }: { state: GenerationStep["state"]; label: string }) {
  if (state === "done") {
    return <span role="img" aria-label={label} className="w-4 shrink-0 text-center text-emerald-600">✓</span>;
  }
  if (state === "active") {
    return (
      <span role="img" aria-label={label} className="flex w-4 shrink-0 items-center justify-center">
        <span className="h-3 w-3 animate-spin rounded-full border-2 border-blue-200 border-t-blue-600 motion-reduce:animate-none" />
      </span>
    );
  }
  return <span role="img" aria-label={label} className="w-4 shrink-0 text-center text-slate-300">○</span>;
}

export function WorkspaceGenerationProgress({ operation, observation, locale }: {
  operation: WorkspaceOperationAnchor;
  observation?: WorkspaceOperationObservation;
  locale: string;
}) {
  const t = useTranslations("presentationGenerationProgress");
  const evidence = operationProgressEvidence(operation);
  const active = !TERMINAL.has(operation.status);
  const running = active && !APPROVABLE.has(operation.status) &&
    !["queued", "waiting_for_assets", "blocked", "cancelling"].includes(operation.status);
  const snapshot = useGenerationActivity({ fast: running });
  const activityItem = running
    ? snapshot?.items.find((item) => item.operationId === operation.operationId) ?? null
    : null;
  const progressAt = [observation?.lastProgressAt, evidence.lastProgressAt, activityItem?.lastProgressAt]
    .filter((date): date is string => Boolean(date && Number.isFinite(Date.parse(date))))
    .sort((a, b) => Date.parse(b) - Date.parse(a))[0];
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!running) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, [running, operation.operationId, progressAt]);
  const eventEvidence = latestGenerationEventEvidence(operation.events);
  const latest = eventEvidence.stage ? eventEvidence : {
    stage: operation.stage, current: operation.current, total: operation.total,
  };
  const model = buildGenerationProgress({
    activity: activityItem,
    evidence: latest,
    now,
  });
  const activeStep = activeGenerationStep(model);
  const eventStage = normalizeGenerationStage(latest.stage);
  const progressMs = progressAt ? Date.parse(progressAt) : NaN;
  const confirmedMs = observation?.lastConfirmedAt ? Date.parse(observation.lastConfirmedAt) : NaN;
  const stale = running && Number.isFinite(progressMs) && now - progressMs >= 60_000;
  const checking = running && (observation?.connection === "checking" ||
    (stale && (!Number.isFinite(confirmedMs) || now - confirmedMs >= 60_000)));
  const current = evidence.messages.at(-1) ?? generationStageMessage(operation.stage, operation.current, operation.total);

  const elapsedMinutes = model.elapsedMs === null ? null : Math.floor(model.elapsedMs / 60_000);
  const header: string[] = [t("headerRunning")];
  if (elapsedMinutes !== null) {
    header.push(elapsedMinutes < 1 ? t("elapsedUnderMinute") : elapsedMinutes >= 60
      ? t("elapsedHours", { hours: Math.floor(elapsedMinutes / 60), minutes: elapsedMinutes % 60 })
      : t("elapsedMinutes", { minutes: elapsedMinutes }));
  }
  if (model.etaMs !== null) {
    const minutes = etaMinutes(model.etaMs);
    header.push(minutes === null ? t("etaSoon") : t("etaMinutes", { minutes }));
  }
  const idleSeconds = model.lastActivityAt === null ? null : Math.max(0, Math.floor((now - model.lastActivityAt) / 1000));
  const idleLabel = idleSeconds === null ? null : idleSeconds < 60
    ? t("lastActivitySeconds", { seconds: idleSeconds })
    : idleSeconds < 3600
      ? t("lastActivityMinutes", { minutes: Math.floor(idleSeconds / 60) })
      : t("lastActivityHours", { hours: Math.floor(idleSeconds / 3600) });

  return (
    <div className="mt-3 space-y-2 text-[15px] leading-relaxed" data-testid="generation-progress-response">
      {running ? (
        <div className="space-y-2" data-testid="generation-progress-checklist">
          <p className="text-sm font-medium text-slate-800">{header.join(" · ")}</p>
          <ul className="space-y-0.5" aria-label={t("checklistLabel")}>
            {model.steps.map((step) => {
              // The model can infer a completed step from a later stage. Do not turn
              // that inference into a page count the server never reported.
              const countKey = step.id === "prepare" || step.id === "publish" ? null : PAGE_COUNTS[step.id];
              const count = countKey && activityItem ? activityItem.pages[countKey]
                : countKey && eventStage === step.id ? latest.current : undefined;
              const total = activityItem?.pages.total ?? latest.total;
              const currentStep = step.id === activeStep;
              return (
                <li key={step.id} data-step={step.id} data-state={step.state}
                  aria-current={currentStep ? "step" : undefined}
                  className={`flex flex-wrap items-center gap-2 rounded-lg px-2 py-1.5 text-sm ${currentStep ? "bg-[var(--devax-selected)] text-[var(--devax-primary-strong)]" : ""}`}>
                  <StepMarker state={step.state} label={t(`state_${step.state}`)} />
                  <span className={`min-w-24 ${step.state === "active" ? "font-semibold" : "text-slate-600"}`}>
                    {t(`step_${step.id}`)}
                  </span>
                  {count !== undefined && total != null && total > 0 && count >= 0 && count <= total && step.state !== "pending" && (
                    <>
                      <span
                        role="progressbar"
                        aria-label={t(`step_${step.id}`)}
                        aria-valuemin={0}
                        aria-valuemax={total}
                        aria-valuenow={count}
                        aria-valuetext={t("counterValueText", { current: count, total })}
                        className="h-1.5 min-w-12 flex-1 overflow-hidden rounded-full bg-slate-200"
                      >
                        <span
                          className="block h-full rounded-full bg-[var(--devax-primary-strong)] transition-[width] duration-500 motion-reduce:transition-none"
                          style={{ width: `${(count / total) * 100}%` }}
                        />
                      </span>
                      <span className="shrink-0 text-xs tabular-nums text-slate-700">{t("counterValueText", { current: count, total })}</span>
                    </>
                  )}
                </li>
              );
            })}
          </ul>
          {idleLabel && <p className="text-xs text-slate-500" data-testid="generation-last-activity">{idleLabel}</p>}
        </div>
      ) : (
        evidence.completedStages.filter((message) => message !== current).map((message) => (
          <p key={message} className="flex items-start gap-2 text-sm text-slate-600"><span aria-label={t("completed")}>✓</span>{message}</p>
        ))
      )}
      {running && <p className="flex items-start gap-2" role="status">
        <span aria-hidden="true" className={`mt-2 h-2 w-2 shrink-0 rounded-full bg-slate-500 ${checking ? "" : "animate-pulse motion-reduce:animate-none"}`} />
        <span>{checking ? t("checkingConnection") : current ?? t("processingRequest")}</span>
      </p>}
      {(stale || checking) && <div className="space-y-1 text-xs text-slate-600" data-testid="generation-observation">
        {stale && !checking && <p role="status">{t("noRecentProgress")}</p>}
        <p>{t("lastServerCheck", { time: formatTimestamp(observation?.lastConfirmedAt, locale) ?? t("noInformation") })}</p>
        <p data-testid="generation-last-progress-at">{t("lastProgress", { time: formatTimestamp(progressAt, locale) ?? t("noInformation") })}</p>
      </div>}
    </div>
  );
}
