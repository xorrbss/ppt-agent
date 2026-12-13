import { useLocale } from "next-intl";
import type { UiLocale } from "@/i18n/locale";

const copy = {
  ko: {
    building: "자료를 분석하고 목차를 작성하고 있습니다.",
    preparing: "슬라이드 제작을 준비하고 있습니다.",
    admission: "제작 요청 확인",
    recovery: "작업 복구",
    reviewing: "목차와 페이지 순서를 확인해 주세요.",
    editing: "페이지별 내용을 수정하거나 순서를 바꾼 뒤 수정 적용을 눌러 주세요.",
    original: "원본 보존 요청은 원본 자료의 내용과 페이지 순서를 그대로 사용합니다.",
    failed: "목차를 불러오지 못했습니다. 다시 확인해 주세요.",
    followUp: "요청 대기 중 · 생성이 끝나면 내용을 확인하고 직접 보내세요.",
    editingLabel: "목차 편집",
    add: "페이지 추가",
    empty: "내용이 비어 있는 페이지를 채우거나 삭제해 주세요.",
    page: (n: number) => `${n}페이지 내용`,
    count: (n: number) => `목차 ${n}장`,
    completed: (n: number, total: number) => `슬라이드 ${n}/${total}장 완료`,
    finalizing: "최종 파일 생성 중",
    firstDraft: "첫 초안을 준비하고 있습니다. 저장되는 페이지부터 표시됩니다.",
    follow: "새 초안 따라가기",
    rendered: (n: number, total: number) => `초안 렌더링 ${n}/${total}장`,
    pageFailed: (n: number) => `${n}페이지 처리 실패`,
    reopen: "진행 상황 보기",
  },
  en: {
    building: "Analyzing your materials and writing the outline.",
    preparing: "Preparing to generate slides.",
    admission: "Checking request",
    recovery: "Recovery",
    reviewing: "Check the outline and page order.",
    editing: "Edit or reorder pages, then apply your changes.",
    original: "This request preserves the original content and page order.",
    failed: "Could not load the outline. Please try again.",
    followUp: "Draft on hold. Review and send it yourself when generation finishes.",
    editingLabel: "Edit outline",
    add: "Add page",
    empty: "Fill in or remove empty pages.",
    page: (n: number) => `Page ${n} content`,
    count: (n: number) => `Outline · ${n} pages`,
    completed: (n: number, total: number) => `${n}/${total} slides complete`,
    finalizing: "Preparing the final file",
    firstDraft: "Preparing the first draft. Pages appear as they are saved.",
    follow: "Follow new drafts",
    rendered: (n: number, total: number) => `Drafts rendered · ${n}/${total}`,
    pageFailed: (n: number) => `Page ${n} failed`,
    reopen: "View progress",
  },
} satisfies Record<UiLocale, object>;

export function useGenerationCopy() {
  return copy[useLocale()];
}
