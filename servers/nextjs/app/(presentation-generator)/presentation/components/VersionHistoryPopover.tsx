"use client";
import React, { useEffect, useRef, useState } from "react";
import { useLocale } from "next-intl";
import { History, Loader2, RotateCcw } from "lucide-react";

import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { notify } from "@/components/ui/sonner";
import { useDirectEditStatus } from "../../components/svg-direct-edit/DirectEditSession";
import { PresentationGenerationApi } from "../../services/api/presentation-generation";
import type { WorkspaceCommandDispatcher } from "../workspace";
import { formatViewerTimestamp } from "@/i18n/viewer-time";
import { cn } from "@/lib/utils";
import { pickBackendMessage } from "@/lib/backend-messages";
import { translateBackendMessage } from "@/lib/backend-messages-intl";
import { resolveUiLocale, type UiLocale } from "@/i18n/locale";

interface VersionSummary {
  id: string;
  created_at: string;
  label?: string | null;
  label_key?: string | null;
  label_params?: Record<string, unknown> | null;
  slide_count: number;
}

function versionLabel(version: VersionSummary, locale: UiLocale): string | undefined {
  return (
    translateBackendMessage(pickBackendMessage(version, "label"), locale) ??
    version.label ??
    undefined
  );
}

function formatWhen(iso: string, locale: string): string {
  return (
    formatViewerTimestamp(iso, locale, {
      month: "long",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }) ?? iso
  );
}

