import type { WorkspaceOperationAnchor } from "./types";
import {
  artifactFileName,
  numberValue,
  recordValue,
  stringValue,
} from "./WorkspaceOperationResult";

export type WorkspaceExportKind = "export.pptx" | "export.pdf";

export interface WorkspaceExportArtifact {
  operationId: string;
  artifactId: string;
  format: "pptx" | "pdf";
  sourceRevision: number;
  sizeBytes?: number;
  expiresAt: number;
  sha256: string;
  fileName: string;
}

export function isWorkspaceExportKind(value: unknown): value is WorkspaceExportKind {
  return value === "export.pptx" || value === "export.pdf";
}

export function workspaceExportArtifact(
  operation: WorkspaceOperationAnchor,
): WorkspaceExportArtifact | undefined {
  if (
    !isWorkspaceExportKind(operation.operationType) ||
    operation.status !== "succeeded" ||
    !operation.operationId ||
    !operation.allowedActions.some((action) => action.id === "download" && action.enabled === true)
  ) return;

  const result = recordValue(operation.result);
  const format = operation.operationType === "export.pptx" ? "pptx" : "pdf";
  const artifactId = stringValue(result.artifact_id, result.artifactId);
  const sha256 = stringValue(result.artifact_sha256, result.artifactSha256);
  const expiresAt = Date.parse(stringValue(result.expires_at, result.expiresAt) ?? "");
  const sourceRevision = numberValue(result.source_revision, result.sourceRevision);
  const sizeBytes = numberValue(result.artifact_size_bytes, result.artifactSizeBytes);
  if (
    !artifactId || artifactId !== artifactId.trim() ||
    !sha256 || !/^[0-9a-f]{64}$/i.test(sha256) ||
    !Number.isFinite(expiresAt) ||
    sourceRevision === undefined || !Number.isSafeInteger(sourceRevision) || sourceRevision < 0 ||
    [result.artifact_id, result.artifactId].some(value => value !== undefined && value !== artifactId) ||
    [result.artifact_sha256, result.artifactSha256].some(value => value !== undefined && value !== sha256) ||
    [result.source_revision, result.sourceRevision].some(value => value !== undefined && value !== sourceRevision) ||
    [result.expires_at, result.expiresAt].some(value => value !== undefined &&
      (typeof value !== "string" || Date.parse(value) !== expiresAt)) ||
    (result.format !== undefined && result.format !== format) ||
    (result.artifact_kind !== undefined && result.artifact_kind !== operation.operationType) ||
    (result.artifactKind !== undefined && result.artifactKind !== operation.operationType) ||
    [result.artifact_status, result.artifactStatus].some(value => value !== undefined && value !== "ready") ||
    [result.artifact_size_bytes, result.artifactSizeBytes].some(value => value !== undefined &&
      (sizeBytes === undefined || !Number.isSafeInteger(sizeBytes) || sizeBytes <= 0 || numberValue(value) !== sizeBytes)) ||
    (operation.expectedRevision !== undefined && operation.expectedRevision !== sourceRevision) ||
    (operation.resultRevision !== undefined && operation.resultRevision !== sourceRevision)
  ) return;

  return {
    operationId: operation.operationId,
    artifactId,
    format,
    sourceRevision,
    sizeBytes,
    expiresAt,
    sha256,
    fileName: artifactFileName(result, format),
  };
}

export function latestExportResults(operations: readonly WorkspaceOperationAnchor[], revision?: number) {
  const ordered = [...operations].sort((a, b) => b.position - a.position);
  return (["export.pptx", "export.pdf"] as const).flatMap(kind => {
    const requests = ordered.filter(item => item.operationType === kind);
    const latest = requests[0];
    if (!latest) return [];
    const artifacts = requests.map(workspaceExportArtifact).filter(
      (item): item is WorkspaceExportArtifact => item !== undefined,
    );
    const artifact = artifacts.find(item => item.sourceRevision === revision) ?? artifacts[0];
    return [{ kind, latest, artifact }];
  });
}
