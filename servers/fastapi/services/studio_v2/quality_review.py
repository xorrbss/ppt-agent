"""Analyze one owner-authorized, unpacked Studio page without changing its evidence."""

import asyncio
import json
import math
from time import monotonic

from services.generation_core.quality.page_outcome import review_page_indices
from services.svg_contract import SVG_CONTRACT_VERSION, source_digest
from services.svg_page_publication import current_review_flag
from services.svg_renderer import SVG_RENDERER_VERSION
from utils.hashing import canonical_json_sha256, is_sha256_hex
from utils.owner_context import get_current_owner_id, get_request_scope_active

from . import author

_SCHEMA = "studio-page-review/v1"
_LIMIT = 64
_AI = {
    "hierarchy": ("주요 내용과 설명의 구분을 확인해 주세요.", "핵심 문구와 보조 문구의 글자 크기 차이를 점검하세요."),
    "spacing": ("인접한 요소의 간격을 확인해 주세요.", "관련 요소끼리 묶고 다른 묶음과의 여백을 비교하세요."),
    "alignment": ("텍스트의 정렬 기준을 확인해 주세요.", "같은 역할의 문구가 공통 기준선에 맞는지 확인하세요."),
    "density": ("내용이 집중된 영역을 확인해 주세요.", "문구를 유지하면서 가까운 항목 사이에 여백을 확보하세요."),
}
_SYSTEM = (
    "Review only the measured text layout of this single slide. Rows are "
    "[zero-based index, x, y, width, height, font px, character count]. "
    "Return only a JSON array of at most four distinct [index, code] pairs for "
    "specific concerns supported by the numbers. Codes: hierarchy, spacing, "
    "alignment, density. Return [] if none. Do not infer content, correctness, "
    "visual approval, missing elements or export quality."
)


def _issue(code, message, suggestion, *, severity="warning", origin="local", **details):
    return dict(code=code, severity=severity, message=message, suggestion=suggestion,
                origin=origin, **details)


def _number(value):
    if type(value) not in (float, int) or not math.isfinite(value) or abs(value) > 1_000_000:
        raise ValueError("studio_review_measurement_invalid")
    return value


def _inspect(record):
    # assets.unpack_record already checked the scoped checksum and rebuilt inline images.
    svg = record["svg"]
    content = record.get("content") or {}
    receipt = content.get("svgReceipt") or {}
    quality = receipt.get("quality") or {}
    digest = source_digest(svg)
    png = receipt.get("png_sha256")
    if receipt and (
        content.get("__svg__") is not True or not is_sha256_hex(png)
        or quality.get("png_digest") != f"sha256:{png}"
        or receipt.get("source_digest") != digest.removeprefix("sha256:")
        or quality.get("source_digest") != digest
    ):
        raise ValueError("studio_review_receipt_mismatch")

    issues = []
    limits = ["저장된 브라우저 측정값만 검토합니다. 원문 의미, 실제 화면과 내보낸 파일은 확인하지 않았습니다."]
    if quality and (quality.get("contract_version") != SVG_CONTRACT_VERSION
            or quality.get("renderer_version") != SVG_RENDERER_VERSION):
        issues.append(_issue("contract", "현재 측정 기준과 버전이 다릅니다.", "현재 버전에서 다시 측정하세요."))
    browser = quality.get("browser_metrics") or {}
    texts = [e for e in browser.get("elements", []) if e.get("has_owned_text") is True]
    if (quality.get("measurement_complete") is not True or not texts
            or browser.get("fonts_ready") is not True or browser.get("probe_error")
            or any(e.get("font_size") is None or not e.get("bbox") for e in texts)):
        issues.append(_issue("incomplete", "텍스트 측정 근거가 부족합니다.", "글꼴과 미리보기 로딩 상태를 확인하세요."))
    if quality and (quality.get("passed") is not True or quality.get("geometry_passed") is not True
            or quality.get("failures")):
        issues.append(_issue("layout", "배치 검사 통과를 확인할 수 없습니다.", "잘림, 겹침과 최소 글자 크기를 확인하세요."))
    native = receipt.get("nativeObjects") or {}
    required = receipt.get("requiredNativeObjects")
    if native.get("dropped") or (required is not None and native.get("accepted", 0) != required):
        issues.append(_issue("native", "편집 개체 수가 일치하지 않습니다.", "표와 차트의 변환 내역을 확인하세요."))
    frame = receipt.get("studio_frame")
    fonts = quality.get("trusted_font_materialization") or {}
    if frame is not None and (
        frame.get("svg_digest") != digest or fonts.get("worker_materialized") is not True
    ):
        issues.append(_issue("frame", "등록 프레임과 글꼴 근거가 불완전합니다.", "등록된 버전과 측정 글꼴을 확인하세요."))

    ready = not issues
    if review_page_indices([quality]):
        limits.append("페이지 검증 완료로 처리되지 않았습니다. 이 검토는 승인 상태를 변경하지 않습니다.")
    if current_review_flag(receipt, svg):
        issues.append(_issue("flag", "기존 검토 표시가 남아 있습니다.", "발행 시 표시된 검토 사유를 확인하세요."))
    if fonts.get("weight_normalizations"):
        issues.append(_issue("weight", "측정 시 글꼴 굵기가 조정되었습니다.", "강조 문구의 굵기를 미리보기와 대조하세요."))
    sizes = [_number(e["font_size"]) for e in texts if e.get("font_size") is not None]
    contrasts = [_number(e["contrast_ratio"]) for e in texts if e.get("contrast_ratio") is not None]
    low = sum(c < 3 for c in contrasts)
    if low:
        issues.append(_issue("contrast", f"측정 대비가 3:1 미만인 텍스트 요소가 {low}개입니다.",
                             "실제 배경에서 글자가 선명하게 구분되는지 확인하세요."))
    if len(contrasts) < len(texts):
        limits.append(f"텍스트 요소 {len(texts) - len(contrasts)}개의 대비는 측정되지 않았습니다.")
    result = {
        "schema": _SCHEMA, "digest": canonical_json_sha256([digest, receipt]),
        "status": "local" if ready else "unverified", "advisory_only": True,
        "issues": issues, "limitations": limits,
        "metrics": {"text_elements": len(texts), "min_font_px": min(sizes, default=None),
                    "contrast_measured": len(contrasts), "low_contrast": low},
        "usage": {"calls": 0, "model": None, "input_tokens": 0, "output_tokens": 0, "elapsed_ms": 0},
    }
    return result, browser, texts


