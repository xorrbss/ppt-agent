# P07 · FastAPI 생성 경로와 미도달 후보 감사

2026-12-17 · Wave 2 · 항목 12, 13, 16, 17 · 기준 `7cda91773` · `ppt-1217-p07`

승인 설계의 §3.1과 정밀 감사 단계에 맞춘 P08·P09·P10 인계다. 아래 경로는 별도 표시가 없으면 `servers/fastapi` 기준이다. **삭제 확정 0건**이다. 먼저 분리할 수 있는 것은 구 편집 API의 차단 이후 본문 두 곳과 외부 호출이 발견되지 않은 작은 모듈들이다. 기존 응답, 저장 자료, 작업 재시도와 내보내기 증명은 유지한다.

## 13 · 정적 연결 수와 재현 기준

| 단계 | 연결 | 잔여 | 판독 |
|---|---:|---:|---|
| Git 추적 Python 모듈 |  | 1,422 | 루트 포함. tests, scripts, evaluation, alembic, vendor 하위 제외 |
| server, mcp_server, services.workspace_operation_worker | 1,334 | 88 | 모듈 안쪽 import까지 포함한 합집합 |
| 작업 카탈로그의 처리기 모듈 14개와 utils.authored_renderer_worker, services.svg_templates.source_pdf_worker 추가 | 1,371 | 51 | 37개 추가 연결. 이미 연결된 루트 중복 제외 |

재현하려면 기준 트리의 위 파일들을 확장자 없이 점 경로로 바꾸고 패키지 초기화 파일은 별도 노드로 둔다. Python AST의 모든 Import와 ImportFrom을 순회한다. 상대 경로는 파일의 부모 패키지로 해석하고 from 대상과 그 아래 각 가져온 이름, 각 상위 패키지의 초기화 파일이 목록에 있으면 간선을 둔다. 각 단계 루트의 전이 폐쇄를 구한다. 추가 루트는 카탈로그의 Handler로 끝나는 클래스 문자열에서 마지막 요소를 제외하고 services를 붙인다. 문자열 단독 참조와 외부 명령은 아래에서 별도 대조했다.

설계서의 198개는 이번 집합과 동일한 파일 목록·루트라는 근거가 없다. 차감해 제거 수를 계산할 수 없다. 함수 내부, 조건부, 타입 전용 import도 포함해 실제 실행보다 넓게 잡힌다. 반대로 환경 설정, 외부 소비자, 플러그인, 조합한 문자열은 빠질 수 있다. 잔여 51개에는 명시적으로 실행되는 source_review_worker도 있다. 이 수치는 제품 사용 빈도나 실행 성공을 의미하지 않는다.

## 12·16 · 진입점과 호출 증거

