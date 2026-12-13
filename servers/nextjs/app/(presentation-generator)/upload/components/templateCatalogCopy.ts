const en = {
  fileHelp: "Save an unlocked .pptx copy and try again.",
  search: "Find a design",
  favoritesOnly: "Favorites only",
  favorite: "Favorite",
  selectedVersion: "Selected version",
  retry: "Check that the PPTX opens without a password. Save a new copy and upload it under Manage to retry.",
  history: "Published versions",
  historyHelp: "Use a version for this presentation. The latest version stays unchanged.",
  upload: "Analyze a new PPTX",
  publishHelp: "Review and publish the analysis to add a version.",
  deleteHelp: "All versions will disappear from new presentation choices.",
};

const ko = {
  fileHelp: "암호 없이 열리는 .pptx 복사본을 저장해 다시 시도하세요.",
  search: "디자인 이름 검색",
  favoritesOnly: "즐겨찾기만",
  favorite: "즐겨찾기",
  selectedVersion: "선택한 버전",
  retry: "암호 없이 열리는 PPTX인지 확인하세요. 새 복사본을 저장한 뒤 해당 디자인의 관리 메뉴에서 다시 분석할 수 있습니다.",
  history: "등록 버전 보기",
  historyHelp: "이번 문서에 사용할 버전을 선택하세요. 최신 버전은 그대로 유지됩니다.",
  upload: "새 PPTX로 다시 분석",
  publishHelp: "분석 결과를 검토하고 등록하면 새 버전이 추가됩니다.",
  deleteHelp: "모든 버전이 새 문서의 디자인 선택 목록에서 사라집니다.",
};

export const templateCatalogCopy = (locale: string) => locale.startsWith("en") ? en : ko;
