# V7 내보내기 계약 설계

기준은 `f006e8d5e`이다. V7은 `services/svg_templates/extraction/design_patterns.py`의 `INTEGRATED_REVISION`에 해당한다. 아래 경로는 별도 표기가 없으면 `servers/fastapi/` 기준이다. 현행 동작은 코드에서 확인한 범위이며, 제안은 아직 구현하거나 실행 검증하지 않았다.

## 1. 결정

한 번 확정한 SVG로 화면과 PDF의 배치를 결정한다. PPTX는 같은 SVG에서 **원본 데이터와 대응이 입증된 그룹만** 편집 가능한 표·차트로 치환한다. 추가로 보존할 정보는 그 그룹의 소유 범위, 원본과의 대응, 편집 필수 여부다. V7 도형을 다시 그리는 렌더러나 완성된 그림에서 숫자를 추측하는 추출기를 두지 않는다.

## 2. 현행 전달 경로

| 단계 | 확인한 동작과 근거 |
|---|---|
| 구성 | `services/svg_templates/generation.py`의 `template_authoring_inputs`가 `composition_slot.py`의 `prepare_component`와 `Component.brief`를 사용한다. `services/svg_templates/extraction/composition.py`의 `draw_component`가 그린 후보에서 필드 대응, 표의 셀 슬롯 집합, 글꼴과 표시 문자열을 검사한다. |
| 삽입 | `composition_slot.py`의 `_project`는 후보 레이어의 모든 요소에서 `id`와 `data-*`를 제거한다. 반환된 Component에는 마커, 영역, 레이어, 패턴, 필드명, 캔버스가 남는다. `Component.materialize`는 루트 직속의 지정된 빈 그룹에 내용을 넣는다. 마커가 없으면 False를 반환하고 잘못된 마커는 거부한다. |
| 선언 | `services/generation_core/authoring/author_slide_svg.py`의 `author_slide_svg`는 삽입 결과를 `expanded` 또는 `author_fallback`으로 기록한 뒤 `native_declarations.py`의 `extract_native_declarations`를 호출한다. 이 함수는 `data-native-table`, `data-native-chart` 속성을 찾는다. 후보가 그린 표나 차트도 위 삽입 과정만으로는 해당 선언을 제공하지 않는다. |
| 게시 | `native_declarations.py`의 `bind_native_declarations`, `bound_declarations`가 선언과 SVG 다이제스트를 연결·대조한다. `native_publish.py`의 `page_native_objects`, `_entry`가 그룹, 도형, 데이터, 위치를 검사한다. `publish.py`의 `svg_slide_content`는 채택된 객체를 슬라이드의 `nativeObjects`에, 요약을 `svgReceipt.nativeObjects`에 구분해 저장한다. 원본 보존 요약이 제공되면 원본 객체 경로를 우선하고 요구된 원본 차트를 별도 대조한다. |
| 화면 | `servers/nextjs/app/(presentation-generator)/presentation/components/SlideContent.tsx`의 `SlideContent`는 `SvgEditorHost`에 `slide.svg_content`를 전달한다. 화면에서 표가 보이는 사실만으로 게시된 객체 수는 알 수 없다. |
| 번들 | `services/svg_export_operation.py`의 `execute_svg_workspace_export`, `_native_object_entries`, `_export_source_digest`가 PPTX에 한해 페이지 순서대로 `export_native_wire.py`의 `bundle_entry`를 사용하고, 전달할 항목이 있으면 입력 다이제스트에 포함한다. `services/svg_export_bundle.py`의 `build_svg_export_bundle`이 이를 싣는다. `workers/public_svg_export_worker.py`의 `_native_objects`가 `parse_bundle_native_objects`를 통해 페이지 수와 형식을 검증한다. |
| PPTX | `workers/public_svg_export_worker.py`의 `execute_svg_export`는 번들 `SVG_EXPORT_SCHEMA_V4`에서 `workers/public_svg_whole_page_convert.py`의 `convert_whole_page_pptx`로 분기한다. 그 외 PPTX 경로의 `workers/public_svg_pptx_convert.py` 내 `convert_pptx`가 `export_scene.py`의 `prepare_svg_pptx_inputs`를 거친다. V7 구성 버전과 번들 버전은 별개다. |
| PDF | 워커는 PDF에 네이티브 객체 번들이 들어오면 거부한다. `workers/public_svg_pdf_export.py`의 `export_svg_pdf`는 `_slide_wrappers`로 페이지를 준비하고 `merge_single_page_pdfs`와 `pdf_structural_readback`을 사용한다. 고정 글리프 미리보기에는 원본 SVG와 글꼴 근거가 필요하다. |