| 경계 | 기준 위치 및 연결 | 판정 |
|---|---|---|
| HTTP / MCP | 루트 start.js 343·363·459, scripts/start-local-stack.ps1 509·517 → server.py → api/main.py → api/v1/ppt/router.py 48–108의 정적 조합. api/main.py에는 공개 v2와 관리·인증 등도 연결된다. mcp_server.py 58은 OpenAPI로 도구를 구성한다. | 화면에서 링크가 없어도 경로·스키마 제거는 별도 호환 변경이다. MCP는 선택 실행이다. |
| 작업 분배 | services/workspace_operation_worker.py 107·146–164, public_worker_profiles.py와 workspace_operation_catalog.py 39–120·149. 21개 작업 정의가 generation, export, embedded로 나뉜다. 모듈 import 후 클래스 이름을 조회한다. | 처리기 파일명 직접 검색만으로 삭제 금지. presentation.delete, raster.analysis 및 하위 source_content/raster 계열, 편집·재생성·내보내기 처리기가 추가 연결된다. 저장된 작업 종류와 복구 경로를 보존한다. |
| 기존 Presenton | endpoints는 api/v1/ppt/endpoints 기준. presentation_generate.py 73–84의 동기 요청은 presentation_generate_admission.py 20–35에서 SQLite 로컬 외 410, 로컬도 전략 확인 후 422. 비동기는 별도 런타임 확인 후 queue_presentation_generation에 도달 가능하다. 상태 조회와 취소는 별개이며 취소도 쓰기 게이트를 거친다. | 동기 생성 본체로 오인하지 않는다. 비동기 큐·상태 모델과 다른 모듈이 가져오는 파이프라인 심벌을 보존한다. |
| 구 편집 및 아웃라인 | endpoints/slide.py 29·79·154. SVG 미리보기는 읽기 경로다. 두 편집 요청은 85·161에서 services/workspace_legacy_write_gate.py 31–49로 진입해 501 또는 409로 종료한다. outlines.py는 같은 파일 52–88의 별도 부트스트랩 예외를 쓴다. | 차단 뒤 편집 본문은 아래 D1·D2. 공통 게이트, CRUD·버전·페이지 라우터, staging 아웃라인 예외까지 삭제하면 안 된다. |
| Authored 잔존 | services/generation_core/admission/strategy.py 48–109는 전략 판독과 신규 허가를 분리한다. 기본 svg, 명시 authored와 deck-ir은 거부된다. endpoints/authored.py 77–155의 캔버스·스타일·샘플, router.py의 authored_vnext.master 및 compatibility_migration, presentation_template.py의 SVG 헤더 적용·복원은 별도 기능이다. | 과거 값 해석, 거부 코드, 스타일 자산, 마이그레이션을 보존한다. template.apply와 design.apply는 같은 workspace_authored_template_operation_handler를, 단건·배치 미리보기는 workspace_authored_preview_operation_handlers를 쓴다. |
| SVG 생성 | presentation_generation_operation_handler.py 200·232·318에서 지연 import, 저장 요청 복원·전략 검사 후 generate_presentation_handler 호출. presentation_generation_pipeline.py 581–600·1337–1339 → svg_presentation_service.generate_svg_presentation. 같은 처리기 129·529에는 AuthoredSlideCheckpoint와 진행 추적이 남는다. | 일반 생성·재시도 기준 구현이다. 템플릿 버전과 디자인 스킬 고정, 원본 스냅샷, 체크포인트와 취소 검사를 함께 보존한다. |
| Studio | endpoints/studio_v2.py 39·64·184·207–260. 즉시 preview와 문서 작업을 구분한다. services/studio_v2/jobs.py 23·53 → studio.compose → operation.py 76·229의 compose 및 페이지 처리. publication.py 10–13·71–108은 등록 프레임 분기와 SVG 발행·렌더링을 사용한다. export는 publish_for_export 후 workspace 명령과 아티팩트 다운로드로 이어진다. | 문서 티켓, 편집 이력, 재시도, 명시적 premium 요청을 보존한다. 렌더 요청을 일반 생성으로 자동 전환하지 않는다. |
| 내보내기 | workspace_quality_export_operation_handlers.py 127 → svg_export_operation.py 966·1025·1591–1661 → 번들·격리 실행·아티팩트 발행. public_export_operation.py 159 → isolated_worker_process.py 224–248·361은 환경의 PUBLIC_*_WORKER_COMMAND_JSON으로 argv를 결정한다. 루트 scripts/start-public-v2-rc.ps1 308과 FastAPI scripts/fake_llm_e2e/run_backend.sh 36은 workers.public_export_worker를 지정한다. | worker 23행에서 public_svg_export_worker를 가져온다. 이 모듈은 svg_export_operation.py 34에서도 참조한다. 실행 파일 설정과 실제 배포값은 별개다. |
| 브라우저·PDF | utils/slide_capture_worker_client.py 147, renderer_worker_policy.py 107과 루트 Dockerfile 94–98·132 → utils.authored_renderer_worker. contracts/authored-renderer의 source_manifest, import_closure, stage_sources도 연결된다. services/svg_templates/source_review.py 198–199는 별도 Python으로 source_review_worker를 실행하고 600에서 source_pdf_worker의 증명을 확인한다. 후자도 자체 실행 경로 193이 있다. | SVG 검증 공용이다. 이름을 바꾸려면 명령·이미지 소스 목록·프레임 통신·폰트·검증 증명을 함께 이전한다. |
| 도구·CI·DB | 루트 bitbucket-pipelines.yml 65·82·127의 SVG 부분집합, 스타일 샘플 검사와 기준선 절차, Dockerfile의 폰트 준비, scripts/build-authored-style.py 16을 별도 취급한다. migrations.py, alembic/env.py와 versions는 서버 외 진입점이다. | pyproject.toml의 경로 목록은 실행 증거로 계산하지 않는다. Alembic 과거 revision과 SQL 모델은 Python 호출 수만으로 정리하지 않는다. |

## 13 · 잔여 51개 대장

아래에서 접두사 없는 이름은 services 아래다. 각 묶음은 한 번만 센다. 외부 대조는 대상 모듈명·대표 심벌을 FastAPI 코드와 테스트, 루트 scripts·contracts·시작 파일·CI에서 검색하고 정의 자체, 테스트, 직접 실행, 마이그레이션을 구분했다.

