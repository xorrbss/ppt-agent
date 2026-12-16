# P03 · Wave0 제품 경로와 Wave1 비교 절차

기준 `fb5d3ea4c` 정적 감사. 경로는 `servers/fastapi` 기준, API 공통 접두사는 `/api/v1/ppt`다. **업로드의 Fast·Premium은 V1 품질 선택이다.** Next.js의 `studio-v2/page.tsx`는 `/upload`로 이동한다. `UploadPage.tsx`와 `uploadGenerationHandlers.ts`는 품질과 등록 핀을 전달한다. Studio V2에는 같은 품질 스위치가 없다. 아래 네 결과를 별도 표본으로 기록한다.

## 지침과 모델이 갈리는 지점

- V1 등록은 `services/svg_templates/registration.py` → `skill_extraction/runtime.py` → `request.py`에서 구조·이미지 근거와 응답을 검증하고 지침 문장으로 변환한다. 추출은 gpt-6.3-astra/high다. 게시 버전은 `catalog.py`와 `generation.py`에서 핀·캔버스·모드를 대조한다. `services/generation_core/authoring/design_skill/{selection,prompt}.py`는 페이지 신호로 지침 구간을 선택한다. 추출 관찰 전체가 전달되지는 않는다. 전체·선택 지침 해시를 구분한다.
- V1 Fast는 `services/generation_core/drivers/svg/author.py`의 등록 원문 전체 페이지 free-svg 최초 시도 등 조건에서 로컬 배치를 먼저 시도한다. 적합하면 해당 페이지 작성 호출은 0회다. 부적합 시 모델 허용 여부에 따라 일반 작성 또는 실패로 갈린다. Premium은 이 최적화를 건너뛴다. `svg_design_skill_policy.py`와 `author_slide_svg.py`에서 현행 스킬 페이지는 gpt-6.3-astra/low, 무버전 기존 정책은 gpt-6.2-sol/medium이다. 스킬 미적용 요청은 별도 모델 결정 경로다.
- V2 `services/studio_v2/source_theme.py`·`design_package.py`의 guided-v1은 등록 프레임과 검증된 사례의 구조·배치·로컬 스타일을 사용한다. 사례 부재와 V1 선택 지침 미전달을 구분한다. `director.py`의 engine은 모델 없이 계획하고 auto는 작성 호출이 가능하다. `author.py`는 Codex gpt-6.3-astra/low를 검사한다.
- V2 Premium은 기존 본문 위의 벡터 또는 제한된 재배치다. `premium_direction.py`의 관계 단서와 `premium_author.py`의 상자·색·역할 요약을 사용한다. 라벨은 최대 24개 각 48자, 문맥은 첫 6개 후보 각 64자다. 입력 예산 초과 시 고정 그룹 정보와 대표 라벨, 이어 구조 단서를 덜어낸다. 모델 입력 축약과 최종 원문 누락은 별도로 판정한다.

## Wave1 실행 순서

1. 승인된 격리 제품 환경에서 PostgreSQL·작업 컨트롤러·렌더러·폰트·동일 소유자 세션과 모델 사용 승인, 가격표 및 한도를 확인한다. 공통 입력은 순서가 고정된 동일 3장 PPTX 바이트로 준비하고 SHA-256과 장별 텍스트·이미지·표·차트 기준을 보관한다. `GET /svg-templates/v1`과 해당 템플릿의 `/versions/{revision}`에서 게시된 비내장 스킬과 프레임·캔버스 호환성을 확인해 templateId·revision·digest를 고정한다. 등록 재현이 별도로 승인된 경우만 `scripts/svg_template_eval/register_template.py`의 등록·게시 결과를 사용한다.
2. **V1 Fast와 Premium** — 업로드의 원문 보존 경로에서 `POST /source-content/v1/analyze`로 받은 manifestPin과 제품의 contentPolicy를 고정한다. sourceMode는 source_content_restyle, svgTemplateMode는 template-redesign, svgTemplatePin과 필요 시 동일한 svgTemplateFrameMap을 사용한다. 실제 생성 요청의 sourceContentManifestPin을 유지하고 generationQuality만 fast와 premium으로 바꾼다. `scripts/svg_template_eval/run_eval.py run`에 각 요청을 --payload로 주고 --runs 1, 서로 다른 --label·--out, 같은 --base·승인된 DB 연결, --pptx로 각각 한 번 실행한다. 이 도구는 `POST /presentation/generate/async` 후 DB를 조회한다. 접근 불가 시 제품 UI에서 각각 실행하고 작업 내역으로 확인한다. 별도 유료 심사는 끈다.
3. **V2 엔진 기준선** — `POST /studio-v2/documents`에 multipart로 같은 file, pages=1,2,3, mode=engine, variant=template, frame_policy=registered, body_layout=guided-v1, template_pin에 같은 핀 JSON을 전달한다. `GET /studio-v2/documents/{ticket}`에서 전체와 각 장 ready, 순서·핀·배치를 확인한다. 기본 adaptive-v1과 body_layout을 받지 않는 render/source는 후속 Premium 비교에 부적합하다.
4. **V2 Premium** — 위 문서를 부모로 `POST /studio-v2/documents/{ticket}/pages/{number}/premium?strategy=reflow`를 원본 장 번호마다 한 번씩 요청한다. 매번 자식 티켓 전체가 ready일 때만 다음 부모로 삼고 premium_pages 누적과 전략을 확인한다. 기본 vectors는 별도 조건이다. 이동 가능 문구 부족·보류·실패는 그대로 기록한다. 불명확한 응답은 내역부터 복구한다.
5. **편집과 다운로드** — 비교본부터 저장한다. V2는 각 티켓으로 `POST /studio-v2/export`에 ticket·format=pptx를 보내고 202이면 Retry-After에 따라 같은 내보내기 상태를 확인한다. 바이너리 응답의 X-Studio-Operation·X-Studio-Artifact, 크기와 SHA-256을 연결한다. `GET …/pages/{number}/text`의 revision과 허용 항목으로 `POST …/documents/{ticket}/edit` 후 자식만 재확인한다. Premium은 재배치된 독립 문구만 가능하다. V1은 생성된 발표 편집기에서 별도 사본의 동일 문구를 수정·저장·재개방하고 PPTX를 내보낸다. 양쪽 모두 다운로드 3장 순서와 원문·수정분·네이티브 개체, PowerPoint 읽기 전용 열기를 대조한다.

## 기록과 한계

V1은 작업별 제공자 호출과 `authoring/skill_usage/integration.py`의 활성 범위 집계를 대조한다. 등록·작성·재시도·심사 비용을 분리한다. V2는 `jobs.py`·`operation.py`·`premium_request.py`에서 문서별 모델·호출·입출력 토큰·경과시간을 기록한다. 자식마다 새 집계이므로 기준선과 각 자식을 따로 수집한다. 미상 토큰은 미상으로 유지한다. 문서 통계만으로 실청구액은 확인할 수 없다.

`scripts/studio_design_evidence.py --folder`와 --baseline은 오프라인 대조용이다. started/current/download JSON과 도구가 요구하는 고정 PPTX·장별 SVG 파일명을 별도 증거 폴더에 맞춘다. 원본 해시와 요청 조건은 독립 확인하고 모델이 다른 쌍은 동등 자원 비교에서 제외한다. 이번 감사에서는 제품·DB·사용자 자료·키 접근, 호출과 테스트를 수행하지 않았다. 실제 사용 가능한 핀, 경로별 호출·비용·품질, 편집·내보내기와 다른 콘텐츠·템플릿에서의 재현성은 미확인이다.
