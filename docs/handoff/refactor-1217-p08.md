# Wave 2 P08 정적 감사

기준 7cda91773 · ppt-1217-p08 · 항목 14, 15, 33 분류만 수행. 삭제·이전·의존성 변경은 없었다. 첫 독립 변경으로 GenerateActionRow 단일 파일 검토를 권한다.

## 14 Next.js

Git 추적 app 하위 page와 route 관례 파일을 집계했다. 괄호 그룹을 URL에서 제외한 파일 기반 진입점이며 접근 권한과 실제 방문 여부는 판정하지 않았다.

- 페이지 14개 — /, /admin, /dashboard, /settings, /theme, /authored-vnext/master-setup, /documents-preview, /outline, /presentation, /public-v2, /studio-v2, /studio-v2/history, /upload, /p/[token]
- /api 아래 12개 — can-change-keys, csp-report, decompose-documents, decompose-documents/jobs, decompose-documents/jobs/[jobId], export-presentation, health, outline-stream/[id], read-file, runtime-config, upload-limits, user-config
- /api/v2 아래 6개 — artifacts/[artifactId]/download, operations/[operationId], operations/[operationId]/cancel, operations/[operationId]/events, presentations/[presentationId]/exports, presentations/generations

보존할 사용 경로에는 upload 페이지의 UploadPage, Header, GenerationPageFrame 참조와 MasterStudioCanvas의 master-canvas-adapter 동적 로딩이 있다. loading, global-error, not-found, layout과 Cypress 진입 파일은 일반 import 부재로 판정하지 않는다. SourceContentSummaryPanel과 KeyboardShortcutsDialog는 제품 연결이 불명확하지만 tests/i18n-audited-surfaces.test.mjs에 이름이 남아 있어 테스트 계약부터 확인한다. devax-state는 CSS 명칭과 겹쳐 별도 보류한다.

아래 경로 기준은 servers/nextjs/app/(presentation-generator)이다. 추적 TSX의 파일명과 import·재수출·require 경로를 비교한 뒤 후보별 심벌을 서버 양쪽, 테스트, scripts, Dockerfile, Bitbucket 설정에서 역검색했다. 문자열 조합 로더와 외부 소비자는 미확인이다.

|독립 후보|판단 근거와 위험|후속 변경 시 최소 확인|
|---|---|---|
|upload/components/upload-page/GenerateActionRow.tsx|동명 참조가 자체 파일에만 있다. 업로드 동작의 조건부 노출 경로를 놓칠 위험이 있다.|업로드 화면에서 입력 전후 생성 버튼 활성 조건 확인. 실제 생성 제외|
|outline/components/OutlineItem.tsx|프론트 동명 참조는 자체 파일뿐이다. 백엔드 동명 모델은 별개로 보호한다.|기존 아웃라인 항목 편집 확인|
|servers/nextjs/components/ui/separator.tsx 및 @radix-ui/react-separator|해당 import는 래퍼 한 곳이며 ui/separator 소비 경로를 찾지 못했다. 공유 UI 외부 소비 가능성이 있다.|래퍼와 직접 선언을 한 단위로 검토하고 프론트 타입 검사. 전이 패키지 강제 제거 금지|

## 15 의존성

루트와 프론트 package.json의 일반·개발 선언, 백엔드 pyproject.toml의 주 의존성을 대상으로 추적 소스의 패키지명과 모듈명, 동적 로딩, 설정, 테스트와 도구 참조를 대조했다. 문자열 일치는 사용 확정 근거로 삼지 않았다. CI의 npm ci, test:next-ci, uv sync 및 릴리스 검증 스크립트 연결을 고려했다.

- 루트 3종 모두 유지. resources/document-extraction/liteparse_runner.mjs에서 @llamaindex/liteparse, sharp, tesseract.js를 참조한다. Dockerfile의 LiteParse·OCR 의존성, liteparse_service.py의 LITEPARSE_IMPORT_CHECK_TIMEOUT_SECONDS와 관련 단위 테스트, generate-brand-icons.mjs도 보존한다.
- 프론트는 위 Radix 한 건만 조건부 후보. sharp는 프론트 직접 import가 희박해도 Next 이미지 처리와 설치 위치를 확인하기 전 유지한다. @babel/core와 preset, loader, @types 계열은 Cypress·빌드·타입 해석 영향으로 유지한다. 루트 설치로 대체 가능하다고 가정하지 않는다. package-lock.json은 선언과 함께 관리한다.
- 백엔드 주 의존성 26종 중 pathvalidate는 독립 재검토 후보. Python import 및 로더 검색에서 발견되지 않았고 uv.lock에서 본인과 프로젝트 외 요구자를 찾지 못했다. 외부 플러그인과 파일명 정규화 경로가 위험하다. 후속 변경 시 격리 환경에서 해당 패키지가 없는 상태로 파일명 처리 테스트를 확인한다. greenlet은 SQLAlchemy 잠금 의존성이 있어 보존한다. aiomysql, aiosqlite, asyncpg, psycopg는 연결 URL에 따른 로딩을 고려해 유지한다. python-pptx와 pptx, google-genai와 google.genai 등 배포명과 모듈명 차이를 고려했다. 나머지는 제거 근거 부족으로 유지한다.

## 33 실험 자료

docs/experiments/authored-vnext 아래 Git 추적 파일의 첫 디렉터리별 집계 124개. 제품·스크립트·CI의 직접 경로 검색과 실험 폴더 밖 문서의 디렉터리명 역참조를 구분했다.

|분류|대상|판단|
|---|---|---|
|필수 보호 105개|03-ooxml-roundtrip 60, 04-renderer-security 44, 05-renderer-isolation-implementation 1|외부 문서 참조가 있다. 독립 패키지·벤더, 보안 코퍼스와 격리 구현 기록을 함께 보존한다.|
|이전 후보 8개|01-generation-baseline|직접 제품 경로와 외부 문서의 폴더명 참조를 찾지 못했다. 하네스·픽스처·가드레일과 설명을 폴더째 보관할 후보이다. 상대 경로와 외부 실행 절차를 확인하고 이전 전후 파일 해시 및 링크를 대조한다.|
|미확인 11개|02-master-vertical-slice 8, 06-master-aware-e2e 3|마스터 계약·재현성·Office 확인 자료와 E2E 증거의 대체 여부가 불명확하다. 소유자와 검증 경로 확인까지 현 위치 유지.|

범위 밖의 contracts 증거, 런타임 자료, 자격 증명과 사용자 파일은 그대로 보호한다. 정적 조사만 수행했다. 위 후속 검증은 실행하지 않았으며 빌드·런타임·Office·배포 판정은 포함하지 않는다.
