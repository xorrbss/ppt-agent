"use client";
import { useTranslations as useA2bTranslations } from "next-intl";
import React, { useRef, useState } from "react";
import { notify } from "@/components/ui/sonner";
import { useUploadLimits } from "@/lib/use-upload-limits";
import {
  isAllowedFile,
  MAX_SUPPORTED_FILES,
} from "../SupportingDoc";
import { useUploadComposerCopy } from "./useUploadComposerCopy";
import {
  sourceLockedSelectionErrorMessage,
  validateSourceLockedFiles,
} from "../../../services/api/source-locked/contract";

/**
 * Owns the supporting-document list and the compose-card drag & drop surface.
 */
export const useSupportingFiles = ({
  sourceLocked = false,
  initialFiles = [],
  onFilesChange,
}: {
  sourceLocked?: boolean;
  initialFiles?: File[];
  onFilesChange?: (files: File[]) => void;
} = {}) => {
  const tA2b = useA2bTranslations("uploadExtras");
  const copy = useUploadComposerCopy();
  const uploadLimits = useUploadLimits();

  const [files, setFiles] = useState<File[]>(initialFiles);
  // Keep the accepted selection available synchronously. React state can still
  // be one render behind when an automation (or a fast keyboard flow) chooses a
  // file and immediately submits the composer.
  const filesRef = useRef<File[]>(files);
  const [isDragOver, setIsDragOver] = useState(false);
  const [attachmentIssues, setAttachmentIssues] = useState<string[]>([]);

  const replaceFiles = (nextFiles: File[]) => {
    setAttachmentIssues([]);
    const sourceLockedError = sourceLocked && nextFiles.length > 0
      ? validateSourceLockedFiles(nextFiles)
      : null;
    if (sourceLockedError) {
      notify.error(
        tA2b("fileLimitForSourceDocumentGeneration"),
        sourceLockedSelectionErrorMessage(sourceLockedError),
      );
      return false;
    }
    // A rejected drop can return the previous files in a new array. Keep
    // the user's choice of how to handle those exact File objects.
    if (nextFiles.length === filesRef.current.length &&
        nextFiles.every((file, index) => file === filesRef.current[index])) {
      return true;
    }
    filesRef.current = nextFiles;
    setFiles(nextFiles);
    onFilesChange?.(nextFiles);
    return true;
  };

  const addFiles = (incoming: File[]) => {
    const remainingSlots = Math.max(0, MAX_SUPPORTED_FILES - filesRef.current.length);
    const supported = incoming.filter(isAllowedFile);
    const withinSizeLimit = incoming.filter((file) => file.size <= uploadLimits.document.bytes);
    const accepted = supported.filter((file) => file.size <= uploadLimits.document.bytes);
    const nextFiles = [...filesRef.current, ...accepted.slice(0, remainingSlots)];
    if (!replaceFiles(nextFiles)) return;

    const issues: string[] = [];
    if (supported.length < incoming.length) issues.push(copy.unsupportedAttachment);
    if (withinSizeLimit.length < incoming.length) issues.push(copy.oversizedAttachment(uploadLimits.document.mb));
    if (accepted.length > remainingSlots) issues.push(copy.tooManyAttachments(MAX_SUPPORTED_FILES));
    setAttachmentIssues(issues);
  };

  // Compose-card drag & drop. The compact SupportingDoc has no dropzone, so drops
  // are handled here at the card level (mirrors SupportingDoc's file validation).
  const handleCardDragOver = (e: React.DragEvent<HTMLDivElement>) => {
    // Only intercept FILE drags — text drags into the prompt textarea still work.
    if (!Array.from(e.dataTransfer.types || []).includes("Files")) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
    setIsDragOver(true);
  };

  const handleCardDragLeave = (e: React.DragEvent<HTMLDivElement>) => {
    // Ignore leaves that just move onto a child element.
    if (e.relatedTarget instanceof Node && e.currentTarget.contains(e.relatedTarget)) return;
    setIsDragOver(false);
  };

  const handleCardDrop = (e: React.DragEvent<HTMLDivElement>) => {
    const dropped = Array.from(e.dataTransfer.files ?? []);
    setIsDragOver(false);
    if (dropped.length === 0) return;
    e.preventDefault();
    addFiles(dropped);
  };

  return {
    files,
    filesRef,
    replaceFiles,
    addFiles,
    attachmentIssues,
    isDragOver,
    handleCardDragOver,
    handleCardDragLeave,
    handleCardDrop,
  };
};
