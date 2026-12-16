# P09c · 동일 PPTX 신규 등록과 원본 재스타일 QA

기준 `bb91aa7e7`의 정적 추적이다. 아래는 후속 QA 절차이며 실행 결과는 없다. API 루트는 `/api/v1/ppt`, 등록 경로 T는 그 아래 `/svg-templates/v1`이다.

## 1. 같은 입력으로 두 건 등록

1. 같은 소유자·테넌트에서 GET T`/availability`의 `enabled=true`를 확인한다. `SVG_USER_TEMPLATES_ENABLED` 기본값은 꺼짐이며 비활성 등록은 503이다.
2. UI는 등록마다 `uploadDoc`을 호출한다. POST `/assets/documents`에 multipart `file` 한 개를 올리고 POST `/references/snapshots`에 `provider_id=uploaded_document`, `source.asset_ids`에 반환된 `asset_id` 한 개를 보낸다. 두 요청에 각각 Idempotency-Key를 사용한다. 응답 `snapshot_id`가 `referenceSnapshotId`다. API에서는 유효한 동일 스냅샷을 양쪽에 쓸 수 있다. 등록별 보존 복사본이 생기므로 원본 동일성은 PPTX 바이트 SHA-256으로 대조한다.
3. POST T`/register` 두 번에 서로 구분되는 `name`, 위 `referenceSnapshotId`, `registrationMode=framed`를 넣는다. `templateId`는 생략하고 `expectedHeadRevision`은 기본 0을 쓴다. `optimizeDesign`은 UI 기본 true를 양쪽에 명시하고 페이지 범위·글꼴·고정 텍스트 옵션을 맞춘다.

| 조건 | 해당 요청에만 추가 | 초안에서 확인 |
|---|---|---|
| MD | 추출 해제 후 .md 또는 .markdown 가져오기. `designInstructions.text`는 UTF-8 원문, `designInstructions.source=user` | 공백뿐인 파일, NUL, 디코딩 실패는 중단. 가져온 원문과 대조 |
| 자동 | PPTX 선택 후 추출 체크. `extractDesignSkill=true`만 추가 | `designInstructions.source=extracted`와 비어 있지 않은 text, 해당 추출 작업의 성공 확인 |

자동에 `designInstructions`, 기존 `templateId`, `style-only` 중 하나라도 함께 보내면 `svg_design_skill_registration_conflict`다. 제출 모델도 source=extracted를 허용하므로 표시만으로 자동 추출을 입증할 수 없다. `optimizeDesign`은 디자인 비교 설정이다. 자동에서 `sourcePages`를 생략하면 전 페이지 분석과 시각 검토 정책이 추가된다. 분석 범위까지 통제하려면 양쪽에 같은 유효한 `sourcePages`를 명시한다. 기본 경로 비교 시 이 차이를 기록한다.

## 2. 동결·검토·게시

- 202의 `template.templateId`, `operationId`를 각각 보관한다. GET T`/{templateId}/draft`에서 현재 작업 일치, `state=succeeded`, `template.registrationState=review-required`, 위 지침을 확인한다. 실패 시 `errorCode`를 기록한다. 단일 PPTX 바인딩 변경, 검토 자료 누락·불일치, 자동 추출의 이미지·권한 검증 실패, 지원 공급자(Codex/OpenAI) 또는 structuredOutput·vision·thinking, 가격·예산, 응답 검증 실패 시 중단한다. 자동 추출은 공급자 호출 승인이 필요한 단계다.
- 등록 작업의 `extract_design_skill`은 `extract_design_instructions`를 호출하고 결과를 `extracted_design_instructions`에 남긴다. 두 경로 모두 `freeze_design_instructions`가 `style_projection.design_instructions`에 version(`svg-template-design-instructions/v1`), source, text를 넣고 projection digest를 다시 계산한다. 별도 `authoringProfile.instruction`과 `governing`은 `supplied_authoring_profile`에 저장된다. 이 비교에서는 생략한다. 일반 요청 `instructions`도 스킬 선택 필드가 아니다.
- 원본과 프레임을 직접 검토한 뒤 POST T`/{templateId}/publish`에 최신 `operationId`, `expectedHeadRevision=0`, 중복 없는 비어 있지 않은 `selectedFrameIds`(대표 지정 시 포함), `confirmReview=true`, `styleOnly=false`를 보낸다. 보류 중 편집, 검토·폰트 오류, 작업 또는 head 충돌은 중단한다. 응답 `template`의 ready, framed, `hasDesignSkill=true`, `pin`의 templateId·revision·digest를 각각 보관한다. 프레임은 각 초안의 ID로 선택한다.

