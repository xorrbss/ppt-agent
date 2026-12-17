"""Read-only review of the same material used for registration and authoring."""
from .frame_rules import skill_review
from services.generation_core.authoring.design_skill.fixed_geometry import extract_fixed_geometry


def registration_review(package, instructions, *, allow_candidate=True):
    review = skill_review(package, instructions)
    if not allow_candidate:
        review["candidate"] = None
    checks = review["checks"] = []

    def report(code, message, level="warning"):
        checks.append(dict(code=code, level=level, message=message))

    if not package:
        return review
    composition = (package.get("body_composition") or {}).get("grammar") or {}
    style = package.get("component_style") or {}
    body = composition.get("pages_sampled", 0)
    sample = style.get("pages_sampled", 0)
    if body or sample:
        report("patternCoverage",
               f"선택 프레임 {len(package.get('frames', []))}개 · 원본의 호환 본문에서 배치 {body}장, 구성 요소 {sample}장 분석",
               "info")
    if not body or not sample:
        report("partialPatternEvidence", "본문 배치 또는 구성 요소의 반복 근거가 부족합니다.")
    elif body < 2:
        report("singleLayout", "본문이 한 장이라 페이지 간 반복 여부는 확인할 수 없습니다.")
    if not package.get("shared_body_frame_id"):
        report("unconfirmedBody", "공통 본문 프레임이 지정되지 않았습니다. 후보의 적용 범위를 확인하세요.")
    candidate = review.get("candidate")
    if candidate:
        report("candidateOnly", "아래 검사는 보완 후보 기준입니다. 기존 지침과 등록본은 유지됩니다.", "info")
    canvas = package["source_canvas"]["logicalSize"]
    geometry = extract_fixed_geometry((candidate or instructions or {}).get("text", ""),
                                      canvas["width"], canvas["height"], typography=True)
    if not geometry or not {"title", "route"} <= geometry.keys():
        report("headerIncomplete", "경로와 제목의 고정 영역을 확인할 수 없습니다.")
        return review
    if not geometry.get("title_px"):
        report("titleSize", "고정 제목의 글자 크기가 지정되지 않았습니다.")
    if not geometry.get("number"):
        report("pageNumber", "하단 페이지 번호의 고정 위치가 없습니다.", "info")
    if "right" in geometry and "diagonal" not in geometry:
        for frame in package.get("frames", []):
            if frame.get("role") != "body":
                continue
            if any(e.get("kind") in ("path", "image") and
                   e["bounds"]["y"] < geometry["header"]["h"] and
                   e["bounds"]["x"] < geometry["right"]["x"] <= e["bounds"]["x"] + e["bounds"]["width"]
                   for e in frame.get("elements", [])):
                report("headerAccent", "원본 헤더의 경계 장식이 고정 헤더에 반영됐는지 확인하세요.")
                break
    return review
