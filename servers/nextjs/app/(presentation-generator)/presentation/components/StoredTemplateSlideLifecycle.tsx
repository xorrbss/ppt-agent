"use client";

import type { SlideManagement } from "../hooks/useSlideManagement";

export function StoredTemplateSlideLifecycle({ management }: { management: SlideManagement }) {
  const { session, copy } = management;
  if (session.status === "idle") return null;

  const { pending } = session;
  const canCheck = Boolean(pending.operationId || pending.result || pending.rejected);
  return (
    <div className="devax-status flex-wrap" data-testid="stored-template-slide-lifecycle">
      {session.status === "approval" ? (
        <div className="devax-actions" role="group" aria-label={copy.delete}>
          <span role="status">{copy.approvePrompt(pending.oldOrder.indexOf(pending.selectedId) + 1, pending.request.body.expected_revision)}</span>
          <button type="button" className="devax-btn devax-btn--primary devax-btn--sm"
            disabled={!management.approvalAllowed} onClick={() => void management.decideDelete("approve")}>
            {copy.approve}
          </button>
          <button type="button" className="devax-btn devax-btn--ghost devax-btn--sm"
            disabled={!management.approvalAllowed} onClick={() => void management.decideDelete("reject")}>
            {copy.cancel}
          </button>
          {management.approvalStale ? (
            <button type="button" className="devax-btn devax-btn--ghost devax-btn--sm"
              onClick={() => window.location.reload()}>{copy.reload}</button>
          ) : !management.approvalAllowed && <span>{copy.unavailable}</span>}
        </div>
      ) : (
        <>
          <span role="status">{session.status === "saving" ? copy.saving : copy.unconfirmed}</span>
          {session.status === "unconfirmed" && (
            <button type="button" className="devax-btn devax-btn--ghost devax-btn--sm"
              onClick={() => void management.confirmPending()}>{canCheck ? copy.checkAgain : copy.reload}</button>
          )}
        </>
      )}
    </div>
  );
}