파일명만 쓴 SVG 드라이버 파일의 위치는 `services/generation_core/drivers/svg/`이다. `composition_slot.py`는 `services/svg_templates/extraction/`에 있다.

## 3. 최소 변경안

### 그리는 시점에 대응을 보존한다

1. `prepare_component` 안에서 `_project` 전에 후보의 필드 대응, 셀 위치, 파생값 구분, 원본 데이터 참조를 복사한다. 원본 문서의 페이지·객체·셀 ID를 우선한다. 생성 입력에 ID가 없으면 고정된 입력 다이제스트와 구조상 경로로 구분한다. 입력에 없는 원본 ID를 만들어 원본 보존으로 표시하지 않는다. 같은 문구나 같은 수치가 반복돼도 위치별로 구별한다.
2. 표 또는 차트가 실제로 소유하는 자식만 별도 SVG 그룹으로 묶고, 최종 페이지 안에서 고유한 ID를 부여한다. 구성 마커는 배치용으로 유지한다. 제목·해설·출처·다른 장식이 마커 안에 함께 들어갈 수 있어 마커 전체를 치환하면 안 된다. 그리기 순서, 변환, 상속 스타일을 보존할 수 없는 경우 치환을 거절한다.
3. `Component.materialize`가 성공한 경우에만 서버가 검증한 그룹에 선언을 일시적으로 연결한다. `_project`의 속성 제거는 유지한다. 기존 `extract_native_declarations`와 게시 검사를 재사용하며 이미 그려진 차트를 다시 그리도록 요청하지 않는다. 마커가 빠진 경우 준비한 대응은 폐기하고 실제 작성된 SVG만 검사한다. 편집이 필수인 객체 목록은 후보 생성 이전의 입력에서 정해 두어 마커 누락으로 의무가 사라지지 않게 한다.
4. 원본 보존 경로가 같은 객체를 소유하면 그 경로를 우선한다. 원본 ID·영역·값이 충돌하거나 두 그룹이 같은 도형을 소유하면 중단한다. 별도 원본 경로에서 V7 객체를 수용할 수 있는지 입증되지 않으면 필수 객체를 일반 변환 경로로 우회시키지 않는다.

### 데이터와 형상

`services/generation_core/native_objects/model.py`의 `NativeObject.build`, `NativeObjects.from_wire`가 검증하는 `native-objects/v1`을 그대로 사용한다. 객체에는 그룹 ID, 종류, 영역, 데이터와 허용된 차트 외관 정보만 보낸다. 원본 대응과 필수 여부는 버전이 있는 별도 게시 증빙으로 보존하고, 내보내기 입력 식별과 결과 검사에 결합한다. 엄격한 기존 객체나 워커 번들에 미등록 키를 넣지 않는다.

