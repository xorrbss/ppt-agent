# SVG 템플릿 추출 계약 및 참조 조사 — 2026-12-02

## 범위와 결과

기준 커밋은 `a2b44ade05dda766782926e5230d7c53709422a3`이다. 등록 경로가 사용하는 기존 SVG 프레임 추출에서 페이지별 본문 영역과 검토 역할을 반영하도록 수정했다. 서버 등록, DB 변경, 공유 서버 재시작, 게시 또는 배포는 수행하지 않았다.

- `frame.py`: 본문 프레임은 정확한 slide part의 body region을 전달한다. 명시적으로 검토된 비본문 role만 표본에서 제외한다. 첫 페이지라는 이유로 붙는 자동 cover role은 기존 layout fallback을 유지한다.
- `body_composition.py`, `component_style.py`: 선택적 페이지별 영역과 고정 shape ID 제외 목록을 받는다. 미표현 페이지에는 기존 layout fallback을 적용한다. 혼합 그룹은 leaf 단위로 걸러 본문 형제 요소를 보존한다.
- 고정 요소의 일반 참조는 정확한 source part를 확인하고, raster 참조는 `raster_preservation.shape_refs`를 사용한다. 잘린 raster `source_shape_id`를 다시 해석하지 않는다.

## 저장 및 소비 계약

추가 package/schema 필드는 없다. 기존 `component_style`, `body_composition`, `assets`, `font_manifest`, 프레임의 `body_region`, `header_field`, `shared_body_frame_id`를 유지한다. `storage.py`는 이미 완전한 package를 저장하며 codec은 font 참조만 압축하므로 persistence 변경이 필요하지 않았다.

기존 소비 함수 `composition_rules`, `page_exemplars`, `page_style_exemplars`, `component_style_rules`를 그대로 재사용한다. 본문 원문을 새로 저장하지 않으며, source body geometry를 필수 생성 레이아웃으로 만들지 않는다. 고정 헤더 역할 및 렌더링 계약을 변경하지 않았다.

## 참조 조사

로컬 참조는 `C:/Users/ibiz/Downloads/AX_SNET_134p_compatible.pptx`와 동반 `SNET_Proposal_Design.md`이다. 이 이름을 production 분기나 추출 조건으로 사용하지 않았다.

MD는 8,391,297 bytes이며, 약 34 KB의 fenced JSON과 대부분을 차지하는 base64 bundle로 구성된다. JSON의 provenance hash는 PPTX와 일치했다. 구조 조사에서 17 typography role, 5 component style, 20 palette entry, 6 chrome mode가 확인됐다. 원문 본문과 명령·스크립트는 실행하거나 생성 지시로 채택하지 않았다. 조사 도중 bundle은 메모리에서 크기와 digest만 확인했으며 파일을 추출하지 않았다.

PPTX는 134 slides, 4 layouts, 1 master, 2 themes이다. 스타일 추출 요약은 동반 `svg-template-extraction-reference-20261202.json`에 기록했다. 기본 대표 프레임 4개를 추출했고, component style 표본은 132 pages, composition grammar 표본은 118 pages이다. 5단계 type ladder, 11 component variant, 1 table style, 10 exemplar가 기존 typed model로 생성됐다. 이 JSON에는 본문 문장이나 mandatory source geometry가 없다.

## 검증과 한계

실행한 좁은 검증은 기존 `tests/unit/test_svg_template_body_composition.py` 모듈 하나다. 첫 실행은 22 passed / 1 failed였으며, 위치 기반 자동 cover 판정을 제외 권한으로 삼은 호환성 문제를 확인했다. 명시적 review role에만 제외를 적용하도록 코드 수정 후 같은 모듈을 재실행해 **23 passed in 6.80s**를 확인했다. 테스트 파일은 수정하지 않았다. 같은 layout의 서로 다른 명시적 review region 사례 자체를 직접 다루는 신규 테스트는 추가하지 않았다.

Sol 구현과 Astra 읽기 전용 계약 검토를 거쳤다. 실제 참조에 대해 최종 코드로 오프라인 추출했지만 결과는 `review-required`이며 publish 가능성을 입증하지 않는다. source-render/classification review, unsupported paint/color transform/rich text, forbidden full-slide raster 및 fixed-furniture-missing 이슈가 남았다. 전체 세부 코드별 수는 동반 JSON에 있다. 화면 비교·PPTX 출력·생성 품질 승인은 이 작업의 증거가 아니다.

## 통합 후속 작업

코디네이터가 이 커밋을 통합한 뒤 기존 등록 작업으로 새 package를 생성해야 추출 변경이 반영된다. 기존 저장 package는 자동으로 변경하지 않는다. 신규 등록의 frame review와 generation 소비 연결, 전체 산출물 검증은 별도 통합 작업이다.

범용 MD importer는 추가하지 않았다. 후속 구현 시 JSON fence의 bytes/depth/count 한도, source digest 결합, 기존 타입에 맞는 appearance allowlist를 사용해야 한다. prose/rules, bundled scripts, base64 archive, source body, source mode geometry를 생성 권한으로 채택하지 않는 방향이다. 현재 source-specific schema 이름을 hardcode한 parser는 없다.

MD의 governing role에 대응하는 동적 header key는 현재 계약에 없다. 기존 fixed 역할로 명시적으로 검토된 공통 문구는 보존할 수 있지만, 페이지별 governing text를 title로 치환하거나 새 역할로 암묵 도입하지 않았다. 재사용 자산과 폰트는 기존 package 추출 경로를 유지했으며 bundled assets import는 이번 범위에서 제외했다.
