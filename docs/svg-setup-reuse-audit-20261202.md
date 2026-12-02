# SVG setup 성공 결과 재사용 조사 (2026-12-02)

대상 기준: `59b56b758`의 setup 경로. 문서 작업 기준: `15f78a55d`.
범위는 `content_brief`, `outline`, 직접 연결된 checkpoint와 bootstrap accounting이다.
코드와 이력만 조사했으며 현재 DB, 실행 로그, 실제 provider 호출은 확인하지 않았다.

## 결론

현재 구현에는 성공한 content brief와 저장된 outline의 재사용이 이미 있다.
현재 기준에서 동일한 성공 결과가 재구매된 사례나 그 원인은 입증되지 않았다.
따라서 별도 cache, 새 checkpoint, migration 또는 재사용 조건 변경을 추가할 근거가 없다.
이 문서는 성능 개선이나 운영 성공을 주장하지 않는다.

## 기존 동작과 근거

| 대상 | 확인한 동작 | 구현 위치 |
| --- | --- | --- |
| Brief 저장 | `applied` / `retry_applied`이고 `ContentBrief`인 결과만 저장한다. Timeout fallback은 저장하지 않는다. | `servers/fastapi/services/authored_content_brief_checkpoint.py`: `_STORABLE_STATUSES`, `run_content_brief_with_checkpoint` (66, 186, 277행) |
| Brief identity | 같은 generation job의 content, language, document context, tone, verbosity, instructions, writing policy에 대한 digest가 일치해야 재사용한다. | 같은 파일: `content_brief_checkpoint_input` (71행) |
| Brief 재사용 | 저장 결과가 있으면 `reused`, provider 시도 수 0으로 반환한다. 입력 불일치, 손상 또는 저장소 오류는 재계산으로 이어질 수 있다. | 같은 파일: `_load_reusable_brief`, `_store_brief`, `run_content_brief_with_checkpoint` (123, 162, 248행) |
| Durable 저장 | 기존 `AuthoredDeckPlanCheckpoint`가 input/output digest와 `produced_attempt_number`를 보관한다. 쓰기는 running job의 attempt token/number 및 연결된 running operation의 attempt token/number를 조건으로 한다. | `servers/fastapi/services/authored_deck_plan_checkpoint.py`: `load_authored_deck_plan_checkpoint`, `commit_authored_deck_plan_checkpoint` (100, 129행) |
| Outline 재사용 | 저장된 `job.authored_outline`을 복원하여 brief와 outline 생성 분기를 건너뛴다. Uniform header는 별도 frozen binding 조건을 적용한다. 일반 outline은 후처리 뒤 저장한다. | `servers/fastapi/services/presentation_generation_pipeline.py`: saved outline 분기 (950행 부근), 최초 저장 (1256행 부근) |
| Worker 설정 | durable request에서 Codex preset과 admitted stage tier snapshot을 복원한다. | `servers/fastapi/services/presentation_generation_operation_handler.py` (535–556행) |
| Accounting | 실제 provider call과 receipt 전체 이력을 대조하고 admission 수량·비용 합계를 검증한다. 재사용을 위해 기존 call이나 receipt를 지우는 경로는 없다. | `servers/fastapi/services/svg_presentation_checkpoint.py`: `_verify_setup_accounting`, `_verified_outline_bootstrap`, `verify_svg_checkpoint_bootstrap` (294, 387, 559행) |

기존 좁은 검증 위치는 `servers/fastapi/tests/unit/test_content_brief_checkpoint.py`이다.
같은 입력의 resume에서 provider 호출 없이 재사용하는 경우, 입력 변경 시 재계산,
timeout fallback 미저장 사례가 있다. 이번 문서 작업에서 실행하지 않았다.

## 과거 O3 상태의 정정

`docs/svg-setup-retry-bootstrap-design-20261119.md`는 O3를 미구현 후속 과제로 설명한다.
하지만 brief checkpoint는 `263e2ccdd` (2026-09-06)에 이미 추가되었고,
`ddf6fb38d` (2026-09-29)는 policy 위치를 옮겼으며,
`4dec21eb6` (2026-10-13)는 writing policy를 반영했다.
따라서 “성공 결과 재사용 기능 자체가 없다”는 해석은 코드 이력과 맞지 않는다.
원문에 기록된 당시 승인 범위와 관측 ledger는 그대로 역사적 기록으로 남긴다.

과거 문서의 section 2에는 attempt 1과 2 각각 성공 처리된 brief provider call 두 건,
각 82,503 microunits가 기록되어 있다. 반복된 비용은 165,006 microunits이다.
이는 과거 문서의 보고이며 현재 DB를 다시 검증한 수치가 아니다.
Provider call의 `succeeded`만으로 최종 brief의 schema 검증 성공이나 checkpoint 저장 성공을
확정할 수 없다. 재계산 원인을 구분하려면 해당 attempt의 최종 brief status와 checkpoint
저장·조회 결과가 필요하다. 현재 자료만으로 cache 부재를 원인으로 단정하지 않는다.

## 미확인 identity 위험과 후속 조사 후보

다음은 코드에서 확인한 계약의 범위와 후속 후보이며, 운영 장애나 변경 승인으로 확정하지 않는다.

- Brief digest에는 effective provider/model, reasoning 설정, prompt/schema revision,
  template identity가 명시적으로 포함되지 않는다. Brief 입력 자체에 template을 받지 않는
  현재 구조에서 모든 template 변경을 무효화 사유로 삼아야 하는지도 별도 판단이 필요하다.
- `get_model()`과 `get_llm_config()`는 runtime settings를 읽는다. 저장된 preset/tier 복원은
  존재하지만 brief checkpoint가 실제 생성 당시의 모든 설정과 일치함을 독립적으로 증명하지는 않는다.
- Outline은 job에 고정되지만 이 분기에 독립적인 input/model/config digest envelope는 없다.
  이미 page checkpoint가 생긴 outline을 임의로 무효화하면 slide index 계약을 깨뜨릴 수 있다.
- 기존 저장 결과에 새 identity를 소급해서 만들어서는 안 된다. 필요한 증거가 없는 결과는
  검증됐다고 간주할 수 없으며, 일괄 무효화 또한 추가 구매를 일으킬 수 있다.

실제 개선은 동일 job·operation의 성공 결과, checkpoint 존재 여부, identity와 저장 실패 여부를
먼저 대조한 뒤 필요한 경로로 한정해야 한다. 다른 operation이나 tenant 간 공유는 이번 범위가 아니다.

## 유지해야 할 경계

재사용 최적화는 기존 owner/tenant, attempt/fencing, admission 및 publication 검증을 보존해야 한다.
모든 call과 receipt의 일대일 대응, 실제 지출 이력, 실패 시 추정 비용 계상,
request/cost limit, 기존 page·published 결과 검사와 `public_provider_result_unknown` 거부를 유지한다.
완료한 결과를 읽었다는 이유로 새 성공 receipt를 만들거나 기존 지출을 취소하지 않는다.

이번 변경은 이 조사 문서 한 파일뿐이다. 코드·테스트·서버·DB·provider 호출을 변경하거나 실행하지 않았다.