| 항목 | 보존 및 거절 기준 |
|---|---|
| 표 | `services/generation_core/native_objects/payload.py`의 `parse_table_payload`에 맞춰 머리글을 포함한 직사각형 rows, headerRows, mergedCells, 열 너비와 행 높이, 셀 서식을 전달한다. 원본 셀 ID와 행·열, 병합 주인 셀, 빈칸, 개행, 표시 문자열을 대조한다. 숫자 원값·단위·표시 형식은 원본 대응에도 보존한다. PPTX 표의 편집 가능한 셀 텍스트와 계산 가능한 차트 수치는 별도로 판정한다. |
| 차트 | 같은 파일의 `parse_chart_payload`, `_series`에 맞춰 원본 범주 순서와 계열별 이름·수치 배열을 유지한다. 포인트마다 원본 참조, 단위, 배율, 부호, 표시 정밀도를 대조한다. 표시용 반올림·비율은 원값과 분리한다. 누락값을 0으로 채우거나 표시 문자열에서 역산하지 않는다. 지원되지 않는 축·도형·차트 유형은 사유를 남긴다. |
| 글꼴 | 최종 SVG의 실제 글꼴 패밀리·굵기·크기·줄바꿈과 글꼴 매니페스트 식별자를 고정한다. `convert_pptx`의 `project_office_svg_text`와 `embed_trusted_fonts` 적용 여부, PDF의 글꼴 포함 여부를 각각 기록한다. 필수 글꼴 대체, 글리프 누락, 편집 대상 텍스트의 윤곽선 변환은 해당 검사를 실패시킨다. |
| 형상 | `NativeAnchor.within`에 맞춰 페이지 좌표의 x, y, width, height를 사용한다. 캔버스 픽셀과 물리 크기에서 변환 비율을 한 번 정하고 셀 경계·축·레이블·선·채움·클리핑을 대조한다. 변환이나 겹침을 입증할 수 없으면 외접 사각형만으로 승인하지 않는다. |

## 4. 네이티브 0개를 해석하는 순서

아래는 일반 `convert_pptx` 경로에서 **코드로 확인한 분기**다. `SvgPptxInputs.receipt`의 native는 표·차트 제안 중 채택된 수다. 편집 가능한 일반 도형, 텍스트, 고정 문구의 수를 나타내지 않는다.

| 관측 지점 | 0이 될 수 있는 조건 | 구별할 증거 |
|---|---|---|
| 구성·선언 | V7 레이어 속성 제거 후 다른 선언도 없으면 `extract_native_declarations`는 None을 반환한다. | 구성 결과와 선언 유무를 함께 본다. `expanded`는 삽입 성공만 뜻한다. |
| 게시 | 선언 기록이 없으면 요약 자체가 없을 수 있다. SVG 다이제스트 불일치 또는 전 객체의 그룹·형상 검증 탈락이면 accepted가 0이 될 수 있다. | `page_native_objects`의 declared, accepted, dropped와 원본 보존 경로 선택 여부를 대조한다. |
| 번들 | 모든 페이지가 None이면 `_native_object_entries`가 필드를 생략하고 워커는 None으로 읽는다. 일반 손상 객체는 `bundle_entry`에서 invalid로 표시될 수 있다. | 필드 부재와 invalid를 구분한다. 페이지 수 불일치, 잘못된 전송 형식, 필수 원본 차트와 대체 목록의 충돌은 오류다. |
| 장면 준비 | `export_scene.py`의 `_page_entries`는 invalid나 그리기 대체 대상 차트를, `_annotate`는 그룹 누락·영역 초과·변환기 거절 등을 사유와 함께 처리한다. 전부 탈락하면 offered가 양수여도 native는 0이다. | offered = native + fellBack 및 reasons를 확인한다. `services/source_content/raster_redesign_pptx.py`의 `is_redesign_svg`가 참이면 `redesign_native_objects`가 표를 추가할 수 있어 번들 부재만으로 최종 0을 단정할 수 없다. |
| 변환 재시도 | 네이티브 요청 중 변환 실패 반환 또는 RuntimeError 발생 시 허용된 경우 `SvgPptxInputs.fall_back_all`이 원래 입력을 복원하고 `convert_pptx`가 네이티브 객체 없이 재시도한다. | 고정 텍스트 경로는 이 재시도를 금지한다. 필수 원본 차트가 있어도 전체 대체는 금지된다. 최종 실패나 `verify_readback`의 페이지별 표·차트 수 불일치는 오류다. |

