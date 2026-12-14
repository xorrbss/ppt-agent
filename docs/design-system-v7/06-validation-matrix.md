# #19 실사용 검증 준비표

## 입력 확보와 실행 가능 범위

기준 폴더는 ppt-agent/artifacts/v7-user-test-1214다. CJ-v7-test.zip 루트의 samples.json, index.html, review.html, CJ-v7-local-3.pptx는 각각 폴더의 동명 파일과 바이트가 일치했다. sessions.json은 압축 밖에만 있다. HTML은 비교 자료이고 3장 PPTX는 이전 출력이다. 등록 원본이나 서비스 요청으로 재사용하지 않는다.

|범위|입력과 기준 자료|측정 가능 범위와 차단 사유|
|---|---|---|
|공통 6건|압축 루트 samples.json의 4·8·7·14·13·23과 docs/design-system-v7/replay-results.json의 cases|원본에서 분리한 구조화 사례로 취급한다. 사례별 inputDigest 6/6 일치. 기존 입력과의 동일성만 확인할 수 있으며 등록 원본, 전체 요청 옵션과 자산은 복원할 수 없다.|
|확장 9건|같은 파일의 공통 6건과 합성 차트 X1·X2·X3, 압축 루트 index.html|추가 3건은 합성 회귀용으로 분리한다. 공통 6건의 재생 기록에는 추가 3건의 기준 해시가 없다. 9건 전체를 원본 재현이나 서비스 성공 건수로 집계할 수 없다.|
|전체 37장|승인 전용 원본과 등록 템플릿, 페이지 순서 및 자산 대응표 필요|지정 자료에 전체 원본과 등록 패키지가 없다. 승인된 입력 확보 전에는 페이지 보존·순서·자산 누락을 측정할 수 없다. 9건 반복으로 대체하지 않는다.|

입력 확인 시 사례 키로 값만 꺼낸 뒤 모든 객체 키를 정렬하고 배열 순서는 유지한다. 유니코드를 그대로 두고 구분자 주변 공백 없이 JSON으로 직렬화한 UTF-8 바이트의 SHA-256을 해당 inputDigest와 비교한다. 불일치하면 기준 재생과 분리한다. samples.json을 직접 제출할 수 있는 API 요청 형식인지는 확인되지 않았다.

## #1~5 통합 후 재사용할 검사

경로 기준은 servers/fastapi/tests/다. 아래는 기존 검사 위치이며 이번에 실행하지 않았다.

|단계|파일|#19에서 별도로 확보할 증거|
|---|---|---|
|등록과 대표 페이지 선택|unit/test_svg_template_real_deck_registration.py|신규 등록에서 실제 분석한 페이지와 전체 생성 대상의 구분|
|본문 구성|unit/test_svg_template_body_composition.py|동일 입력에 선택된 구성과 본문 스타일 적용 결과|
|이전 등록본 재생|unit/test_svg_template_native_fixed_text.py 및 fixtures/svg_template_native/legacy-v1-package.json|고정 텍스트 버전 호환 검사와 별도로 승인된 이전 등록본의 실제 재생 결과|
|생성 및 발행|unit/test_svg_source_generation_flow.py|검증 기록 누락 시 발행 차단 여부와 실제 작업별 발행 결과|
|내보내기 재사용|unit/test_svg_export_identity_join.py|입력 변경 시 이전 결과가 재사용되지 않았음을 보여 주는 작업과 다운로드 파일의 연결|

신규 등록과 이전 등록본은 별도 실행으로 기록한다. 각 실행에서 요청 사례 수, 실제 생성 장수, 검증을 통과한 장수, 실패·미실행 사유를 구분한다. 이번 확인은 저장 자료 대조와 검사 경로 확인에 한정했다.