| 수 | 모듈 또는 공통 접두사 아래의 파일 | 근거와 조치 |
|---:|---|---|
| 3 | 루트 migration_generation_lineage, public_quota_reconciliation, svg_templates.source_review_worker | 각각 Alembic e4b7c9d2a1f0, c6e8a0f2b4d7 및 d4a7c9e1b3f6, 별도 Python 실행에서 사용한다. 유지. |
| 5 | workers.public_export_worker, workspace_export_quality_evidence, utils.artifact_style_builder, utils.authored_style_converter, utils.authored_style_conversion_io | 위 격리 실행, scripts/seed_public_v2_export_snapshot.py 26, 루트 스타일 빌더와 변환 의존성이다. 도구로 구분해 유지. |
| 3 | svg_templates.extraction의 transfer_preview, comparison, preview_fonts | transfer_preview.py 77에 직접 실행 진입점이 있다. 비교·폰트 증명 묶음으로 유지한다. |
| 2 | models.authored_vnext.semantic의 release_authority_v3, readiness | 증명과 권한 스키마다. e4f8a1c3d5b7의 관련 저장 구조가 있으며 모델 직접 호출 증거와 구분한다. 저장 자료 역직렬화와 외부 계약 확인까지 보류. |
| 5 | authored_quality_receipt_v3_helpers, authored_quality_receipt_v3_pipeline, authored_visual_review_evidence, authored_vnext.slide_quality_acceptance, public_quality_receipt_v3_projection | pipeline과 projection은 상호 참조한다. test_authored_quality_receipt_v3_pipeline, test_quality_receipt_event_allocation 및 수용 판정 테스트가 있다. 과거 증명 재생과 발행 승인 소유권 확정까지 유지. |
| 7 | source_content의 coverage, browser_readback, browser_readback_inspection, source_run_segments, source_runs, source_stamp_dom, text_stamping | coverage는 위 증명에서 참조한다. 나머지는 브라우저 판독·문자 구간 및 DOM 표식 체인이다. test_source_content_browser_readback과 test_source_content_source_runs에 소비자가 있다. 원문·이미지·표 보존을 입증하기 전 제거 금지. |
| 11 | utils.authored_html_tree의 __init__, parser_adapter, raw_diagnostics, receipts, rewrite_rules, serializer 및 utils의 authored_css_strip, authored_html_normalize_edits, authored_html_normalize_rules_name, authored_html_normalize_rules_title, authored_void_end_tag_normalize | HTML 정규화와 진단 묶음이다. test_authored_html_tree와 test_authored_html_raw_diagnostics가 참조한다. 보관 HTML 재생·도구 소비 확인 후 테스트 전용 이전 검토. 렌더러 삭제와 분리한다. |
| 3 | authored_vnext.generation.ai_text_zones, public_export_worker_bundle, utils.export_font_embedding_default | 각각 test_authored_vnext_ai_text_zones_focused, test_public_export_worker_bundle, test_export_font_embedding_default가 있다. 기존 계약 및 배포 번들·폰트 기본값 대조 전 보류. |
| 2 | generation_core.quality.terminal_slide_policy, authored_generation_preflight | 구 정책에서 preflight를 가져온다. terminal_policy의 이름 언급과 실제 호출을 구분한다. test_svg_page_quality와 test_authored_generation_preflight의 실패·복구 의미를 현행 정책과 비교 후 이전한다. |
| 10 | 아래 D3–D8 | 단일 파일 5개와 근거 판정 묶음 5개. 승인 전 후보 상태다. |

## 12·13 · 독립 변경 단위와 보호 조건

아래 검증은 P09가 준비하고 대상 승인 후 P08이 해당 단위에 맞춰 선택할 후속 확인이다. 이번 감사에서 실행하지 않았다. D1·D2는 정적 연결 집합 안에 있다.

