# SVG 템플릿 export 검증 매트릭스

이 문서는 root가 통합 후 실행할 검증 계획이다. JSON은 독립적인 합성 템플릿의 참고 recipe와 생성 입력이며 실제 등록된 template ID나 통과한 산출물이 아니다. CJ는 기존 표본 중 하나이며 범용 레이아웃이나 사실의 출처로 사용하지 않는다.

## 실행 소유권과 보존

실제 등록·생성·편집·버전 적용·내보내기는 root의 runtime lease 후 통합 검증 담당자가 실행한다. 이 세션은 공유 서버 재시작과 실제 생성 작업을 실행하지 않는다. 기존 덱, 원본 파일, pin, snapshot, 영수증, PPTX SHA를 먼저 기록하고 별도 검증 덱에서 수행한다.

참고 입력은 `svg-template-export-matrix-20261202.json`이다. 서로 다른 정렬·색상·제목 길이·선택 필드·본문 종류를 포함한다. 새 템플릿의 본문에 합성 sentinel을 넣었다면 생성 결과에는 이 문구가 없어야 한다. 원본 본문 배치나 사실을 생성 입력의 권한으로 사용하지 않는다. 승인된 v3 glyph authority는 기존 유효 자료만 사용하며 캡처 근거를 합성해 제품 증거로 취급하지 않는다.

## 최소 비교 표본

| 표본 | SVG·웹에서 확인 | PPTX에서 확인 | PDF에서 확인 |
| --- | --- | --- | --- |
| 왼쪽 navy header | 중앙 제목·ID 순서·본문 분리 | native header·table·임베딩 슬롯 | 같은 header 값·페이지 크기·표 문구 |
| 중앙 monochrome | 중앙 정렬·서로 다른 process 본문 | native text와 도형·원본 body 미복사 | 제목과 body text layer·임베딩 폰트 |
| 긴 제목과 선택 chapter | 축소 후 식별자 보존·누락 chapter 전체 숨김 | 잘림·기호 잔여·bold regular 연결 | 같은 표시 값·행 위치·폰트 상태 |
| 오른쪽 footer·ID 없음 | ISO-27001을 요구사항 ID로 추측하지 않음 | footer 위치·chart 한글·EA family | footer 값·chart label·페이지 순서 |
| 승인된 v3 fixed glyph | 기존 승인 authority와 frame pin | 기존 native fixed text 경로 유지 | 같은 authority의 vector path·본문 text layer |

첫 네 recipe는 실제 서로 다른 템플릿에 연결해야 한다. 템플릿 생성·등록의 구체적 API는 통합 검증 담당자가 현재 계약을 사용한다. page lifecycle·본문 편집·전체 덱 template version preview/apply/rollback은 그 담당자의 harness를 재사용하며 여기서 중복 실행하지 않는다. 해당 작업 후 source revision을 고정하고 같은 revision에서 PPTX·PDF를 각각 한 번 요청한다.

## 새 PDF 증거와 해석

최종 PDF를 PDFium으로 읽은 `structuralReadback.fontReadback`에는 페이지별 text object 수, BaseFont 이름, 실제 embedded flag가 있다. `vectorText`는 측정한 text object 존재 여부다. text object가 없는 PDF의 `pdfTextLayer`는 `none`이고 폰트가 없으면 `allFontsEmbedded`는 null이다. BaseFont 이름이나 임베딩 flag만으로 원본 font bytes와의 완전한 동일성 또는 타 PC PowerPoint 이식성을 주장하지 않는다.

승인된 v3 frame의 PDF는 저장된 glyph authority로 고정 텍스트를 vector path로 그린다. `fixedGlyphPreviews`는 authority, materializer, canonical SVG, 저장된 screen display와 실제 export display digest를 기록한다. source와 export에서 인증된 이미지 bytes가 다르게 materialize될 수 있으므로 전체 display digest의 차이만으로 고정 glyph geometry가 달라졌다고 판단하지 않는다. 같은 무이미지 입력의 직접 계약 검증에서는 두 display digest가 같아야 한다. glyph path에는 font embedding이 필요하지 않으며 본문의 실제 text fonts는 별도로 읽는다.

## 통합 산출물 기록

각 표본에서 template pin·snapshot digest·source revision·전체 SVG SHA 목록·operation ID·artifact ID·파일 SHA·converter identity를 함께 기록한다. 웹, 실제 PowerPoint, PDF의 같은 페이지를 비교하고, PDF에서는 텍스트 조회와 font readback을 보존한다. screenshot은 실제 artifact/revision과 연결한다. 이미지 전용 페이지를 native text로 집계하지 않는다.

다른 PC에서 폰트가 없는 상태의 열기·저장·렌더는 이 환경에서 실행할 수 없으므로 별도 미검증 항목이다. 본 문서와 JSON은 실행 결과나 전체 목표 완료를 의미하지 않는다.

## 이 변경의 좁은 검증

기존 16:9 벡터 PDF 계약과 새 v3 glyph 출력·참조 변조 계약만 선택했다. 실제 Chromium PDF 출력에서 텍스트와 임베딩 폰트를 읽었고, 이미지 전용 baseline에는 text/font가 없음을 확인했다. 합성 승인 authority를 사용한 3페이지 PDF에서는 고정 헤더가 path이며 본문은 text이고 무이미지 source/export display digest가 같았다. 이 합성 authority는 검증 fixture이며 실제 source-PDF 승인 증거를 대신하지 않는다.

첫 실행은 2개 통과·1개 실패였다. 실패는 테스트 저장소가 손상 bytes를 함수보다 먼저 차단한 fixture 구성 문제였다. 그 입력만 수정한 뒤 해당 계약 하나가 14.67초에 통과했다. 최종적으로 선택한 계약 3개가 통과했으며 전체 테스트·빌드·린트 또는 공유 runtime 작업으로 확대하지 않았다. 제품의 실제 registration·generation·편집·PowerPoint/PDF 시각 수락은 root의 통합 검증 범위다.