## 3. 동일 콘텐츠로 선택 대조

1. 재스타일할 콘텐츠 PPTX의 업로드 스냅샷으로 POST `/source-content/v1/analyze`에 multipart `referenceSnapshotId`, `contractVersion=source-content-analysis-request/v1`과 Idempotency-Key를 보낸다. ready 응답의 `manifestPin`(manifestId, digest)을 양쪽 `sourceContentManifestPin`으로 고정한다. 등록용 pin과 구분한다.
2. **프레임과 스킬을 함께 비교**할 때는 각 카드의 동일한 pin을 그 실행의 템플릿과 스킬 양쪽에 명시한다. POST T`/capability`에 `templatePin`, `mode=template-redesign`, 원본 규격 `canvas`, `sourceMode=source_content_restyle`, `hasCompanyMaster=false`, `hasCommonTitleDesign=false`를 보낸다. preparation-required면 T`/adaptations`에 templatePin·canvas로 POST한 뒤 작업 완료 후 재조회한다. available만 진행한다. 다른 소유자, 보관·오래된 digest, builtin, 스타일 전용, free-design 템플릿 모드, 캔버스 불일치는 중단한다.
3. 기존 UI 생성 흐름에서 아래 필드를 유지한다. `strategy=svg`, `sourceMode=source_content_restyle`, `contentPolicy`는 `SOURCE_CONTENT_POLICY` 그대로 사용한다. 원문·표·차트·이미지·순서·장수를 보존하고 요약·확장을 끈다. 공통 헤더는 free, 표지 예외는 false로 둔다. 마스터·별도 디자인 참조·명시적 authored_style은 제외한다.

| POST 경로 | 프레임 + 명시적 스킬 필드 |
|---|---|
| `/presentation/create` | `svg_template_pin`, `svg_template_mode=template-redesign`, `svg_design_skill_pin`, 선택적 `svg_template_frame_map` |
| `/presentation/generate/async` | `svgTemplatePin`, `svgTemplateMode=template-redesign`, `svgDesignSkillPin`, 선택적 `svgTemplateFrameMap`. `template=authored`, `export_as=pptx`, slides_markdown 생략, 웹 검색·vision QA 끔 |

템플릿만 선택해도 지침이 작성 입력에 투영될 수 있다. 명시적 스킬은 별도로 선택해야 `design_skill_policy`에 `reverse-design-v1`과 instructions_digest가 동결된다. 두 pin이 다르면 `svg_design_skill_selection_conflict`다. **스킬만 비교**하려면 양쪽 모두 템플릿 pin·mode·frame map을 빼고 등록된 사용자 스킬 pin과 기본 authored_style, generation_mode auto 또는 free-design을 쓴다. 이 경우 템플릿 프레임은 적용되지 않는다. 빈 지침, 재생 시 선택·지침 digest 불일치는 실패로 처리한다.

## 코드 위치

- `servers/nextjs/app/(presentation-generator)/` 아래 `upload/components/SvgTemplatePicker.tsx:372`, `SvgTemplateRegistrationDesignInstructions.tsx:18`, `SvgTemplateDesignInstructions.tsx:40`, `SvgDesignSkillSelection.tsx:44`, `services/api/presentation-generation.ts:110,462,843`, `services/api/source-content/contract.ts:65,108`
- `servers/fastapi/` 아래 `api/v1/ppt/endpoints/svg_templates.py:50,226,384`, `models/generate_presentation_request.py:116,547`
- `servers/fastapi/services/svg_templates/` 아래 `registration.py:72,191,308,612–642`, `skill_extraction/runtime.py:334`, `skill_extraction/request.py:409`, `design_instructions.py:28`, `supplied_authoring.py:37,82`, `catalog.py:221,300`
- `servers/fastapi/services/` 아래 `svg_generation_admission.py:81,613`, `svg_design_skill_policy.py:25,57,92`, `generation_core/drivers/svg/project_style.py:126`, `generation_core/authoring/design_skill/prompt.py:112`
