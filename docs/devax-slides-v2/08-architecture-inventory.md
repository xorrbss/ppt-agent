# 08. Studio V2 아키텍처 현황과 정리 기준

기준 커밋 `37d36d5ff`에서 호출 관계와 저장 필드를 확인했다. 아래의 정리 제안은 이관 완료나 미사용 판정을 뜻하지 않는다.

경로는 `servers/nextjs/app/(presentation-generator)/`와 `servers/fastapi/` 기준이다. 백엔드 표에서 API는 `api/v1/ppt/endpoints/`, 서비스는 `services/`, V2는 `services/studio_v2/`를 가리킨다.

## 진입점과 문서 소유권

| 진입점 | 실제 책임 | 결과와 경계 |
| --- | --- | --- |
| `docs/devax-slides-v2/prototype.html` | `makeDoc`, `render`, `save`가 예제 상태와 저장 표시를 제어 | 다운로드는 현재 장의 SVG다. 서버 저장이나 PPTX 변환의 검증 근거로 쓰지 않는다. |
| `studio-v2/page.tsx`의 `SourceWorkspace` | PPTX, 선택한 장, 브랜드, 템플릿 버전, 모드와 변형을 전송 | 문서 상태를 조회하고 `ActivePage`에서 선택한 장을 읽는다. 최근 문서와 재시도는 원본 작업용이다. |
| 같은 파일의 `StudioV2`, `DataEditor` | 페이지 데이터, 후보 레이아웃, 잠금과 실행 취소를 로컬에서 관리 | 렌더 요청마다 서버에 편집 결과를 저장한다. 두 화면 모두 `useTicketExport`로 PPTX를 요청한다. |
| API `studio_v2.py` | `/api/v1/ppt/studio-v2` 요청에서 사용자와 테넌트 확인 | V2 `documents.py`의 `get_document`가 소유 범위와 연결된 프레젠테이션을 확인한다. 티켓만으로 접근을 허용하지 않는다. |

V2 `jobs.py`의 `new_document`가 프레젠테이션과 같은 ID로 문서를 만든다. `models/sql/studio_v2.py`의 `StudioDocument`는 종류, 캔버스, 설정, 상태, 사용량과 작업 참조를 보관한다. `StudioPage`의 `position`은 출력 순서, `number`는 조회할 장 번호다. 선택 범위가 비연속일 수 있어 둘을 구분한다.

- `ticket`은 문서 조회용이다. `operation_id`는 원본 합성 작업, `export_id`는 내보내기 작업을 가리킨다. 다운로드 파일은 별도의 `WorkspaceArtifact`다.
- V2 `assets.py`의 `save_source/read_source`가 원본 바이트와 참조를 관리한다. `pack_record/unpack_record`가 페이지 결과와 이미지 저장을 담당한다. 재개 시 SQL의 `plan`과 `record`, 참조된 자산을 함께 보존해야 한다.

## 원본 PPTX에서 페이지 결과까지

1. API `start_document`가 `POST /documents`를 받는다. V2 `source_preview.py`의 `submit_source`가 업로드 크기를 제한하고 `_inspect_upload`에서 패키지와 캔버스를 검사한다. `selected_numbers`가 선택 범위를 확정한다.
2. `jobs.create_source`가 원본 참조와 페이지를 저장하고 `_enqueue`로 `studio.compose`를 등록한다. 응답은 202와 조회 위치다. 서비스 `workspace_operation_catalog.py`에서 V2 `operation.py`의 `StudioCompositionHandler`로 연결된다.
3. `execute`는 `read_source`로 원본을 읽고 V2 `source_reader.py`의 `read_deck_pages`로 대상 장을 나누어 해석한다. `_fenced_document`가 작업 임대와 현재 문서의 작업 ID를 확인해 이전 실행의 쓰기를 차단한다.
4. V2 `director.py`의 `direct_pages`는 engine에서 기본 계획을 반환한다. auto에서는 원본 근거와 배치 단서를 바탕으로 모델 제안을 받아 `_apply`로 검증한다. `operation.py`가 장별 계획을 저장한다.
5. `_compose_page`에서 `source_preview._render`와 `composite.prepare_composite`를 거친다. `composition.compose`가 배치를 정하고 `composite_render.render_composition`이 SVG를 만든다. 측정과 객체 검증 결과에 따라 각 장에 결과 또는 오류를 기록한다.
6. 문서 상태는 성공 장수에 따라 ready, partial, failed로 나뉜다. UI는 `GET /documents/{ticket}`과 하위 `/pages/{number}`를 조회한다. `POST /documents/{ticket}/retry`는 `jobs.retry_document`에서 종료 상태를 확인하고 완료한 장을 유지한 채 나머지를 재등록한다.

## 템플릿과 생성 경계

| 책임 | 현재 구현 | 이관 시 유지할 조건 |
| --- | --- | --- |
| 등록과 버전 승인 | API `svg_templates.py`의 `/svg-templates/v1`과 서비스 `svg_templates/registration.py`의 `register_template`, `publish_template`이 등록과 발행을 담당한다. `catalog.list_templates`가 목록을 제공한다. | 등록부를 공유한다. 사용자 범위, 승인 버전과 기존 선택을 보존한다. |
| V2 원본 테마 | UI가 보낸 `template_pin`을 `TemplatePin`으로 검사한다. V2 `source_theme.registered_theme`에서 `catalog.admitted_template_version`, `storage.load_material`을 거쳐 `component_style`을 읽는다. | `project_theme`가 색상, 제목 크기, 표 스타일 등을 추출해 설정에 저장한다. 이 경로만으로 기존 프레임 재현을 보장할 수 없다. |
| 기존 SVG 생성 | API `presentation_crud.create_presentation`의 원본 템플릿 분기는 `svg_templates/source_create.admit_source_template_create`로 연결된다. 기존 SVG 드라이버 `generation_core/drivers/svg/render.py`의 `attempt_render` 내부의 `_attempt_render`는 스냅샷에 따라 `svg_templates/generation.compose_template_page`를 호출한다. | 프레임, 본문 영역과 원본 보존 증빙을 요구하는 문서는 기존 경로를 유지한다. 동일 버전의 재실행과 출력 검증을 지원할 때 통합한다. |