def _finish(result, start):
    result["usage"]["elapsed_ms"] = round((monotonic() - start) * 1000)
    return result


def local_review(record: dict) -> dict:
    """Purely local findings. No author request, score or updated verification flag."""
    start = monotonic()
    return _finish(_inspect(record)[0], start)


def _spatial_indices(browser, texts):
    """Cover occupied parts of the slide and keep close neighbours together."""
    if len(texts) <= _LIMIT:
        return list(range(len(texts)))
    width, height = (_number(browser[k]) for k in ("width", "height"))
    if min(width, height) <= 0:
        raise ValueError("studio_review_measurement_invalid")
    # Reserve up to two adjacent pairs per tile. The remainder samples the
    # unrepresented text in reading order, including long tables below the fold.
    side = max(1, math.isqrt(_LIMIT // 4))
    tiles = {}
    boxes = []
    for i, item in enumerate(texts):
        x, y, w, h = (_number(item["bbox"][k]) for k in ("x", "y", "width", "height"))
        cx, cy = x + w / 2, y + h / 2
        tile = (max(0, min(side - 1, int(side * cx / width))),
                max(0, min(side - 1, int(side * cy / height))))
        tiles.setdefault(tile, []).append(i)
        boxes.append((cx, cy, w, h))

    selected = set()
    for members in tiles.values():
        for axis in (0, 1):
            cross = 1 - axis
            ordered = sorted(members, key=lambda i: (boxes[i][cross], boxes[i][axis]))
            pairs = []
            for a, b in zip(ordered, ordered[1:]):
                u, v = boxes[a], boxes[b]
                if abs(u[cross] - v[cross]) >= (u[cross + 2] + v[cross + 2]) / 2:
                    continue
                gap = abs(u[axis] - v[axis]) - (u[axis + 2] + v[axis + 2]) / 2
                pairs.append((gap, a, b))
            if pairs:
                selected.update(min(pairs)[1:])
        if not selected.intersection(members):
            selected.add(min(members, key=lambda i: texts[i]["font_size"]))

    rest = sorted((i for i in range(len(texts)) if i not in selected),
                  key=lambda i: (boxes[i][1], boxes[i][0]))
    slots = _LIMIT - len(selected)
    selected.update(rest[(2 * i + 1) * len(rest) // (2 * slots)] for i in range(slots))
    return sorted(selected)


def _context(browser, texts, indices=None):
    if indices is None:
        indices = _spatial_indices(browser, texts)
    # Narrow numeric projection only. Never include SVG, text, IDs, URLs or images.
    rows = []
    for i, original in enumerate(indices):
        element = texts[original]
        box = element["bbox"]
        rows.append([i, *(round(_number(box[k]), 2) for k in ("x", "y", "width", "height")),
                     round(_number(element["font_size"]), 2), len(element.get("owned_text") or "")])
    return {"canvas": [_number(browser["width"]), _number(browser["height"])], "rows": rows}


def _region(center, extent, labels):
    if center < extent / 3:
        return labels[0]
    return labels[2] if center > 2 * extent / 3 else labels[1]


def _suggestions(pairs, context):
    if not isinstance(pairs, list) or len(pairs) > 4:
        raise ValueError
    issues = []
    seen = set()
    for pair in pairs:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError
        index, code = pair
        if (type(index) is not int or not 0 <= index < len(context["rows"])
                or not isinstance(code, str) or code not in _AI or (index, code) in seen):
            raise ValueError
        seen.add((index, code))
        _, x, y, w, h, *_ = context["rows"][index]
        width, height = context["canvas"]
        row = _region(y + h / 2, height, ("상단", "중단", "하단"))
        col = _region(x + w / 2, width, ("왼쪽", "중앙", "오른쪽"))
        message, suggestion = _AI[code]
        issues.append(_issue(code, f"[{row} {col}] {message}", suggestion,
                             origin="ai", severity="suggestion", index=index))
    return issues


async def review_page(record: dict, *, user_id: str) -> dict:
    """Explicit request only. Caller reserves the scoped page/digest before generation.

    Attach a prior server result as quality_review on replay. Cross-process locking
    and durable deduplication belong to the same owner-scoped ticket transaction.
    """
    start = monotonic()
    owner = get_current_owner_id()
    if not isinstance(user_id, str) or not user_id.strip() or (
        (get_request_scope_active() or owner is not None) and (owner is None or str(owner) != user_id)
    ):
        raise ValueError("studio_author_owner_invalid")
    result, browser, texts = await asyncio.to_thread(_inspect, record)
    if result["status"] == "unverified":
        return _finish(result, start)
    saved = record.get("quality_review")
    if saved is not None and (not isinstance(saved, dict) or saved.get("schema") != _SCHEMA
                              or saved.get("digest") != result["digest"]
                              or saved.get("status") != "completed"):
        raise ValueError("studio_review_cache_invalid")
    # Earlier reviews indexed the first 64 nodes. Keep their original locations
    # when replaying a saved decision even if a new request would sample differently.
    indices = list(range(min(len(texts), _LIMIT)))
    if saved is None or "sample_indices" in saved:
        indices = _spatial_indices(browser, texts)
        if saved is not None and indices != saved["sample_indices"]:
            raise ValueError("studio_review_cache_invalid")
        if len(texts) > _LIMIT:
            result["sample_indices"] = indices
            result["limitations"].append("페이지 전역에서 서로 가까운 문구와 영역별 표본을 골랐습니다.")
    context = _context(browser, texts, indices)
    result["limitations"].append(
        f"AI 검토 범위는 텍스트 요소 {len(texts)}개 중 {len(context['rows'])}개의 위치·크기·글자 수입니다."
    )
    if saved is not None:
        pairs = [[i["index"], i["code"]] for i in saved["issues"] if i["origin"] == "ai"]
        result["issues"].extend(_suggestions(pairs, context))
        result.update(status="completed", reused=True)
        return _finish(result, start)

    usage = result["usage"]
    usage.update(model=author._MODEL, calls=None, input_tokens=None, output_tokens=None)
    try:
        raw, counts = await asyncio.to_thread(author._generate, _SYSTEM, context, 512)
    except Exception:
        result["status"] = "unavailable"
        result["limitations"].append("AI 응답과 실제 호출량을 확인할 수 없어 로컬 결과만 표시합니다.")
        return _finish(result, start)

    usage["calls"] = 1
    for key in ("input_tokens", "output_tokens"):
        count = getattr(counts, key, None)
        if type(count) is int and count >= 0:
            usage[key] = count
    try:
        if not isinstance(raw, str) or len(raw) > 2048:
            raise ValueError
        result["issues"].extend(_suggestions(json.loads(raw), context))
        result["status"] = "completed"
    except (ValueError, RecursionError):
        result["status"] = "invalid_response"
        result["limitations"].append("AI 응답 형식을 확인할 수 없어 로컬 결과만 표시합니다.")
    return _finish(result, start)
