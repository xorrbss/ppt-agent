"use client";

import { RefObject, useCallback, useEffect, useMemo, useState } from "react";
import {
  getWorkspaceAsset,
  postWorkspaceAsset,
  WorkspaceApiError,
} from "../../services/api/workspace";
import {
  useWorkspaceComposerContinuity,
  useWorkspaceDraft,
} from "../../generation-workspace/GenerationWorkspaceProvider";
import { useDirectEditStatus } from "../../components/svg-direct-edit/DirectEditSession";
import { buildConversationContext } from "../conversation/context";
import type { WorkspaceCommandDispatcher } from "./types";
import { WorkspaceComposer } from "./WorkspaceComposer";
import type { WorkspaceComposerCancelOperation } from "./WorkspaceComposer";
import { WorkspaceSuggestions } from "./WorkspaceSuggestions";
import { slideReferencesFor, viewedSlideFor, type EditDeck } from "./workspaceEditTarget";

interface WorkspaceConversationComposerProps {
  presentationId: string;
  conversationId?: string | null;
  presentation?: EditDeck | null;
  currentSlide?: number;
  currentSlideId?: string;
  generationPending: boolean;
  mutationActive: boolean;
  loading: boolean;
  submitting: boolean;
  historyError: string | null;
  writesEnabled: boolean;
  revision?: number;
  cancelOperation?: WorkspaceComposerCancelOperation;
  fileInputRef: RefObject<HTMLInputElement | null>;
  commandDispatcher: WorkspaceCommandDispatcher;
  onWillSend: () => void;
  onEditCurrentSlideReady?: (handler: (() => void) | null) => void;
  showSuggestions?: boolean;
  collapseSuggestions?: boolean;
  /** False when the deck's driver has no chat editing; the composer is then disabled. */
  canEdit?: boolean;
}

type VerifiedAssetStatus = "pending" | "ready" | "failed";

function verifiedStatus(status: string): VerifiedAssetStatus {
  if (status === "ready") return "ready";
  if (["failed", "quarantined", "expired", "deleted"].includes(status))
    return "failed";
  return "pending";
}

