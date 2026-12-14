"use client";
import { useEffect, useRef, useState } from "react";
import { templateCatalogCopy } from "./templateCatalogCopy";
import { useLocale, useTranslations } from "next-intl";
import { PresentationGenerationApi } from "../../services/api/presentation-generation";
import type { SvgTemplatePin } from "../../services/api/svg-templates";
import { resolveBackendAssetUrl } from "@/utils/api";
import { Button } from "@/components/ui/button";
import { ApiError, AUTH_SESSION_EXPIRED_EVENT } from "../../services/api/api-error-handler";
import { SvgTemplatesApi, type SvgTemplateCard, type SvgTemplateDetail, type SvgTemplateDraft } from "../../services/api/svg-templates";
import SvgTemplateReview from "./SvgTemplateReview";
import SvgTemplateAiImprove from "./SvgTemplateAiImprove";
import SvgTemplateDesignPreview from "./SvgTemplateDesignPreview";
import { matchesTemplatePin, validTemplateCard } from "./SvgDesignSkillSelection";
import SvgTemplateFontSubstitutions from "./SvgTemplateFontSubstitutions";
type ManagementChange = { kind: "updated" | "deleted" | "draft"; templateId: string; name?: string };

/** Catalogue actions operate on the observed head; existing document pins stay immutable. */
export default function SvgTemplateManagement({ card, busy, beginRequest, onChanged, onChoose, onEditing, previewEnabled }: {
  previewEnabled?: boolean;
  onChoose: (version: SvgTemplateCard) => void;
  onEditing: (id: string, editing: boolean) => void;
  card: SvgTemplateCard; busy: boolean;
  beginRequest: () => { isCurrent: () => boolean; finish: () => void };
  onChanged: (event: ManagementChange) => void;
}) {
  const t = useTranslations("svgTemplatePicker");
  const locale = useLocale();
  const catalogCopy = templateCatalogCopy(locale);
  const [managementOpen, setManagementOpen] = useState(false);
  const discardPrompt = locale.startsWith("en")
    ? "Discard your unsaved review changes?"
    : "저장하지 않은 검토 내용을 버리시겠습니까?";
  const [versions, setVersions] = useState<SvgTemplatePin[] | null>(null);
  const [replacement, setReplacement] = useState<File | null>(null);
  const [name, setName] = useState(card.name);
  const [copyName, setCopyName] = useState(t("managementCopyName", { name: card.name }).slice(0, 160));
  const [detail, setDetail] = useState<SvgTemplateDetail | null>(null);
  const [dirty, setDirty] = useState(false);
  useEffect(() => {
    if (!detail) return;
    onEditing(card.templateId, true);
    return () => onEditing(card.templateId, false);
  }, [card.templateId, detail, onEditing]);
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
  const run = async (action: () => Promise<void>, failureMessage?: string) => {
    if (busy || pending.current || !alive.current) return;
    const request = beginRequest();
    pending.current = true; setError("");
    try { await action(); }
    catch (error) { if (alive.current && request.isCurrent()) setError(error instanceof ApiError && error.status === 409 ? t("managementConflict") : failureMessage ?? t("managementFailed")); }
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
  return <details onToggle={event => setManagementOpen(event.currentTarget.open)} className="mt-3 border-t pt-2 text-xs">
    <summary className="cursor-pointer font-medium">{t("managementTitle")}</summary>
    <div className="mt-2 space-y-3">
      {card.pin && <div className="space-y-2">
        <Button type="button" size="sm" variant="outline" disabled={busy || dirty}
          aria-expanded={!!versions} onClick={() => {
            if (versions) { setVersions(null); return; }
            void run(async () => {
              const result = await SvgTemplatesApi.versions(card.templateId);
            if (!alive.current) return;
            if (!Array.isArray(result.versions) || !result.versions.every(pin => matchesTemplatePin(pin, card.templateId) && pin.revision <= head)) {
              setError(t("managementConflict")); return;
            }
            setVersions(result.versions);
            });
          }}>{catalogCopy.history}</Button>
        {versions && <div className="max-h-72 space-y-2 overflow-auto">
          <p>{catalogCopy.historyHelp}</p>
          {versions.map(pin => <div key={pin.revision} className="flex flex-wrap items-center gap-2">
            <img loading="lazy" className="w-1/3 rounded border object-contain" alt={`${card.name} v${pin.revision}`}
              src={resolveBackendAssetUrl(`/api/v1/ppt/svg-templates/v1/${encodeURIComponent(card.templateId)}/versions/${pin.revision}/preview`)} />
            <Button type="button" variant="outline" size="sm" disabled={busy || dirty} onClick={() => void run(async () => {
              const { template } = await SvgTemplatesApi.version(pin);
              if (!alive.current) return;
              if (!validTemplateCard(template) || template.provider !== "user" || template.templateId !== card.templateId || template.pin?.templateId !== card.templateId || template.registrationState === "archived" ||
                template.pin?.revision !== pin.revision || template.pin.digest !== pin.digest) {
                setError(t("managementConflict")); return;
              }
              // The catalogue state can describe a newer draft. This pin is already published.
              onChoose(template);
            })}>v{pin.revision} {t("choose")}</Button>
            {previewEnabled && managementOpen && <SvgTemplateDesignPreview card={card} historyPin={pin} disabled={busy || dirty || confirmDelete} />}
          </div>)}
        </div>}
      </div>}
      {(card.registrationState === "ready" || card.registrationState === "failed") && <form
        className="space-y-2 rounded border p-2" onSubmit={event => {
          event.preventDefault();
          if (!replacement || !/\.pptx$/i.test(replacement.name) || dirty) return;
          void run(async () => {
            const admission = await PresentationGenerationApi.uploadDoc([replacement], `svg-template:${crypto.randomUUID()}`);
            if (!alive.current) return;
            await SvgTemplatesApi.register({ templateId: card.templateId, expectedHeadRevision: head,
              name: card.name, referenceSnapshotId: admission.referenceSnapshotId, registrationMode: "framed" });
            openChangedDraft();
          });
        }}>
        <label className="block font-medium">{catalogCopy.upload} · v{head + 1}
          <input className="mt-2 block w-full" type="file" accept=".pptx" disabled={busy || dirty}
            onChange={event => setReplacement(event.target.files?.[0] ?? null)} />
        </label>
        <p>{replacement && !/\.pptx$/i.test(replacement.name) ? catalogCopy.fileHelp : catalogCopy.publishHelp}</p>
        <Button type="submit" size="sm" disabled={busy || dirty || !replacement || !/\.pptx$/i.test(replacement.name)}>{t("startAnalysis")}</Button>
      </form>}
      <form onSubmit={event => { event.preventDefault(); if (dirty) return; void run(async () => {
        await SvgTemplatesApi.update(card.templateId, { expectedHeadRevision: head, name: name.trim() });
        if (alive.current) completed.current = { kind: "updated", templateId: card.templateId, name: name.trim() };
      }); }}>
        <label className="block">{t("templateName")}<input className="mt-1 w-full rounded border p-2" value={name} maxLength={160} disabled={busy || dirty} onChange={event => setName(event.target.value)} /></label>
        <Button className="mt-2" type="submit" size="sm" variant="outline" disabled={busy || dirty || !name.trim() || name.trim() === card.name}>{t("managementRename")}</Button>
      </form>
      {card.pin && card.registrationState === "ready" ? <>
        <Button type="button" size="sm" variant="outline" disabled={busy || !!detail} onClick={() => void run(async () => {
          const result = await SvgTemplatesApi.detail(card.templateId);
          if (!alive.current) return;
          if (!validTemplateCard(result.template, true) || result.template.provider !== "user" || result.template.templateId !== card.templateId || result.template.pin?.templateId !== card.templateId ||
              result.template.pin.digest !== card.pin?.digest || result.template.pin?.revision !== head) { setError(t("managementConflict")); return; }
          setDetail(result); setDirty(false);
        })}>{t("managementReview")}</Button>
        {card.provider === "user" && card.kind === "framed" && head === card.pin.revision && (
          <SvgTemplateAiImprove key={head} sourceName={card.name} sourceRevision={head}
            disabled={!managementOpen || busy || !!detail || confirmDelete}
            onCreate={async (name, aiImprove, failureMessage) => {
              let accepted = false;
              await run(async () => {
                const result = await SvgTemplatesApi.clone(card.templateId, { name, expectedHeadRevision: head, aiImprove });
                const id = result.template.templateId;
                if (!id || id === card.templateId || !result.operationId) throw new Error("template_draft_not_started");
                if (alive.current) {
                  completed.current = { kind: "draft", templateId: id };
                  accepted = true;
                }
              }, failureMessage);
              return accepted;
            }} />
        )}
        {draft ? <div className="space-y-2 rounded border bg-slate-50 p-2">
          <SvgTemplateReview draft={draft} busy={busy} onDirtyChange={setDirty} onSave={async (frameReviews, representativeFrameId, designInstructions) => run(async () => {
            const result = await SvgTemplatesApi.update(card.templateId, { expectedHeadRevision: head, frameReviews, representativeFrameId, designInstructions });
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
          <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => {
            if (dirty && !window.confirm(discardPrompt)) return;
            setDetail(null);
            setDirty(false);
          }}>{t("managementCancelEdit")}</Button>
        </div> : null}
        <form onSubmit={event => { event.preventDefault(); if (dirty) return; void run(async () => {
          const result = await SvgTemplatesApi.clone(card.templateId, { name: copyName.trim(), expectedHeadRevision: head });
          if (alive.current) completed.current = { kind: "draft", templateId: result.template.templateId };
        }); }}>
          <label className="block">{t("managementCloneName")}<input className="mt-1 w-full rounded border p-2" maxLength={160} value={copyName} disabled={busy || dirty} onChange={event => setCopyName(event.target.value)} /></label>
          <Button className="mt-2" type="submit" size="sm" variant="outline" disabled={busy || dirty || !copyName.trim()}>{t("managementClone")}</Button>
        </form>
      </> : null}
      {confirmDelete ? <div className="space-y-2 rounded border border-rose-200 p-2">
        <p>{t("managementDeleteHelp")}</p>
        <p>{catalogCopy.deleteHelp}</p>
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
