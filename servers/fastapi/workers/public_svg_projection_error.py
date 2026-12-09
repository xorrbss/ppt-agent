"""Bounded projection failure context shared by converter and worker boundary."""

from __future__ import annotations

import re
import json
from collections.abc import Mapping
from contextlib import contextmanager

from workers.public_worker_store import PublicWorkerExecutionError


class SvgExportProjectionError(PublicWorkerExecutionError):
    def __init__(self, page_index: int | None, error: BaseException) -> None:
        super().__init__("svg_source_export_projection_invalid")
        self.page_index = page_index
        candidate = getattr(error, "code", None)
        if candidate is None and isinstance(error, ValueError):
            candidate = str(error)
        type_name = type(error).__name__
        if not re.fullmatch(r"[A-Z][a-zA-Z0-9]{0,63}", type_name):
            type_name = ("Exception" + re.sub(r"[^a-zA-Z0-9]", "", type_name))[:64]
        self.reason_code = (
            candidate if isinstance(candidate, str) and re.fullmatch(r"svg_[a-z0-9_]{1,100}", candidate)
            else type_name
        )
        self.detail = {"page_index": self.page_index, "reason_code": self.reason_code}


def projection_failure_detail(value: object) -> dict[str, object]:
    """Validate the only projection fields allowed over the worker wire."""
    if not isinstance(value, Mapping) or set(value) != {"page_index", "reason_code"}:
        raise ValueError("svg_export_projection_failure_detail_invalid")
    page_index, reason_code = value["page_index"], value["reason_code"]
    if (page_index is not None and (type(page_index) is not int or not 0 <= page_index < 2**31)):
        raise ValueError("svg_export_projection_failure_detail_invalid")
    if not isinstance(reason_code, str) or not re.fullmatch(
            r"(?:svg_[a-z0-9_]{1,100}|[A-Z][a-zA-Z0-9]{0,63})", reason_code):
        raise ValueError("svg_export_projection_failure_detail_invalid")
    result = {"page_index": page_index, "reason_code": reason_code}
    if len(json.dumps(result).encode("utf-8")) > 512:
        raise ValueError("svg_export_projection_failure_detail_invalid")
    return result


@contextmanager
def projection_page(page_index: int):
    """Attach the known zero-based page exactly where projection executes."""
    try:
        yield
    except (ValueError, TypeError, KeyError, IndexError) as error:
        raise SvgExportProjectionError(page_index, error) from error


_READBACK_EXCEPTION_TYPES = frozenset({'ValueError', 'TypeError', 'KeyError', 'IndexError'})
_READBACK_REASON_CODES = frozenset({
    'svg_source_pptx_axis_title_owner_mismatch',
    'svg_source_pptx_category_binding_mismatch',
    'svg_source_pptx_category_owner_ambiguous',
    'svg_source_pptx_category_style_mismatch',
    'svg_source_pptx_category_title_owner_mismatch',
    'svg_source_pptx_chart_axis_mismatch',
    'svg_source_pptx_chart_binding_metadata_invalid',
    'svg_source_pptx_chart_binding_metadata_mismatch',
    'svg_source_pptx_chart_binding_metadata_missing',
    'svg_source_pptx_chart_binding_mismatch',
    'svg_source_pptx_chart_canvas_invalid',
    'svg_source_pptx_chart_data_label_policy_mismatch',
    'svg_source_pptx_chart_data_mismatch',
    'svg_source_pptx_chart_dynamic_reference_missing',
    'svg_source_pptx_chart_geometry_mismatch',
    'svg_source_pptx_chart_legend_mismatch',
    'svg_source_pptx_chart_owner_invalid',
    'svg_source_pptx_chart_plot_ambiguous',
    'svg_source_pptx_chart_projection_mismatch',
    'svg_source_pptx_chart_readback_invalid',
    'svg_source_pptx_chart_retained_text_mismatch',
    'svg_source_pptx_chart_series_count_mismatch',
    'svg_source_pptx_chart_source_geometry_missing',
    'svg_source_pptx_chart_source_style_mismatch',
    'svg_source_pptx_chart_source_text_invalid',
    'svg_source_pptx_chart_title_mismatch',
    'svg_source_pptx_chart_title_owner_mismatch',
    'svg_source_pptx_chart_type_mismatch',
    'svg_source_pptx_chart_workbook_mismatch',
    'svg_source_pptx_chart_workbook_missing',
    'svg_source_pptx_chart_xml_invalid',
    'svg_source_pptx_data_label_count_mismatch',
    'svg_source_pptx_data_label_coverage_invalid',
    'svg_source_pptx_data_label_format_mismatch',
    'svg_source_pptx_data_label_index_invalid',
    'svg_source_pptx_data_label_missing',
    'svg_source_pptx_data_label_owner_ambiguous',
    'svg_source_pptx_data_label_static_or_hidden',
    'svg_source_pptx_fragment_canvas_invalid',
    'svg_source_pptx_fragment_claim_duplicate',
    'svg_source_pptx_fragment_claim_incomplete',
    'svg_source_pptx_fragment_native_conflict',
    'svg_source_pptx_fragment_readback_mismatch',
    'svg_source_pptx_fragment_shape_ambiguous',
    'svg_source_pptx_fragment_source_duplicate',
    'svg_source_pptx_fragment_source_id_duplicate',
    'svg_source_pptx_fragment_source_missing',
    'svg_source_pptx_image_expectation_mismatch',
    'svg_source_pptx_image_readback_mismatch',
    'svg_source_pptx_legend_binding_mismatch',
    'svg_source_pptx_legend_style_mismatch',
    'svg_source_pptx_overlay_identity_mismatch',
    'svg_source_pptx_overlay_readback_mismatch',
    'svg_source_pptx_overlay_role_invalid',
    'svg_source_pptx_placeholder_claims_source',
    'svg_source_pptx_readback_input_invalid',
    'svg_source_pptx_table_binding_mismatch',
    'svg_source_pptx_table_cell_mismatch',
    'svg_source_pptx_table_geometry_mismatch',
    'svg_source_pptx_table_structure_mismatch',
    'svg_source_pptx_text_line_mismatch',
    'svg_source_pptx_text_readback_mismatch',
    'svg_source_pptx_value_binding_mismatch',
})
_READBACK_MODULE = re.compile(
    r'(?:workers\.public_svg_[a-z0-9_]+|services\.(?:svg_[a-z0-9_]+|source_content\.[a-z0-9_]+|generation_core\.[a-z0-9_.]+)|utils\.[a-z0-9_.]+|pptx\.[a-z0-9_.]+|svg_to_pptx\.[a-z0-9_.]+)'
)
_READBACK_FUNCTION = re.compile(r'(?:[A-Za-z_][A-Za-z0-9_]{0,127}|<(?:module|lambda|listcomp|dictcomp|setcomp|genexpr)>)')