**미확인 가설** — 특정 V7 결과의 0개가 선언 부재 때문일 수 있다. 동일 작업의 구성 결과, 확정 SVG 다이제스트, 게시 요약, 번들 버전과 페이지별 항목, 변환 사유, 실제 산출물이 없어 원인을 확정할 수 없다. 기록 부재는 미확인으로 둔다. 먼저 번들 경로를 확인하고 페이지·객체 ID별로 최초 불일치를 찾는다. 전체 페이지 전용 변환에는 일반 경로의 재시도 설명을 적용하지 않는다.

## 5. 재생과 실패 처리 제안

- 페이지 ID·순서, 확정 SVG, 원본 대응, 편집 필수 목록, 자산·글꼴·캔버스, 객체와 변환기 버전·다이제스트를 같은 스냅샷에 고정한다. 재생 시 생성 모델이나 구성 선택을 다시 호출하지 않는다. 이전 버전은 당시 계약으로 재생하고, 없는 대응을 새로 추정해 편집 검증을 승계하지 않는다.
- `prepare_svg_pptx_inputs`처럼 원본 SVG로 정책과 식별자를 검증하고 자산이 적용된 복사본에서 도형과 스타일을 읽는다. Office용 표식과 글꼴 투영은 작업용 복사본에만 적용한다. 편집으로 원본이 바뀌면 영향받은 대응과 검사 결과를 무효화하고 새 버전에 다시 결합한다.
- 필수 객체는 입력부터 산출물까지 정확히 한 번 존재해야 한다. 필수 누락·중복·값 불일치·증빙 손상은 성공 게시를 중단한다. 선택 객체만 명시된 정책에 따라 SVG 모양을 유지하고 편집 불가로 기록한다. 전체 대체는 모든 대상이 선택이고 기존 경로도 허용할 때만 가능하다.
- 실패에는 작업·페이지·객체 ID, 입력 다이제스트, 단계, 사유 코드, 필수 여부, 대체 결과를 기록한다. 데이터 오류는 같은 입력으로 반복하지 않는다. 일시적 실행 실패는 동일 스냅샷으로 제한 재시도하고 이전 성공본을 유지한다. PDF 성공으로 PPTX 실패를 덮지 않는다.

## 6. 검증 계획과 통과 조건

같은 작업과 산출물 SHA-256에 아래 결과를 각각 결합한다. 서로 다른 파일의 결과를 합산하지 않는다.

| 검사 | 통과 근거 |
|---|---|
| 원본 보존 | 모든 페이지의 수·순서·ID, 필드와 셀별 원문, 이미지 참조, 범주·계열·수치와 단위, 파생값의 근거를 고정 입력과 대조한다. 같은 값의 중복과 빈 셀도 위치별로 확인한다. |
| 시각 일치 | 동일한 캔버스와 글꼴 조건에서 확정 SVG의 화면 표시를 기준으로 PDF와 PowerPoint의 전 페이지 렌더링을 각각 비교한다. 미리 정한 허용 오차와 영역별 차이를 기록하고 잘림·중첩·글꼴 대체·축과 셀 이동을 검토한다. PDF의 페이지 수·텍스트 객체·글꼴 포함 검사는 별도 구조 증거다. |
| PPTX 네이티브 편집 | `SvgPptxInputs.verify_readback`의 개수 검사에 더해 그룹 ID와 실제 OOXML 객체를 대응시킨다. 표의 셀·병합과 차트의 범주·계열·캐시·연결된 내장 통합문서 값을 비교한다. PowerPoint에서 원본을 읽기 전용으로 열어 복구 경고와 페이지 수를 확인한다. 별도 사본에서 표 셀과 차트 데이터를 수정하고 저장·재열기 후 대상 값과 표시 변화, 비대상 값 보존을 확인한다. |

필수 대상이 없는 페이지는 편집 검사 비대상으로 표시한다. 실제 Office 편집이나 시각 비교를 수행하지 못한 항목은 미검증으로 남긴다.

