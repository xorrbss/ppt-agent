# Governing / summary header 후속 계약 초안 — 2026-12-02

상태: Astra 설계 검토를 바탕으로 한 후속 구현 제안이며, 이번 등록 차단 조사에서 승인·구현된 schema 변경이 아니다. 기존 title을 governing으로 대체하지 않는다. role/UI/backend/generation 일부만 먼저 연결하지 않는다.

## 현재 확인된 공급 경로의 한계

`models/presentation_outline_model.py`의 `SlideOutlineModel`에는 content, title, title_source_digest, common_header, chapter, page_role가 있으나 governing 값은 없다. `utils/svg_template_outline.py`는 제목과 본문 섹션 사이의 key-message 문장을 prose 규칙으로 요구할 수 있지만, 그것이 별도 검증된 header binding 값과 출처를 제공하는 계약은 아니다. 첫 본문 문장이나 title/common_header 값을 임의로 재사용하면 안 된다.

## 최소 end-to-end 계약

1. 현재 승인된 outline의 명확한 dedicated key-message 블록에서만 선택적 governing 값을 얻는다. 또는 이후 구조화된 모델 출력에 별도 값과 evidence reference를 요구한다. 정확한 파싱 기준·길이 제한·모호성 처리·출처 검증을 먼저 정의한다. 값이 없거나 모호하면 unavailable 상태로 유지한다.
2. 값과 함께 page identity, 현재 page content digest, source span 또는 quote digest, binding revision을 보관한다. 증거는 생성 대상 페이지의 승인된 입력을 가리켜야 하며 참조 template 본문이나 MD의 문장을 공급원으로 삼지 않는다. title의 기존 provenance를 governing의 provenance로 가장하지 않는다.
3. `template_page_context`를 만들기 전에 값과 증거를 고정한다. durable checkpoint, retry, canonical validation 및 repair는 같은 고정값을 재생하고, content digest가 달라지면 재검증 없이 진행하지 않는다. repair가 요약을 다시 만들어 검증 대상과 표시값을 갈라놓지 않게 한다.
4. `models/svg_template_frame.py`의 HeaderField key, dynamic_key, `HEADER_TEXT_KEYS`, `OPTIONAL_HEADER_KEYS`에 하나의 명시적 governing 역할을 일관되게 확장한다. 이름과 wire revision은 별도 결정한다. `header_fields.py`와 `generation.py`는 고정된 공급값만 binding한다. title, source template text, 공통 고정 문구 fallback은 두지 않는다.
5. `frame_composition.py`와 `frame_header_typography.py`의 기존 native text, fit, hide, paragraph/run typography 경로를 재사용한다. 누락 시 hide 정책을 명확히 하고, dynamic 문구를 raster로 고정하지 않는다. 명시적으로 유지하기로 한 고정 브랜드 텍스트와 dynamic governing은 다른 계약이다.
6. UI에 같은 역할을 노출하고 새 값의 의미와 누락 상태를 사용자가 판단할 수 있게 한다. 검토된 shape/key만 연결하며 휴리스틱 title 추정을 governing 승인으로 취급하지 않는다.

## 대상 파일과 통합 경계

Backend 후보:

- `servers/fastapi/models/presentation_outline_model.py`: governing 값·출처 모델 및 저장 호환성.
- `servers/fastapi/utils/svg_template_outline.py`: dedicated key-message 공급/검증. 기존 prose 요구만으로 성공 처리하지 않는다.
- `servers/fastapi/models/svg_template_frame.py`: 일관된 role·dynamic-key·optional-key 계약.
- `servers/fastapi/services/svg_templates/header_fields.py`: 검증된 값 binding, 누락 정책.
- `servers/fastapi/services/svg_templates/generation.py`: page context 고정, publication 재검증 및 호출 인자 전달.
- `servers/fastapi/services/generation_core/authoring/author_slide_svg.py`: page context 생성 소비 지점. 새 값이 durable/retry 경로 전체로 전달되는지는 구현 전 직접 연결 코드로 추가 확정해야 한다.
- `servers/fastapi/services/svg_templates/frame_composition.py`, `frame_header_typography.py`: 기존 typography 경로 재사용 여부 확인. 필요 없는 렌더러 변경은 하지 않는다.

Frontend 후보(편집 전 코디네이터에게 전달한 파일):

- `servers/nextjs/app/(presentation-generator)/services/api/svg-templates.ts`: HeaderField key wire union.
- `servers/nextjs/app/(presentation-generator)/upload/components/SvgTemplateHeaderField.tsx`: semantic-role selector 및 missing 정책.
- `servers/nextjs/app/(presentation-generator)/upload/components/SvgTemplateReview.tsx`: 검토 mapping 직렬화와 candidate 표시.

기존 실패 shape가 emit되지 않아 selector에 나타나지 않는 문제는 기존 역할의 검토 접근성 문제다. 그것을 governing 역할 구현이나 semantic 자동 승인과 결합하지 않는다.

## 최소 검증 계획

구현 시 해당 계층의 가장 좁은 기존 검증을 선택한다. 전체 suite/build/lint/E2E를 자동 실행하지 않는다.

- `test_svg_template_outline_sections.py`: 명확한 공급, 모호성·누락, content/source digest 결합.
- `test_svg_template_header_slots.py`: 역할 format 검증, 명시적 binding, missing/hide, 참조 원문 미복제, 다문단 typography.
- 기존 page-context 관련 좁은 사례: checkpoint/retry/repair 재생값 일치와 digest mismatch 차단. 정확한 테스트 위치는 구현 경로가 확정된 후 정한다.
- UI는 기존 selector 소비 계약에 맞는 가장 좁은 검증을 선택한다. native PPTX나 실제 화면 수락은 별도 통합 증거이며 단위검증으로 대체하지 않는다.

이 명세는 기능 공급부터 최종 표시까지 완료 조건을 분리하지 않기 위한 초안이다. 현재 구현에는 governing 역할이나 자동 요약 공급이 추가되지 않았다.
