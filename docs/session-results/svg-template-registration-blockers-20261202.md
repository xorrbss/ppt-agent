# SVG 참조 등록 차단 분류 — 2026-12-02 후속 조사

## 적용 범위

이 문서는 `f59cffa42a7b00e5cbd9df176c985ca02111ac16` 위에서 수행한 별도 후속 조사다. backend 추출·paint·header 계약은 바꾸지 않았으며, 아래의 기존 검토 UI 복구 경로만 별도로 보완했다. 앞선 추출 요약은 raster renderer 없는 기본 호출이었으므로, 그 blocked count를 실제 등록 경로의 실패 수로 해석하면 안 된다.

참조는 로컬 `AX_SNET_134p_compatible.pptx`이며, source digest는 동반 JSON에 기록했다. 기존 registration worker가 호출하는 `libreoffice_raster_renderer()`가 이 환경에서 사용 가능함을 확인하고, 같은 factory로 오프라인 추출을 수행했다. 기본 대표 페이지 선택 및 `native_fixed_text_layout=False`를 사용했으며 frame review, font substitution, source capture receipt를 추가하지 않았다. 실제 등록 operation, DB, 생성, 공유 서버 재시작은 없었다.

## 결과 비교

| 사유 | renderer 없는 추출 | 기존 renderer 적용 | 해석 |
| --- | ---: | ---: | --- |
| `svg_template_fullslide_raster_forbidden` | 2 blocked | 0 | 기존 background/raster 경로로 처리됨 |
| `svg_template_color_transform_unsupported` | 2 blocked | 0 | alpha 42%의 고정 장식이 기존 raster 보존 경로로 처리됨 |
| `svg_template_paint_unsupported` | 3 blocked | 0 | gradient 장식이 기존 raster 보존 경로로 처리됨 |
| `svg_template_dynamic_rich_text_unsupported` | 1 blocked | 1 blocked | `frame-9`, `ppt/slides/slide9.xml#355`에 남음 |
| `svg_template_fixed_furniture_missing` | 1 blocked | 0 | 같은 프레임의 배경·장식 보존 후 없어지는 파생 실패 |
| `svg_template_raster_preservation_review_required` | 0 | 4 review-required | raster의 정확성과 적합성 검토 필요 |
| `source_render_review_required` | 4 review-required | 4 review-required | 필수 source render 검토 유지 |
| `classification_review_required` | 4 review-required | 4 review-required | 필수 fixed/body 분류 검토 유지 |

renderer 적용 후 `frame-1`, `frame-2`, `frame-10`의 blocked 항목은 0개이고 `frame-9`에는 위 rich-text 1개가 남았다. raster 보존 element 수는 각각 1, 2, 1, 2개다. 이는 native paint 지원 추가나 등록·게시 성공을 뜻하지 않는다. 전체 slide image가 본문 원문을 포함하지 않는지 시각적·내용 검토한 증거도 없으므로, body-free background로 승인한 결과가 아니다.

## 실제 사유와 기존 코드 계약

- alpha 사유는 `slideLayout11.xml#88`, `slideLayout4.xml#32`의 42% 투명도다. `frame_ooxml.py`의 hex color 변환은 이를 직접 표현하지 못하지만, `frame.py`의 `RASTERIZABLE` 및 `_RasterRuns`가 고정 장식의 raster 보존을 이미 지원한다.
- gradient 사유는 `slideLayout11.xml#91`, `slideLayout16.xml#130`, `slideLayout4.xml#35`다. 같은 기존 fallback으로 처리됐다. 색을 불투명 solid로 치환하거나 gradient를 삭제하지 않았다.
- fullslide picture 사유는 `slide1.xml#156`, `slideLayout16.xml#129`다. renderer 활성화 시 기존 배경 처리 경로가 적용됐다. 새 예외나 bypass를 추가하지 않았다.
- rich-text 사유의 shape 355는 placeholder가 없는 일반 텍스트 도형이다. 비어 있지 않은 문단 2개와 run 6개가 있다. 자동 header heuristic이 title을 추정했지만, 이것은 semantic role 승인이나 governing 판정이 아니다.
- 자동 dynamic 경로는 legacy 단일 문단·단일 run 제약을 적용한다. 기존의 명시적으로 검토된 `HeaderField`는 `header_text=True`로 typography 보존 경로에 들어가며, 필요한 경우 `run_templates` 검증을 사용한다. 자동 추정을 명시적 검토와 동등하게 취급하거나 문단을 삭제하는 수정은 하지 않았다.

현재 증거에서는 paint/rich-text codec의 범용 결함이 입증되지 않았다. 다만 검토 UI가 emit된 요소와 body evidence만 후보로 삼기 때문에, emit에 실패한 고정 rich-text 도형에는 기존 HeaderField selector로 접근할 수 없는 문제가 확인됐다. Astra 설계 검토 후 Sol이 `SvgTemplateReview.tsx` 한 파일에서 기존 issue의 유효한 source-part/shape-ID를 복구 후보로 포함하도록 수정했다. 지원되는 기존 역할을 사용자가 명시적으로 선택하게 할 뿐이며, 새 역할·wire field·geometry·run 수를 만들거나 오류를 숨기지 않는다.

## 통합 세션에 전달할 우선순위

1. 실제 등록에는 기존 renderer 가용성과 source-render/classification/raster review 증거를 확보해야 한다. 현재 JSON은 review receipt를 대체하지 않는다.
2. `frame-9`를 사용할 경우 shape 355의 실제 역할을 명시적으로 검토하고 기존 header mapping·typography 계약으로 표현할 수 있는지 확인한다. governing/summary를 title로 대입하거나 원문 고정 문구로 복제하는 경로는 허용하지 않는다.
3. 해당 frame이 필요한 공통 body header가 아니라면 기존 source-page/frame 선택 계약으로 필요한 frame을 고른다. 선택하지 않은 frame의 오류가 해결됐다고 기록하지 않는다.
4. governing 기능은 별도 end-to-end 기능으로 설계하며 이번 커밋에 role union, selector, backend 또는 generation 일부만 추가하지 않는다. 동반 후속 명세를 참고한다.

## 증거와 검증 한계

- `svg-template-registration-blocker-detail-20261202.json`: renderer 없는 baseline의 frame/shape별 issue와 비본문 OOXML 속성 요약.
- `svg-template-registration-renderer-issues-20261202.json`: 기존 renderer 사용 후 frame별 issue와 raster element count.
- 본문 문장, base64 이미지, MD bundle 또는 script는 이 증거 파일에 없다.
- 오프라인 추출은 diagnostic 실행이며 실제 source-render review, publication, generation 또는 PPTX 시각적 수락 검증이 아니다.
- 검토 UI 수정에 대해 기존에 대응하는 component test가 없어 해당 TSX 파일 하나에 TypeScript `transpileModule` 구문 검사를 실행해 diagnostics error 0개를 확인했다. 이는 전체 type check 또는 브라우저 동작 검증이 아니며, 실제 selector 접근·재분석은 통합 세션의 후속 확인 항목이다. 앞선 커밋의 23-test 결과를 이번 참조의 등록 성공 근거로 사용하지 않는다.