export function WorkspaceConversationComposer({
  presentationId,
  conversationId,
  presentation,
  currentSlide,
  currentSlideId,
  generationPending,
  mutationActive,
  loading,
  submitting,
  historyError,
  writesEnabled,
  revision,
  cancelOperation,
  fileInputRef,
  commandDispatcher,
  onWillSend,
  onEditCurrentSlideReady,
  showSuggestions = false,
  collapseSuggestions = false,
  canEdit = true,
}: WorkspaceConversationComposerProps) {
  const { composerRef, onFocus, onBlur } =
    useWorkspaceComposerContinuity(presentationId);
  const {
    draft,
    setDraft,
    pendingAssets,
    setPendingAssets,
    scope,
    setScope,
    needsReview,
    confirmReview,
  } = useWorkspaceDraft(presentationId, generationPending);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [assetVerification, setAssetVerification] = useState<{
    key: string;
    statuses: Record<string, VerifiedAssetStatus>;
  }>({ key: "", statuses: {} });
  const assetIds = useMemo(
    () => pendingAssets.flatMap((asset) => (asset.id ? [asset.id] : [])),
    [pendingAssets],
  );
  const assetIdsKey = [...assetIds].sort().join(":");
  const validationKey = `${presentationId}:${conversationId ?? ""}:${assetIdsKey}`;
  const verifiedAssets: Record<string, VerifiedAssetStatus> =
    assetVerification.key === validationKey ? assetVerification.statuses : {};

  useEffect(() => {
    if (assetIds.length === 0) {
      setAssetVerification({ key: validationKey, statuses: {} });
      return;
    }
    let cancelled = false;
    let timer: number | undefined;
    const controller = new AbortController();
    const verify = async () => {
      const results = await Promise.all(
        assetIds.map(async (assetId) => {
          try {
            const asset = await getWorkspaceAsset(
              assetId,
              conversationId,
              controller.signal,
            );
            return { assetId, status: verifiedStatus(asset.status) };
          } catch (error) {
            if (controller.signal.aborted) return { assetId, status: "pending" as const };
            return {
              assetId,
              status:
                error instanceof WorkspaceApiError &&
                error.status >= 400 &&
                error.status < 500
                  ? ("failed" as const)
                  : ("pending" as const),
            };
          }
        }),
      );
      if (cancelled) return;
      const next = Object.fromEntries(
        results.map(({ assetId, status }) => [assetId, status]),
      ) as Record<string, VerifiedAssetStatus>;
      setAssetVerification({ key: validationKey, statuses: next });
      setPendingAssets((current) =>
        current.map((asset) =>
          asset.id && next[asset.id]
            ? { ...asset, status: next[asset.id] }
            : asset,
        ),
      );
      if (results.some((asset) => asset.status === "pending"))
        timer = window.setTimeout(verify, 2_000);
    };
    void verify();
    return () => {
      cancelled = true;
      controller.abort();
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [assetIdsKey, conversationId, presentationId, setPendingAssets, validationKey]);

  const slideReferences = useMemo(() => slideReferencesFor(presentation), [presentation]);
  const viewedSlide = viewedSlideFor(slideReferences, currentSlide, currentSlideId);
  const viewedSlideId = viewedSlide?.id;
  // A suggestion follows navigation. An explicit choice follows its ID, even after reorder.
  const targetSlide = scope.kind === "slide"
    ? slideReferences.find((slide) => slide.id === scope.slideId)
    : scope.kind === "unselected" ? viewedSlide : undefined;
  const wholeDeck = scope.kind === "presentation" && scope.explicit === true;
  const targetReady = slideReferences.length > 0 && (wholeDeck || Boolean(targetSlide));
  const staleDeck = (presentation?.revision !== undefined && presentation.revision !== revision) ||
    (presentation?.id !== undefined && presentation.id !== presentationId);
  const scopeError = generationPending || loading ? null
    : staleDeck ? "최신 발표자료를 다시 불러온 뒤 수정 대상을 확인해 주세요."
    : scope.kind === "slide" && !targetSlide
      ? "고정한 페이지를 찾을 수 없습니다. 수정 대상을 다시 선택해 주세요."
      : null;

  const pinViewedSlide = useCallback(() => {
    if (!viewedSlideId) return;
    setScope({ kind: "slide", slideId: viewedSlideId });
    window.requestAnimationFrame(() => composerRef.current?.focus());
  }, [composerRef, setScope, viewedSlideId]);

  useEffect(() => {
    onEditCurrentSlideReady?.(viewedSlideId && !generationPending && canEdit ? pinViewedSlide : null);
    return () => onEditCurrentSlideReady?.(null);
  }, [onEditCurrentSlideReady, pinViewedSlide, viewedSlideId, generationPending, canEdit]);

  const handleFilesSelected = useCallback(
    async (files: File[]) => {
      setUploading(true);
      setUploadError(null);
      try {
        for (const file of files) {
          try {
          const uploaded = await postWorkspaceAsset(
            file,
            presentationId,
            undefined,
            conversationId,
          );
          setPendingAssets((current) => [
            ...current.filter((asset) => asset.id !== uploaded.assetId),
            {
              id: uploaded.assetId,
              name: uploaded.fileName,
              size: uploaded.sizeBytes,
              type: uploaded.mediaType,
              status: verifiedStatus(uploaded.status),
            },
          ]);
          } catch (error) {
            setPendingAssets((current) => [...current, {
              name: file.name,
              size: file.size,
              type: file.type,
              status: "failed",
            }]);
            throw error;
          }
        }
      } catch (error: unknown) {
        setUploadError(
          error instanceof Error
            ? error.message
            : "파일을 업로드하지 못했습니다.",
        );
      } finally {
        setUploading(false);
      }
    },
    [conversationId, presentationId, setPendingAssets],
  );

  const blockedReason = !canEdit
    ? "이 발표자료에서는 대화형 편집을 사용할 수 없습니다."
    : generationPending
    ? "생성 중에도 후속 요청을 작성할 수 있습니다. 완료 후 초안을 확인하고 직접 전송해 주세요."
    : mutationActive
      ? "현재 작업이 끝나면 전송할 수 있어요. 초안은 계속 작성할 수 있습니다."
      : loading
        ? "대화 기록을 확인하는 동안 초안을 작성할 수 있습니다."
        : historyError
          ? "대화 기록을 다시 불러온 뒤 전송할 수 있습니다."
          : !writesEnabled
            ? "현재는 새 요청을 전송할 수 없습니다."
            : typeof revision !== "number" || !Number.isSafeInteger(revision) || revision < 0
              ? "발표자료의 기준 버전을 확인한 뒤 전송할 수 있습니다."
              : !draft.trim() && pendingAssets.length > 0
                ? "첨부 파일로 수정할 내용을 입력해 주세요."
                : !targetReady
                  ? "수정할 대상을 선택해 주세요."
                  : needsReview ? "생성 중 작성한 초안과 수정 대상을 확인해 주세요." : undefined;
  const hasFailedAsset = pendingAssets.some(
    (asset) => !asset.id || (asset.id && verifiedAssets[asset.id] === "failed"),
  );
  const hasPendingAsset = pendingAssets.some(
    (asset) => asset.id && verifiedAssets[asset.id] !== "ready",
  );
  const assetError = hasFailedAsset
    ? "사용할 수 없는 첨부 파일을 제거한 뒤 다시 첨부해 주세요."
    : hasPendingAsset
      ? "첨부 파일 상태를 확인하고 있습니다. 준비될 때까지 전송할 수 없습니다."
      : null;
  const directEditStatus = useDirectEditStatus(revision);
  const composerError = scopeError ?? assetError ?? directEditStatus;
  const canMutate =
    !submitting &&
    !loading &&
    historyError === null &&
    writesEnabled &&
    typeof revision === "number" && Number.isSafeInteger(revision) && revision >= 0 &&
    !staleDeck &&
    !generationPending &&
    !mutationActive &&
    canEdit;

  return (
    <>
      {showSuggestions && !draft.trim() && (
        <WorkspaceSuggestions
          disabled={!canEdit || submitting}
          wholeDeck={wholeDeck}
          collapsed={collapseSuggestions}
          onSelect={(prompt) => {
            setDraft(prompt);
            composerRef.current?.focus();
          }}
        />
      )}
      <WorkspaceComposer
      canEdit={canEdit}
      canSend={canMutate && targetReady && !needsReview && !composerError}
      canAttach={canMutate}
      blockedReason={blockedReason}
      uploading={uploading}
      cancelOperation={cancelOperation}
      uploadError={uploadError}
      assets={pendingAssets.map((asset, index) => ({
              assetId: asset.id ?? `local-failed-${index}`,
              fileName: asset.name,
              ready: Boolean(asset.id && verifiedAssets[asset.id] === "ready"),
              status:
                asset.id && verifiedAssets[asset.id] === "ready"
                  ? "준비됨"
                  : !asset.id || verifiedAssets[asset.id] === "failed"
                    ? "재첨부 필요"
                    : "확인 중",
            }))}
      fileInputRef={fileInputRef}
      value={draft}
      onValueChange={setDraft}
      textareaRef={composerRef}
      onFocus={onFocus}
      onBlur={onBlur}
      onFilesSelected={handleFilesSelected}
      onRemoveAsset={(assetId) => {
        setUploadError(null);
        setPendingAssets((current) =>
          current.filter((asset, index) => (asset.id ?? `local-failed-${index}`) !== assetId),
        );
      }}
      scope={wholeDeck ? "presentation" : targetSlide || scope.kind === "slide" ? "slide" : "unselected"}
      pinnedSlideNumber={targetSlide ? targetSlide.index + 1 : undefined}
      followsCurrent={scope.kind === "unselected"}
      currentSlideNumber={viewedSlide ? viewedSlide.index + 1 : undefined}
      slideChoices={slideReferences}
      reviewDeck={wholeDeck && presentation ? { presentation, presentationId, revision } : undefined}
      onSelectSlide={(slideId) => setScope({ kind: "slide", slideId })}
      needsReview={needsReview}
      onConfirmReview={!generationPending && needsReview ? () => {
        if (!canMutate || !targetReady || composerError || uploading || !draft.trim()) return;
        confirmReview();
        if (scope.kind === "unselected") pinViewedSlide();
      } : undefined}
      canConfirmReview={canMutate && targetReady && !composerError && !uploading && Boolean(draft.trim())}
      scopeError={composerError}
      onScopeChange={(nextScope) => {
        if (nextScope === "unselected") {
          setScope({ kind: "unselected" });
          return;
        }
        if (nextScope === "presentation") {
          setScope({ kind: "presentation", explicit: true });
          return;
        }
        pinViewedSlide();
      }}
      onSend={async (command, selection) => {
        if (!canMutate || !targetReady || needsReview || composerError || uploading || !command.trim())
          throw new Error("요청의 대상과 첨부 상태를 확인해 주세요.");
        onWillSend();
        const readyAssets = pendingAssets.filter(
          (asset): asset is typeof asset & { id: string } =>
            typeof asset.id === "string" &&
            verifiedAssets[asset.id] === "ready",
        );
        const targetContext = selection && wholeDeck
            ? { scope: "subset", slide_indices: selection.indices }
            : wholeDeck
            ? { scope: "all" }
            : targetSlide ? {
                scope: "current",
                current_slide: targetSlide.index,
                current_slide_id: targetSlide.id,
                slide_id: targetSlide.id,
                slide_index: targetSlide.index,
                slide_indices: [targetSlide.index],
              }
            : null;
        if (!targetContext) throw new Error("수정할 대상을 선택해 주세요.");
        const instruction = selection ? `수정 범위: ${selection.normalized}쪽만\n${command}` : command;
        await commandDispatcher(instruction, {
          commandType: wholeDeck ? "presentation.edit" : "slide.edit",
          context: {
            ...buildConversationContext({
              currentSlideId: targetSlide?.id,
              currentSlideIndex: targetSlide?.index,
              assets: readyAssets.map((asset) => ({
                id: asset.id!,
                name: asset.name,
                status: "ready",
              })),
            }),
            ...targetContext,
          },
          assetIds: readyAssets.map((asset) => asset.id),
        });
        const submittedAssetIds = new Set(readyAssets.map((asset) => asset.id));
        setPendingAssets((current) => current.filter((asset) => !asset.id || !submittedAssetIds.has(asset.id)));
      }}
      />
    </>
  );
}