def readback_failure_detail(value: object) -> dict:
    if not isinstance(value, Mapping) or set(value) != {'page_index', 'exception_type', 'source_reason_code', 'code_frames'}:
        raise ValueError('svg_export_readback_failure_detail_invalid')
    page = value['page_index']
    if page is not None and (type(page) is not int or not 0 <= page < 2 ** 31):
        raise ValueError('svg_export_readback_failure_detail_invalid')
    if not isinstance(value['exception_type'], str) or value['exception_type'] not in _READBACK_EXCEPTION_TYPES | {'Exception'}:
        raise ValueError('svg_export_readback_failure_detail_invalid')
    reason = value['source_reason_code']
    if reason is not None and (not isinstance(reason, str) or reason not in _READBACK_REASON_CODES):
        raise ValueError('svg_export_readback_failure_detail_invalid')
    frames = value['code_frames']
    if not isinstance(frames, list) or len(frames) > 3:
        raise ValueError('svg_export_readback_failure_detail_invalid')
    clean_frames = []
    for frame in frames:
        if not isinstance(frame, Mapping) or set(frame) != {'module', 'function', 'line'}:
            raise ValueError('svg_export_readback_failure_detail_invalid')
        if not isinstance(frame['module'], str) or not _READBACK_MODULE.fullmatch(frame['module']):
            raise ValueError('svg_export_readback_failure_detail_invalid')
        if not isinstance(frame['function'], str) or not _READBACK_FUNCTION.fullmatch(frame['function']):
            raise ValueError('svg_export_readback_failure_detail_invalid')
        if type(frame['line']) is not int or not 0 < frame['line'] < 2 ** 31:
            raise ValueError('svg_export_readback_failure_detail_invalid')
        clean_frames.append(dict(frame))
    result = {'page_index': page, 'exception_type': value['exception_type'], 'source_reason_code': reason, 'code_frames': clean_frames}
    if len(json.dumps(result).encode('utf-8')) > 2048:
        raise ValueError('svg_export_readback_failure_detail_invalid')
    return result


def _readback_page_index(frame) -> int | None:
    if frame.f_globals.get('__name__') != 'workers.public_svg_pptx_readback' or frame.f_code.co_name != 'source_preservation_readback':
        return None
    values = frame.f_locals
    index, receipts = values.get('index'), values.get('receipts')
    pages = values.get('pages')
    if type(index) is not int or not isinstance(receipts, (list, tuple)) or not 0 <= index < len(receipts):
        return None
    if not isinstance(pages, list) or len(pages) != index:
        return None
    try:
        slides = values['deck'].slides
        if len(slides) != len(receipts) or slides[index] is not values.get('slide') or receipts[index] is not values.get('receipt'):
            return None
    except (AttributeError, TypeError, KeyError, IndexError, ValueError):
        return None
    return index


class SvgExportReadbackError(PublicWorkerExecutionError):
    def __init__(self, error: BaseException):
        super().__init__('svg_source_export_readback_invalid')
        exception_type = type(error).__name__
        candidate = getattr(error, 'code', None)
        if candidate is None and isinstance(error, ValueError) and len(error.args) == 1:
            candidate = error.args[0]
        frames = []
        page_indices = set()
        cursor = error.__traceback__
        while cursor is not None:
            page_index = _readback_page_index(cursor.tb_frame)
            if page_index is not None:
                page_indices.add(page_index)
            module = cursor.tb_frame.f_globals.get('__name__')
            function = cursor.tb_frame.f_code.co_name
            if isinstance(module, str) and _READBACK_MODULE.fullmatch(module) and _READBACK_FUNCTION.fullmatch(function):
                frames.append({'module': module, 'function': function, 'line': cursor.tb_lineno})
            cursor = cursor.tb_next
        self.detail = readback_failure_detail({
            'page_index': next(iter(page_indices)) if len(page_indices) == 1 else None,
            'exception_type': exception_type if exception_type in _READBACK_EXCEPTION_TYPES else 'Exception',
            'source_reason_code': candidate if isinstance(candidate, str) and candidate in _READBACK_REASON_CODES else None,
            'code_frames': frames[-3:],
        })
