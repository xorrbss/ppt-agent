"use client";
import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { ApiError, AUTH_SESSION_EXPIRED_EVENT } from "../../services/api/api-error-handler";
import { SvgTemplatesApi, type SvgTemplateCard, type SvgTemplateDetail, type SvgTemplateDraft } from "../../services/api/svg-templates";
import SvgTemplateReview from "./SvgTemplateReview";
import SvgTemplateFontSubstitutions from "./SvgTemplateFontSubstitutions";
type ManagementChange = { kind: "updated" | "deleted" | "draft"; templateId: string; name?: string };

/** Catalogue actions operate on the observed head; existing document pins stay immutable. */
export default function SvgTemplateManagement({ card, busy, beginRequest, onChanged }: {
  card: SvgTemplateCard; busy: boolean;
  beginRequest: () => { isCurrent: () => boolean; finish: () => void };
  onChanged: (event: ManagementChange) => void;
}) {
  const t = useTranslations("svgTemplatePicker");
  const [name, setName] = useState(card.name);
  const [copyName, setCopyName] = useState(t("managementCopyName", { name: card.name }).slice(0, 160));
  const [detail, setDetail] = useState<SvgTemplateDetail | null>(null);
  const [dirty, setDirty] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [error, setError] = useState("");
  const alive = useRef(true);
  const pending = useRef(false);
  const completed = useRef<ManagementChange | null>(null);
  useEffect(() => {
    alive.current = true;
    const invalidate = () => { alive.current = false; };
    window.addEventListener(AUTH_SESSION_EXPIRED_EVENT, invalidate);
    window.addEventListener("presenton:auth-logout", invalidate);
    return () => { alive.current = false; window.removeEventListener(AUTH_SESSION_EXPIRED_EVENT, invalidate); window.removeEventListener("presenton:auth-logout", invalidate); };
  }, []);
  const run = async (action: () => Promise<void>) => {
    if (busy || pending.current || !alive.current) return;
    const request = beginRequest();
    pending.current = true; setError("");
    try { await action(); }
    catch (error) { if (alive.current && request.isCurrent()) setError(error instanceof ApiError && error.status === 409 ? t("managementConflict") : t("managementFailed")); }
    finally {
      pending.current = false;
      const change = completed.current; completed.current = null;
      const current = request.isCurrent();
      request.finish();
      if (alive.current && current && change) onChanged(change);
    }
  };
  const head = card.headRevision ?? card.pin?.revision ?? 0;
  const draft: SvgTemplateDraft | null = detail ? { ...detail, operationId: "" } : null;
  const openChangedDraft = () => { if (alive.current) { setDetail(null); setDirty(false); completed.current = { kind: "draft", templateId: card.templateId }; } };
  return <details className="mt-3 border-t pt-2 text-xs">
    <summary className="cursor-pointer font-medium">{t("managementTitle")}</summary>
    <div className="mt-2 space-y-3">
      <form onSubmit={event => { event.preventDefault(); void run(async () => {
        await SvgTemplatesApi.update(card.templateId, { expectedHeadRevision: head, name: name.trim() });
        if (alive.current) completed.current = { kind: "updated", templateId: card.templateId, name: name.trim() };
      }); }}>
        <label className="block">{t("templateName")}<input className="mt-1 w-full rounded border p-2" value={name} maxLength={160} disabled={busy} onChange={event => setName(event.target.value)} /></label>
        <Button className="mt-2" type="submit" size="sm" variant="outline" disabled={busy || dirty || !name.trim() || name.trim() === card.name}>{t("managementRename")}</Button>
      </form>
      {card.pin && card.registrationState === "ready" ? <>
        <Button type="button" size="sm" variant="outline" disabled={busy || !!detail} onClick={() => void run(async () => {
          const result = await SvgTemplatesApi.detail(card.templateId);
          if (!alive.current) return;
          if (result.template.pin?.digest !== card.pin?.digest || result.template.pin?.revision !== head) { setError(t("managementConflict")); return; }
          setDetail(result); setDirty(false);
        })}>{t("managementReview")}</Button>
        {draft ? <div className="space-y-2 rounded border bg-slate-50 p-2">
          <p>{t("managementVersionHelp")}</p>
          <SvgTemplateReview draft={draft} busy={busy} onDirtyChange={setDirty} onSave={async (frameReviews, representativeFrameId) => run(async () => {
            const result = await SvgTemplatesApi.update(card.templateId, { expectedHeadRevision: head, frameReviews, representativeFrameId });
            if (!result.operationId) throw new Error("template_draft_not_started");
            openChangedDraft();
          })} />
          <SvgTemplateFontSubstitutions draft={draft} busy={busy || dirty} onApply={async fontSubstitutions => {
            let started = false;
            await run(async () => {
              const result = await SvgTemplatesApi.update(card.templateId, { expectedHeadRevision: head, fontSubstitutions });
              if (!result.operationId) throw new Error("template_draft_not_started");
              if (alive.current) { started = true; openChangedDraft(); }
            });
            return started;
          }} />
          <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => { setDetail(null); setDirty(false); }}>{t("managementCancelEdit")}</Button>
        </div> : null}
        <form onSubmit={event => { event.preventDefault(); void run(async () => {
          const result = await SvgTemplatesApi.clone(card.templateId, { name: copyName.trim(), expectedHeadRevision: head });
          if (alive.current) completed.current = { kind: "draft", templateId: result.template.templateId };
        }); }}>
          <label className="block">{t("managementCloneName")}<input className="mt-1 w-full rounded border p-2" maxLength={160} value={copyName} disabled={busy} onChange={event => setCopyName(event.target.value)} /></label>
          <Button className="mt-2" type="submit" size="sm" variant="outline" disabled={busy || dirty || !copyName.trim()}>{t("managementClone")}</Button>
        </form>
      </> : null}
      {confirmDelete ? <div className="space-y-2 rounded border border-rose-200 p-2">
        <p>{t("managementDeleteHelp")}</p>
        <Button type="button" size="sm" variant="destructive" disabled={busy || dirty} onClick={() => void run(async () => {
          await SvgTemplatesApi.remove(card.templateId, head);
          if (alive.current) completed.current = { kind: "deleted", templateId: card.templateId };
        })}>{t("managementDeleteConfirm")}</Button>
        <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => setConfirmDelete(false)}>{t("managementCancel")}</Button>
      </div> : <Button type="button" size="sm" variant="ghost" disabled={busy || dirty} onClick={() => setConfirmDelete(true)}>{t("managementDelete")}</Button>}
      {error ? <p role="alert" className="text-rose-700">{error}</p> : null}
    </div>
  </details>;
}