## 편집과 네이티브 객체

- 편집기 `POST /render`는 API `render_studio`에서 V2 `preview.preview`로 들어간다. engine은 `design.render_page`로 배치한다. hybrid와 creative는 `author.author_pages`에서 각각 배치 선택과 SVG 생성을 담당한다. 원본 문서의 `studio.compose`와 별개다.
- `previous_ticket`과 페이지 ID로 `jobs.editor_artwork`가 기존 Creative 그림을 찾는다. 잠금 상태와 기존 그림을 보존하고 `jobs.save_editor`가 새 문서와 티켓을 만든다. 이전 티켓을 덮어쓰는 수정으로 해석하면 안 된다.
- 기존 편집은 서비스 `workspace_svg_direct_edit.execute_svg_direct_edit`가 `slide.edit`의 기준 리비전을 확인하고 후보 변경을 검증한 뒤 새 리비전을 발행한다. 티켓 기반 편집과 연결하려면 페이지 식별자, 기준 리비전, 잠금과 되돌리기 의미를 먼저 대응시킨다.
- 원본 경로에서 `source_reader._table`은 셀과 행·열 크기를 읽는다. `_chart`는 단일 플롯과 단일 계열을 요구한다. `composite_objects.paint_table/paint_ring`이 그리며 링 차트는 도넛 유형을 검사한다. 임의의 다중 계열 차트 지원으로 확대 해석하지 않는다.
- `composite_render.py`가 네이티브 선언을 추출하고 다시 연결한다. `composite.prepare_composite`의 `page_native_objects`와 `publication.measured_content`의 `svgReceipt` 검사가 기대 개수, 승인 개수와 누락 여부를 대조한다. 편집기의 `design._trend/_table`로 그린 도형은 별도 증빙 없이 네이티브 객체로 세지 않는다.

## PPTX와 PDF 발행

1. API `export_studio`는 `POST /export`에서 ready 문서를 잠가 조회한다. 최초 요청의 `_admit`은 V2 `publication.publish_for_export`로 저장된 장을 순서대로 읽고 SVG와 측정 결과를 확인해 `SlideModel`에 반영한 뒤 `export.pptx` 명령을 등록한다.
2. 같은 티켓의 후속 요청은 저장된 `export_id`를 조회한다. 진행 중에는 202를 반환한다. 완료 후 작업, 소유자, 프레젠테이션과 종류가 일치하는 산출물을 `download_workspace_export_artifact`로 전달한다. 합성 재시도와 내보내기 상태 조회를 구분한다.
3. 기존 `presentation/components/PresentationHeader.tsx`는 `export.pptx`와 `export.pdf`를 선택한다. Studio의 위 API는 PPTX만 요청한다. 공통 서비스 `workspace_quality_export_operation_handlers.WorkspaceExportOperationHandler`가 SVG 문서를 `svg_export_operation.execute_svg_workspace_export`로 전달한다.
4. `render_and_export_svgs`가 묶음을 준비하고 `workers/public_svg_export_worker.execute_svg_export`가 형식별 변환을 맡는다. PPTX는 `public_svg_pptx_convert.convert_pptx`에서 서비스 `generation_core/drivers/svg/export_scene.prepare_svg_pptx_inputs`를 사용한다. PDF는 `public_svg_pdf_export.export_svg_pdf`에서 Chromium 인쇄와 페이지 병합을 수행한다.

## 정리 우선순위

| 판단 | 대상과 근거 | 선행 조건 |
| --- | --- | --- |
| 유지 | 기존 등록부, 원본 자산 검증, 공통 작업·다운로드 계층은 V2도 호출한다. | 버전, 권한, 작업과 산출물의 연결을 보존한다. |
| 통합 | V2 테마와 기존 프레임 선택의 공통 입력은 승인된 버전이다. PDF도 공통 변환기가 있다. | 테마와 프레임 적용 범위를 명시한다. PDF 추가 시 형식별 작업 참조와 다운로드 검사를 분리한다. |
| 격리 | 데모, 기존 리비전 편집, V2 티켓 편집은 저장과 복구 단위가 다르다. | 기존 문서 재개와 명시적 변환 절차가 확보될 때까지 경계를 유지한다. |
| 삭제 후보 | API `/render/source`는 `start_document`를 감싸 대기한다. 현재 Studio 화면은 `/documents`를 쓴다. V2 `composite.export_composite`는 변환기를 직접 호출하며 위 티켓 발행 경로와 다르다. | 외부 호출자, 도구, 테스트와 기존 응답 의존성을 확인하고 대체 경로의 결과가 동등할 때만 제거한다. 공용 `prepare_composite`는 유지한다. |

정적 조사 범위는 위 진입점과 직접 연결된 구현이다. 실제 모델 실행, 저장 복구, 브라우저와 Office 출력 품질은 별도 확인 대상이다.
