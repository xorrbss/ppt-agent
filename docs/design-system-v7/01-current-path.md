# 템플릿 선택에서 SVG 본문 합성까지

기준은 `f006e8d5e`의 정적 호출 경로다. 프런트 경로는 `servers/nextjs/app/(presentation-generator)/upload/components/`, 서버는 `servers/fastapi/services/` 기준이며 아래의 `T/`는 `svg_templates/`를 뜻한다.

## 현재 공통 경로

1. **등록과 선택** — `T/registration.py::publish_template`은 프레임 검토 결과를 검증하고 `select_reviewed_package`와 `select_analysis`로 검토 대상과 분석 자료를 맞춘다. 생성 시 `SvgTemplatePicker.tsx::choose/changeMode`는 카드 pin과 모드를 저장한다. `upload-page/uploadGenerationHandlers.ts::createUploadGenerationHandlers`는 여러 요청 분기에서 pin·모드·페이지별 프레임 맵을 전달한다.
2. **선택 검증** — `presentation_generation_pipeline.py::_admit_svg_template` → `T/generation.py::prepare_template_request` → `T/catalog.py::resolve_template_selection`에서 버전·모드·캔버스·호환성을 확인한다. 내장은 free-design만 가능하다. 등록형도 free-design이면 승인 디자인과 고정 프레임 합성을 건너뛴다. template-redesign은 framed 버전과 검증된 프레임 적응 자료가 필요하다.
3. **승인 디자인 고정** — `T/generation.py::bind_approved_design` → `T/extraction/admission.py::admit_design`은 버전과 원본 스냅샷을 대조하고 검토 패키지와 분석 산출물을 다시 읽어 `_project`로 브랜드·사례를 추린다. 분석 기록이 없는 구형 검토 자료에는 디자인이 없을 수 있다. 신규 승인 디자인에는 `comparison_guidance` v7을 고정한다. 재실행은 기존 버전을 따르며 승인 디자인이 없던 스냅샷에 새로 주입하지 않는다. 고정된 디자인이나 선택이 재구성 결과와 다르면 거부한다.
4. **생성 기준 저장** — `prepare_template_request`가 선택 해시를 계산하고 자료를 압축 참조한다. `svg_generation_admission.py::pin_svg_style` → `T/generation.py::apply_template_snapshot`이 선택과 출처를 복사하고 재디자인의 본문 스타일·헤더·지침 버전 등을 반영해 스냅샷 해시를 갱신한다. `T/selection_material.py::ensure_selection_material`은 참조 자료를 복원한다.

**프런트와 서버가 함께 결정하는 부분** — Picker는 재디자인 선택 시 공통 헤더를 free로 바꾸고 원본 캔버스 설정을 동기화한다(188–194, 316–328행). 서버는 헤더 모드가 누락된 경우에만 free를 채우고, 충돌하는 마스터·공통 제목 디자인을 거부하며 신규 요청에 `require_source_canvas`를 적용한다. UI 기본값과 API 검증의 책임이 다르다.

## 현재 분기와 배치 강제 범위

- **프레임은 강제** — `T/generation.py::page_frame`은 명시 맵과 공급 정책의 충돌을 거부하고 미지정 페이지는 `unmapped_frame_id`로 결정한다. `template_page_context`가 본문 영역·금지 영역·헤더 바인딩과 프레임 식별 정보를 만든다. `compose_template_page`는 `compose_frame_svg`로 결합하고 본문 구조를 대조한다. `apply_template_body_quality`는 실제 그려진 영역을 `validate_body_paint`로 검사한다.
- **일반 생성의 배치 힌트** — `generation_core/drivers/svg/author.py::attempt_author` → `generation_core/authoring/author_slide_svg.py::author_slide_svg` → `T/generation.py::template_authoring_inputs`. `T/extraction/admission.py::design_guidance`가 내용과 역할에 맞춰 사례를 고른다. 사례의 상대 좌표·위계·간격·밀도는 관찰값이다. `T/extraction/design_patterns.py::author_plan`은 내용과 시각 의도에서 패턴을 제안한다. 승인 사례의 좌표대로 본문 전체를 배치하는 검사는 없다.
- **선택적 서버 합성** — 그릴 수 있는 제안이고 원본 보존·이미지 목록·수정 요청·스킬 정책 등 제한에 걸리지 않으면 `T/extraction/composition_slot.py::prepare_component`가 영역과 데이터 대응을 검증해 부품을 준비한다. `Component.materialize`는 유효한 단일 표시자가 있을 때만 서버 도형으로 치환한다. 생략은 author_fallback, 잘못된 표시자는 오류다. `T/generation.py::validate_template_publication`은 조건에 맞는 v7 일반 생성 페이지의 마지막 유효 시도에서 expanded 또는 author_fallback을 기록한다. v7 고정만으로 실제 치환을 입증할 수 없다.
- **원본 보존 생성** — `T/source_create.py::admit_source_template_create`도 선택 검증을 거쳐 원본을 연결한다. `attempt_author`의 source_reflow 분기는 조건에 따라 `svg_source_template_layout.py::try_template_source_layout`을 먼저 시도한다. `generation_core/authoring/author_source_svg_layout.py::author_source_svg_layout`은 전체 페이지 계약, 자유 구성, 지정 레이아웃 계획을 구분한다. 지정 계획에는 `validate_template_plan`과 좌표 보정이 있다. 여기서 source_template의 layouts와 승인 사례는 서로 다른 입력이다. 일반 저작 함수에서도 원본 보존 시 부품 버전을 의미 힌트로 낮춘다.
- **합류와 별도 진입점** — `generation_core/drivers/svg/render.py::attempt_render → _attempt_render`에서 템플릿 페이지가 있으면 일반 본문은 직접, 원본 보존은 `source_content/template_composition.py::compose_source_template`을 거쳐 `compose_template_page`로 합류한다. 후자는 원본 보존 증빙도 처리한다. 기존 덱 헤더 변경은 `T/presentation_apply.py::target_snapshot/preview_pages`에서 승인 고정과 재합성을 호출한다. 별도 미리보기 `T/extraction/transfer_preview.py::preview_archive` → `transfer.py::render_transfer`의 직접 그리기는 일반 생성의 표시자 치환과 구별해야 한다.

## 제안과 제거 전 증거

| 후보 | 조치와 판단 근거 |
|---|---|
| 재사용 | 승인 자료 재검증, 선택 해시, 프레임 맵·영역 검사, 원본 증빙을 유지한다. 새 배치 방식도 동일한 입력과 검증을 거치게 한다. |
| 통합 | 요청 분기별 선택 직렬화를 한 곳에 모은다. UI와 직접 API의 모드·캔버스·헤더·맵 조합별 요청 및 거부 결과가 같아야 중복 코드를 걷어낸다. |
| 교체 | 배치를 반드시 적용해야 한다면 관찰값과 실행할 좌표 계획을 분리하고 서버가 계획과 결과를 대조하게 한다. 여러 템플릿·화면비·밀도에서 데이터, 금지 영역, 원본 증빙과 실제 치환 여부를 확인한 뒤 표시자 의존 경로의 대체 여부를 결정한다. |
| 제거 검토 | 이전 지침 버전, 원본 지정 계획, 전송 미리보기는 별도 소비자가 있다. API·CLI·편집·재시도·내보내기 호출처와 저장된 버전 분포를 확인하고 과거 덱 재생 또는 이관, 대체 경로의 렌더·내보내기 동등성을 입증하기 전에는 유지한다. |

실행 빈도, 실제 생성 품질, 저장 데이터의 버전 분포는 이번 코드 조사로 확인하지 않았다.
