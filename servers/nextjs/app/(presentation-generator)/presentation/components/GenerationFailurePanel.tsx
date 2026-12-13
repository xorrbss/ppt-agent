"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { useGenerationActivity } from "../../hooks/useGenerationActivity";
import { ApiError } from "../../services/api/api-error-handler";
import { DashboardApi } from "../../services/api/dashboard";
import { presentationHref } from "../../services/api/generation-activity-view";
import { postWorkspaceOperationAction } from "../../services/api/workspace-commands";
import {
  canResumeGenerationFailure,
  findResumedGeneration,
  generationFailureKey,
  isResumePrimary,
} from "../workspace/generationFailure";
import type { WorkspaceOperationActionOptions } from "../workspace/types";
import { WorkspacePartialRecovery } from "../workspace/WorkspacePartialRecovery";

const RESUME_WAIT_MS = 30_000;

interface SavedResume {
  operationId: string;
  presentationId: string;
}

interface GenerationFailurePanelProps {
  id?: string;
  operationId: string;
  failureClass: unknown;
  /** Shown instead of the class message when the server did not classify the failure. */
  fallbackText: string;
  /** False for states the recovery plan endpoint does not accept (e.g. expired). */
  resumable: boolean;
}

/**
 * Failure guidance for a stopped generation: class-specific message, the
 * partial-recovery entry, and a fresh start. After a resume is accepted it
 * follows the new deck through the generation-activity list.
 */
export default function GenerationFailurePanel(props: GenerationFailurePanelProps) {
  return <GenerationFailurePanelContent key={props.operationId} {...props} />;
}

function GenerationFailurePanelContent({
  operationId, failureClass, fallbackText, resumable, id,
}: GenerationFailurePanelProps) {
  const t = useTranslations("generationFailure");
  const status = useTranslations("presentationPage");
  const router = useRouter();
  const [phase, setPhase] = useState<"idle" | "resuming" | "notFound">("idle");
  const [resumeUntil, setResumeUntil] = useState(0);
  const [savedResume, setSavedResume] = useState<SavedResume | null>(null);
  const [checkingResume, setCheckingResume] = useState(true);
  const activity = useGenerationActivity({ fast: phase === "resuming" });
  const resumed = findResumedGeneration(activity?.items ?? [], operationId);
  const resumedOperationId = resumed?.operationId;
  const livePresentationId = resumed?.presentationId;
  const resumedPresentationId = livePresentationId ?? savedResume?.presentationId;
  const resumedHref = resumedPresentationId ? presentationHref(resumedPresentationId) : null;

  useEffect(() => {
    const storageKey = `generation-resume:${operationId}`;
    const controller = new AbortController();
    const clearSavedResume = () => {
      try { sessionStorage.removeItem(storageKey); } catch { /* Optional storage. */ }
    };
    const restoreResume = async () => {
      setSavedResume(null);
      try {
        if (livePresentationId && resumedOperationId) {
          sessionStorage.setItem(storageKey, JSON.stringify({
            operationId: resumedOperationId,
            presentationId: livePresentationId,
          }));
          return;
        }
        const raw = sessionStorage.getItem(storageKey);
        if (!raw) return;
        let saved: (Partial<SavedResume> & { pendingUntil?: number }) | null;
        try { saved = JSON.parse(raw); } catch { saved = null; }
        if (typeof saved?.pendingUntil === "number" && saved.pendingUntil <= Date.now() + RESUME_WAIT_MS) {
          if (saved.pendingUntil > Date.now()) {
            setResumeUntil(saved.pendingUntil);
            setPhase("resuming");
          } else {
            clearSavedResume();
            setPhase("notFound");
          }
          return;
        }
        if (typeof saved?.operationId !== "string" || !saved.operationId ||
            saved.operationId === operationId || typeof saved.presentationId !== "string" ||
            !/^[a-z0-9-]+$/i.test(saved.presentationId)) {
          clearSavedResume();
          return;
        }
        setCheckingResume(true);
        const target = await DashboardApi.getPresentationGenerationInfo(saved.presentationId, controller.signal);
        if (controller.signal.aborted) return;
        if (target.operation_id !== saved.operationId) {
          clearSavedResume();
          return;
        }
        setSavedResume({ operationId: saved.operationId, presentationId: saved.presentationId });
      } catch (error) {
        if (!controller.signal.aborted && error instanceof ApiError &&
            [403, 404, 410].includes(error.status)) clearSavedResume();
      } finally {
        if (!controller.signal.aborted) setCheckingResume(false);
      }
    };
    void restoreResume();
    return () => controller.abort();
  }, [operationId, livePresentationId, resumedOperationId]);

  useEffect(() => {
    if (phase !== "resuming") return;
    if (resumedHref) {
      router.push(resumedHref);
      return;
    }
    const timeout = window.setTimeout(() => setPhase("notFound"), Math.max(0, resumeUntil - Date.now()));
    return () => window.clearTimeout(timeout);
  }, [phase, resumeUntil, resumedHref, router]);

  const handleAction = async (
    failedOperationId: string,
    action: "retry",
    options: WorkspaceOperationActionOptions,
  ) => {
    await postWorkspaceOperationAction(failedOperationId, {
      ...options,
      action,
      idempotencyKey: options.idempotencyKey ?? crypto.randomUUID(),
    });
    // The action may be acknowledged before the activity feed exposes the new deck.
    const pendingUntil = Date.now() + RESUME_WAIT_MS;
    try {
      const key = `generation-resume:${failedOperationId}`;
      if (!sessionStorage.getItem(key)) sessionStorage.setItem(key, JSON.stringify({ pendingUntil }));
    } catch { /* Keep polling in memory when storage is unavailable. */ }
    setResumeUntil(pendingUntil);
    setPhase("resuming");
  };

  const classKey = generationFailureKey(failureClass);
  const key = classKey ?? "unknown";
  const resumePrimary = isResumePrimary(failureClass);
  const startNew = <Button key="new" type="button" size="sm"
    variant={resumePrimary ? "outline" : "default"} onClick={() => router.push("/upload")}>
    {t("panel.startNew")}
  </Button>;
  const recovery = !checkingResume && !resumedHref && canResumeGenerationFailure(failureClass) && resumable && <WorkspacePartialRecovery key="recovery" operationId={operationId}
    disabled={phase !== "idle"} onAction={handleAction} />;

  return <div id={id} tabIndex={id ? -1 : undefined} role="alert" aria-label={t("panel.aria")} data-testid="generation-failure-panel"
    data-failure-class={key} className="mt-3 space-y-2">
    {classKey ? <>
      <p className="font-semibold text-red-800">{t(`${classKey}.title`)}</p>
      <p>{t(`${classKey}.body`)}</p>
    </> : <p>{fallbackText}</p>}
    <div className="flex flex-wrap items-start gap-2">
      {resumePrimary ? [recovery, startNew] : [startNew, recovery]}
    </div>
    {resumedHref ? <Link href={resumedHref} prefetch={false} className="text-sm font-medium underline" data-testid="generation-resumed-link">
      {status("viewTask")}
    </Link> : phase === "resuming" && <p role="status" className="text-xs text-slate-700">{t("panel.resuming")}</p>}
    {phase === "notFound" && !resumedHref && <p role="status" className="text-xs text-slate-700">
      {t("panel.resumeNotFound")}{" "}
      <Link href="/dashboard" prefetch={false} className="font-medium underline">{t("panel.openDashboard")}</Link>
    </p>}
  </div>;
}