const VersionHistoryPopover = ({
  presentationId,
  disabled,
  allowRestore = true,
  workspaceCommandsEnabled = false,
  onWorkspaceCommand,
  triggerLabel,
}: {
  presentationId: string;
  disabled?: boolean;
  allowRestore?: boolean;
  workspaceCommandsEnabled?: boolean;
  onWorkspaceCommand?: WorkspaceCommandDispatcher;
  triggerLabel?: string;
}) => {
  const locale = resolveUiLocale(useLocale());
  const directEditStatus = useDirectEditStatus();
  const [open, setOpen] = useState(false);
  const [versions, setVersions] = useState<VersionSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [loadedFor, setLoadedFor] = useState<string | null>(null);
  const request = useRef(0);
  const [restoringId, setRestoringId] = useState<string | null>(null);
  // Restores run as durable workspace commands; the legacy REST route is fenced.
  const restoreAllowed =
    !disabled && allowRestore && workspaceCommandsEnabled && Boolean(onWorkspaceCommand) &&
    loadedFor === presentationId && !loading && !loadError;

  useEffect(() => {
    setOpen(false);
    setLoadedFor(null);
    setVersions([]);
    setRestoringId(null);
    return () => { request.current += 1; };
  }, [presentationId]);

  const loadVersions = async () => {
    const token = ++request.current;
    setLoadError(false);
    setLoadedFor(null);
    setVersions([]);
    setLoading(true);
    try {
      const data = await PresentationGenerationApi.getPresentationVersions(
        presentationId
      );
      if (token !== request.current) return;
      if (!Array.isArray(data)) throw new Error("Invalid version history");
      setVersions(data);
      setLoadedFor(presentationId);
    } catch {
      if (token !== request.current) return;
      setLoadError(true);
      notify.error("버전 기록을 불러오지 못했습니다", "다시 시도해 주세요.");
    } finally {
      if (token === request.current) setLoading(false);
    }
  };

  const handleOpenChange = (next: boolean) => {
    setOpen(next);
    if (next) void loadVersions();
    else request.current += 1;
  };

  const handleRestore = async (version: VersionSummary) => {
    if (!restoreAllowed || restoringId || !version.id || !versions.includes(version)) return;
    const token = request.current;
    setRestoringId(version.id);
    try {
      await onWorkspaceCommand?.(
        `${formatWhen(version.created_at, locale)} 버전으로 복원해 줘`,
        {
          commandType: "version.restore",
          context: { version_id: version.id, source: "version_history" },
        }
      );
      // The workspace card owns approval, progress, result, and errors.
      if (token === request.current) setOpen(false);
    } catch {
      // The durable timeline reports the failure next to its command card.
    } finally {
      setRestoringId(null);
    }
  };

  return (
    <Popover open={open} onOpenChange={handleOpenChange}>
      <PopoverTrigger asChild>
        <button
          type="button"
          data-testid="version-history-trigger"
          title="버전 기록"
          aria-label={triggerLabel || "버전 기록"}
          disabled={disabled}
          className={cn(
            "group cursor-pointer disabled:cursor-not-allowed disabled:opacity-50",
            triggerLabel &&
              "flex h-9 w-full items-center gap-2 rounded-lg px-3 text-left text-sm font-medium text-[#101323] hover:bg-[#F6F6F9]",
          )}
        >
          <History className="h-3.5 w-3.5 shrink-0 text-[#101323] duration-300 group-hover:text-brand" />
          {triggerLabel ? <span>{triggerLabel}</span> : null}
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[280px] rounded-[18px] p-0">
        <div className="border-b border-gray-100 px-4 py-3">
          <p className="text-sm font-semibold text-[#101323]">버전 기록</p>
          <p className="mt-0.5 text-xs text-gray-500">
            복원을 누른 뒤 작업 카드에서 승인하면 전체 발표자료가 해당 시점으로 돌아갑니다. 복원 직전 저장본도 기록에 남습니다.
          </p>
          {directEditStatus && <p role="status" className="mt-2 text-xs text-amber-800">
            {directEditStatus} 저장 전 변경은 복원 기록에 포함되지 않습니다.
          </p>}
        </div>

        {loading ? (
          <div className="flex items-center justify-center py-8 text-gray-400">
            <Loader2 role="status" aria-label="버전 기록 불러오는 중" className="h-4 w-4 animate-spin" />
          </div>
        ) : loadError ? (
          <div className="px-4 py-6 text-center text-xs" role="alert">
            버전 기록을 불러오지 못했습니다.
            <button type="button" className="ml-2 font-medium underline" onClick={() => void loadVersions()}>
              다시 시도
            </button>
          </div>
        ) : versions.length === 0 ? (
          <p className="px-4 py-8 text-center text-xs text-gray-400">
            아직 저장된 버전이 없습니다.
          </p>
        ) : (
          <ul className="max-h-[320px] overflow-y-auto py-1">
            {versions.map((version) => (
              <li
                key={version.id}
                className="flex items-center justify-between gap-2 px-4 py-2.5 hover:bg-gray-50"
              >
                <div className="min-w-0">
                  <p className="truncate text-sm text-[#101323]">
                    {formatWhen(version.created_at, locale)}
                  </p>
                  <p className="truncate text-xs text-gray-500">
                    {versionLabel(version, locale) ? `${versionLabel(version, locale)} · ` : ""}
                    {version.slide_count}개 슬라이드
                  </p>
                </div>
                <button
                  type="button"
                  data-testid="version-restore"
                  aria-label={`${formatWhen(version.created_at, locale)} 버전으로 전체 복원`}
                  onClick={() => handleRestore(version)}
                  disabled={!restoreAllowed || restoringId !== null}
                  className={`flex shrink-0 items-center gap-1 rounded-full border border-gray-200 px-2.5 py-1 text-xs font-medium text-[#101323] duration-300 hover:border-brand hover:text-brand disabled:cursor-not-allowed disabled:opacity-50 ${
                    restoreAllowed ? "" : "hidden"
                  }`}
                >
                  {restoringId === version.id ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <RotateCcw className="h-3 w-3" />
                  )}
                  {restoringId === version.id ? "요청 중" : "복원"}
                </button>
              </li>
            ))}
          </ul>
        )}
      </PopoverContent>
    </Popover>
  );
};

export default VersionHistoryPopover;
