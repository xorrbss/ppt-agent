"""Admit and seed registered source restyles before the upload outline step."""
from fastapi import HTTPException
from pydantic import ValidationError

from models.generate_presentation_request import GeneratePresentationRequest
from models.document_canvas import DocumentCanvasMetadata
from services.source_content.errors import SourceContentError
from services.source_content.pipeline import admit_source_content_request, prepare_source_content_svg_reflow
from services.svg_templates.generation import prepare_template_request
from utils.owner_context import get_current_owner_id, get_current_tenant_id


async def admit_source_template_create(session, *, source_mode, manifest_pin, content_policy,
                                      template_pin, template_mode, frame_map, canvas,
                                      reference_snapshot_ids, instructions, web_search):
    if source_mode is None:
        if manifest_pin is not None or content_policy is not None:
            raise HTTPException(422, "source_content_mode_required")
        return None
    if template_pin is None:
        return None  # The existing standalone source flow admits at async generation.
    try:
        canvas = DocumentCanvasMetadata.model_validate(canvas)
        request = GeneratePresentationRequest(
            content="Preserve the immutable source document.", strategy="svg", template="authored", source_mode=source_mode,
            source_content_manifest_pin=manifest_pin, content_policy=content_policy,
            svg_template_pin=template_pin, svg_template_mode=template_mode,
            svg_template_frame_map=frame_map,
            svg_canvas={"width_emu": canvas.physical_size.width_emu,
                        "height_emu": canvas.physical_size.height_emu},
            reference_snapshot_ids=reference_snapshot_ids or [],
            instructions=instructions, web_search=web_search, export_as="pptx",
        )
        await admit_source_content_request(request, sql_session=session,
            owner_id=get_current_owner_id(), tenant_id=get_current_tenant_id())
        await prepare_template_request(request, session)
        prepare_source_content_svg_reflow(request)
        from services.svg_templates.source_restyle import source_template_binding
        source_template_binding(request)
    except ValidationError as error:
        raise HTTPException(422, error.errors(include_url=False, include_context=False)) from error
    except SourceContentError as error:
        raise HTTPException(error.status_code, error.code) from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return request