| 단위 | 호출 근거 | 위험과 대체 경계 | 최소 확인 방법 |
|---|---|---|---|
| D1 | slide.py의 edit_slide_html 게이트 뒤 본문과 utils/llm_calls/edit_slide_html.py. get_edited_slide_html 외부 사용은 해당 본문뿐이다. | 서명·오류·권한은 유지한다. 원본 HTML 자동 변환 없이 편집 가능 문서는 workspace slide.edit로 처리한다. | test_chat_first_direct_write_gate에서 기존 거부와 모델·DB 부작용 없음 확인. |
| D2 | 같은 파일의 edit_slide 게이트 뒤 본문과 utils/llm_calls/edit_slide.py. get_edited_slide_content 소비도 해당 본문뿐이다. | D1과 공유 import를 먼저 제거하지 않는다. workspace_chat_operation_handler와 SVG 직접 편집 경계를 유지한다. | 같은 테스트에서 편집 거부와 읽기 경로 유지 확인. |
| D3 | utils/llm_calls/document_canvas_prompt.py의 canvas_clause는 정의 외 호출 미발견. | 외부 프롬프트 조립기 확인 후 제거. 활성 SVG 입력의 캔버스 계약 유지. | 별도 소비자와 문자열 로더 재검색 후 기존 SVG 프롬프트의 캔버스 크기 전달 확인. |
| D4 | authored_local_fit_geometry.py의 LocalFitGeometry와 presentation_local_fit_geometry는 정의 파일에만 있다. | 동적 자료형 복원 위험. 현행 슬라이드 캔버스와 실제 렌더 치수 사용. | 기존 저장 요청의 캔버스·페이지별 실측 크기 대조. |
| D5 | source_content/edit_lifecycle.py의 presentation_id_for_semantic_deck 및 mark_workbench_edit_modified_in_transaction 호출 미발견. | 소유자·편집 후 원본 상태 갱신 누락 위험. 현행 편집 트랜잭션이 같은 책임을 갖는지 먼저 확인. | 소유자 편집의 수정 표시와 타 소유자 무변경을 한 경계에서 확인. |
| D6 | presentation_export_route_inputs.py의 resolve_authored_local_fit_receipts 호출 미발견. | 구 체크포인트 참조 위험. 기존 내보내기 스냅샷의 증명 입력을 유지한다. | 과거 증명 유무별 내보내기 허용·거부 결과 대조. |
| D7 | presentation_export_release_receipt.py의 build_unified_release_receipt 호출 미발견. | 원본 판독·시각·성능·네이티브 조건 손실 위험이 높다. 현행 발행 게이트에서 같은 의무가 확인될 때만 제거. | 필수 증명을 하나씩 누락한 경우 발행이 차단되는지 대조. 동등성 미확인 시 유지. |
| D8 | authored_local_fit_evidence_status → authored_local_fit_evidence_runs → authored_local_fit_evidence_shrink_basis, authored_local_fit_identity 및 공유 authored_local_fit_evidence_types. 상위 reusable_checkpoint_receipt 외부 호출 미발견. | 구 체크포인트 재사용 판단이다. 현행 복구가 원본 보존·신원·축소 근거를 검증하는지 확인한다. 운영 중인 authored_local_fit_deadline은 제외한다. | 동일 입력만 재사용하고 다른 원본·크기·손상된 증명은 거부하는지 기존 복구 경계에서 대조. |

## 17 · 중복과 소유권 제안

| 소유 영역 | 재사용할 구현과 경계 |
|---|---|
| Identity / Workspace | 소유자와 tenant 범위, 명령 승인, lease·취소·재시도·결과 확정은 Workspace 작업 및 주체 계약에서 관리한다. Studio 티켓과 기존 generation job은 작업 ID를 통해 연결한다. |
| Template / Design Skill | svg_templates의 버전·자산·프레임과 svg_design_skill_policy의 선택·고정 책임을 분리한다. authored 스타일 카탈로그와 Studio 등록 프레임에서 같은 자료를 새로 복제하지 않는다. |
| Content / Editor | source_content의 원본·출처와 Studio source_reader, source_revisions, source_edits의 이력 책임을 구분한다. 수정은 버전과 소유자 확인 후 새 이력에 연결한다. 일반 편집은 workspace 명령을 사용한다. |
| Generation / AI Gateway | 일반 생성은 presentation_generation_pipeline, Studio 조합은 studio_v2.operation에서 입력을 해석한다. 상태·취소는 공통 작업 계약, 유료 호출은 명시적 사용자 선택과 모델 정책을 유지한다. Studio의 결정적 조합과 신규 모델 생성을 합치지 않는다. |
| SVG Engine / Quality | generation_core.drivers.svg.publish, svg_page_publication, svg_renderer를 공통 발행·측정 경계로 삼는다. 등록 프레임의 registered_export 분기와 원본 증명을 보존한다. Quality는 판정·증명을 소유하며 엔진에서 우회하지 않는다. |
| Export | Studio와 일반 문서는 workspace export 명령, svg_export_operation, 격리 변환 및 결과 아티팩트 연결을 공유한다. 변환기 재호출·별도 배포 경로를 추가하지 않는다. |

범용성 확인에는 서로 다른 원본·템플릿에서 순서와 식별자를 바꿔도 같은 승인·원본 보존·발행 경로가 적용되는 증거가 필요하다. 현재 근거는 기준 커밋의 정적 조사뿐이다. 외부 CLI 사용량, 운영 설정, DB 실자료·마이그레이션 실행, 런타임·브라우저·Office·배포 및 다른 템플릿의 결과는 확인하지 않았다.
