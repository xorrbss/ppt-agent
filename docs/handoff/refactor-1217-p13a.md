# P13a · 제공 MD의 원본 SVG ID 별칭

기준 `3867d0f1b` · 정적 진단만 수행. 경로는 `servers/fastapi/services/` 기준이며 작성 모듈은 `generation_core/authoring/`, 드라이버는 `generation_core/drivers/svg/`에 있다.

## 구현에 필요한 변경

1. **신규 승인에서만 축소한다.** `../utils/get_env_concurrency.py:178-188`은 미설정을 v1으로 읽는다. `svg_generation_admission.py:553-565,586-612`가 이미 파싱한 뷰를 `svg_templates/supplied_authoring.py:86-91,117-124`에서 제공 프로필이 있을 때만 제한한다. v1 또는 명시 목록에 `id_alias`가 있으면 그 단계만 고정하고 off·빈 값·다른 단계만 선택한 경우 키를 두지 않는다. 잘못된 설정은 기존 오류를 유지한다. 재개 시 환경을 다시 읽거나 기존 스냅샷을 바꾸지 않는다 (`svg_author_output_view.py:66-117`).
2. **페이지 전체로 대응표를 만든다.** `author_source_svg_layout.py:187-208,340-346,359-373`에서 제공 MD도 저장된 뷰와 필터 전 facts를 전달한다. 프레임·보존 필터 뒤에 다시 번호를 매기면 복구와 어긋난다. `author_slide_svg.py:1181-1196,1212-1218`의 제공 분기는 뷰를 거부한 뒤 계획을 초기화한다. 기존 범위 제한을 유지하면서 스냅샷과 인자 일치, 단일 단계, 전체 facts를 확인하고 같은 계획을 요청 조립과 응답 처리에 쓴다. 대응표 생성 불가 시 기존 inactive 사유를 기록하고 별칭 지시를 생략한다 (`svg_author_output_view.py:140-171,208-219`).
3. **모델에 보일 복사본만 변환한다.** `svg_templates/supplied_authoring.py:166-175,223-226`의 compact_fact 호출 직후 `outbound_source_content`로 사실·셀·연결 대상의 element_id를 바꾼다. 이후 이미지 목록(:259-276)과 차트 placeholder.id(:335-351)도 이 복사본에서 파생한다. 완성된 payload에 한 번 적용하면 이미지와 차트의 중복 필드에 긴 ID가 남는다 (`source_id_alias.py:87-98`). source_id, 원본 도형 연결 id, slot_id/href, 프레임·보존 근거, MD와 사용자 지시, 원본 content 기반 예시 선택은 그대로 둔다.
4. **제공 전용 출력 계약을 맞춘다.** 일반 source_rules는 제공 경로에 전달되지 않는다 (`author_source_svg_layout.py:359-361`). `svg_templates/supplied_authoring.py:27-31,370-389`의 출력 계약에 활성 시에만 `source_id_alias.py:34-38`의 복사 규칙을 추가한다. 표는 t 그룹에 id만, 직계 rect는 ID 생략, 직계 셀 text는 c를 유지한다. 행 축약·글꼴 기본값은 켜지 않는다. 차트는 직접 작성과 서버 placeholder 모두 k를 그대로 쓴다. :317-334가 삽입하는 `server_chart.py:107-110,126-151`의 v8 예시는 native-chart-SLUG를 제시하므로 제공 별칭 요청에서만 이 예시를 정정한다. 값·축·라벨·직접 작성 분기는 보존한다.

## 재시도와 응답

- `author.py:562-594`와 `author_source_svg_layout.py:78-98,302-320`은 이전 raw를 이미 고정 뷰로 복원해 정식 ID로 진단한다. `svg_templates/supplied_authoring.py:240-256`에서만 힌트에 `outbound_correction_hint`, 프레임 제거 후 이전 본문에 `outbound_previous_svg`를 적용한다. 원본 SVG·PNG 해시는 유지한다. `svg_page_remake.py:595-605`도 이 경로를 쓴다. 힌트 치환은 토큰 단위이므로 원문 인용과 같은 문자열인 경우를 주의한다 (`source_id_alias.py:110-132`).
- `author_slide_svg.py:1762-1805,1854-1876`은 계획만 유지하면 보존·거버닝·네이티브 추출 전에 ID를 복원하고 시도별 뷰 영수증을 남긴다. `source_id_alias.py:135-155`는 XML id와 차트 part만 복원한다. 미등록·중복·잘린 ID를 추측해 고치지 않는다. 기존 정식 facts로 바인딩한다 (`author_source_svg_layout.py:374-389`).
- `source_content/governing_copy.py:21-44,96-118,132-143`의 governing-copy와 근거 source_id·인용 범위는 별칭 대상에서 제외한다. `author_source_svg_layout.py:135-141`은 허가된 추가 문장도 extra로 진단할 수 있다. 해당 시도에서 검증된 거버닝 문장만 진단에서 구분하고 전역 예외는 두지 않는다.

## 복구와 선택 위험

- `svg_partial_recovery.py:2354-2377,2531-2552,2892-2908,3038-3046,3313-3318`은 저장된 뷰와 전체 페이지로 복원한다. 완료 후보 선택 시 재계산한 뷰 영수증까지 비교하므로 원본 raw와 대응표 순서를 보존한다. 뷰가 없는 작업은 기존 방식으로 읽는다. `svg_checkpoint_recovery.py:69-79`의 구형 댓글·공급자 복구는 핀 존재 시 제외된다. 이 제한을 우회하지 않는다.
- **기존 복구 경로의 누락** · `svg_partial_recovery.py:3805-3811,3948-3994,4360-4370`의 실패 응답 재검증은 뷰를 복원해도 보존 선언 처리와 보존 인자 전달이 빠져 있다. 등록 템플릿은 보존이 고정되므로 `svg_source_layout.py:872-877`에서 최초 바인딩 오류와 다른 오류로 거절될 수 있다. :2892-2956과 같은 보존·복원 순서 및 영수증 대조를 권장한다. 봉인된 재시도 영수증도 :2950-2956에서 만든 거버닝을 :3169-3177에서 누락하므로 :2540-2544 대조에 주의한다.
- **선택과 이력** · `svg_generation_admission.py:635-645`, `svg_templates/generation.py:35-47,431-437`의 선택 digest·공유 프레임·프로필을 바꾸지 않는다. 뷰는 최상위 스타일에만 둔다. `svg_partial_recovery.py:268-272,4564,5339-5342,5556-5565`상 작성 모듈 변경으로 코드 식별자가 달라지면 기존 복구 승인 재검증이 실패할 수 있다. 과거 응답 파싱 호환과 기존 승인 유효성은 별개다.
