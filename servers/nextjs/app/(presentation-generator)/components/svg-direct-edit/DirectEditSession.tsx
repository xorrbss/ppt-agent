"use client";

import { createContext, useContext, useEffect, useState, useSyncExternalStore, type ReactNode } from "react";
import type { Attempt, ElementHit, Scope } from "./api";

import type { ImageDraft } from "./ImageTools";

type Edit = {
  image: ImageDraft | null;
  slideId: string;
  index: number;
  revision: number;
  digest: string;
  target: ElementHit | null;
  text: string | null;
  attempt: Attempt | null;
  saving: boolean;
};

// Keep drafts in memory for this mounted document only. Virtualizing a slide
// or collapsing the canvas must not create a second save request.
function createSession() {
  let edits = new Map<string, Edit>();
  const listeners = new Set<() => void>();
  return {
    snapshot: () => edits,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    update(key: string, value: Edit | null, owner?: Attempt) {
      if (owner && edits.get(key)?.attempt !== owner) return;
      const next = new Map(edits);
      if (value) next.set(key, value);
      else if (!next.delete(key)) return;
      edits = next;
      listeners.forEach((listener) => listener());
    },
  };
}

const Session = createContext<ReturnType<typeof createSession> | null>(null);

export function DirectEditSession({ children }: { children: ReactNode }) {
  const [session] = useState(createSession);
  useEffect(() => {
    function warnBeforeLeaving(event: BeforeUnloadEvent) {
      if (![...session.snapshot().values()].some(hasPendingEdit)) return;
      event.preventDefault();
      event.returnValue = true;
    }
    window.addEventListener("beforeunload", warnBeforeLeaving);
    return () => window.removeEventListener("beforeunload", warnBeforeLeaving);
  }, [session]);
  return <Session.Provider value={session}>{children}</Session.Provider>;
}

export function useRetainedEdit(scope: Scope) {
  const [local] = useState(createSession);
  const session = useContext(Session) ?? local;
  const { presentationId, slideId, index, revision } = scope;
  const key = JSON.stringify([presentationId, slideId, index, revision]);
  const read = () => session.snapshot().get(key);
  const entry = useSyncExternalStore(session.subscribe, read, read);
  return {
    entry,
    retain(digest: string, target: ElementHit | null, text: string | null,
      attempt: Attempt | null = null, saving = false, owner?: Attempt, image: ImageDraft | null = null) {
      session.update(key, { slideId, index, revision, digest, target, text, attempt, saving, image }, owner);
    },
    release: (owner?: Attempt) => session.update(key, null, owner),
  };
}

function hasPendingEdit(edit: Edit) {
  return edit.saving || !!edit.attempt || !!edit.image ||
    (edit.text !== null && edit.text !== edit.target?.text);
}

const subscribeNone = () => () => {};

export function useDirectEditStatus(revision?: number) {
  const session = useContext(Session);
  const read = () => {
    if (!session) return null;
    for (const edit of session.snapshot().values()) {
      if (revision !== undefined && edit.revision !== revision) continue;
      const page = `${edit.index + 1}쪽`;
      if (edit.saving) return `${page} 직접 편집을 저장하고 있습니다.`;
      if (edit.attempt) return `${page} 직접 편집의 저장 결과를 확인하세요.`;
      if (hasPendingEdit(edit))
        return `${page}에 저장하지 않은 직접 편집이 있습니다.`;
    }
    return null;
  };
  return useSyncExternalStore(session?.subscribe ?? subscribeNone, read, () => null);
}

export function PreviousEditNotice({ revision }: { revision?: number }) {
  const session = useContext(Session);
  if (!session || revision === undefined) return null;
  return <EarlierEdits session={session} revision={revision} />;
}

function EarlierEdits({ session, revision }: { session: ReturnType<typeof createSession>; revision: number }) {
  const edits = useSyncExternalStore(session.subscribe, session.snapshot, session.snapshot);
  const previous = [...edits].filter(([, edit]) =>
    edit.revision !== revision && !edit.saving && hasPendingEdit(edit),
  );
  if (!previous.length) return null;
  return (
    <details className="max-h-36 shrink-0 overflow-auto border-b border-amber-200 bg-amber-50 px-4 py-2 text-sm">
      <summary className="cursor-pointer">이전 버전의 저장되지 않았거나 확인이 필요한 편집 {previous.length}건</summary>
      {previous.map(([key, edit]) => (
        <div key={key} className="mt-2 flex flex-wrap items-center gap-2">
          <span>이전 {edit.index + 1}쪽 · {edit.attempt ? "저장 결과를 확인해 주세요." : edit.image ? "저장하지 않은 이미지 편집입니다." : "작성한 문구를 복사할 수 있습니다."}</span>
          {edit.text !== null && <input className="devax-input min-w-0 flex-1" readOnly
            onFocus={(event) => event.target.select()} aria-label="이전 버전에서 작성한 문구" value={edit.text} />}
          <button type="button" className="devax-btn devax-btn--sm" onClick={() => session.update(key, null)}>
            {edit.attempt ? "확인 내역 닫기" : "초안 버리기"}
          </button>
        </div>
      ))}
    </details>
  );
}
