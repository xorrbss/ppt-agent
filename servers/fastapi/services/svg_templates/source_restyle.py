"""Validate a saved registered design against the source document and ordered pages."""


def validate_source_template_export(snapshot, marker, receipts, canvas) -> None:
    from services.svg_templates.generation import template_selection
    from services.document_canvas import canvas_digest

    selection = template_selection(snapshot)
    binding = snapshot.get("source_template_binding")
    if selection is None and binding is None:
        if any((item or {}).get("template_composition") is not None for item in receipts):
            raise ValueError("svg_source_template_binding_mismatch")
        return
    if (not isinstance(binding, dict) or selection is None
            or binding.get("version") != "svg-source-registered-template/v1"
            or binding.get("templatePin") != selection["template_pin"]
            or binding.get("selectionDigest") != selection["digest"]
            or binding.get("manifestDigest") != marker["manifestDigest"]
            or binding.get("canvasDigest") != canvas_digest(canvas)
            or not isinstance(binding.get("pageIds"), list)
            or len(binding["pageIds"]) != marker["pageCount"]
            or len(set(binding["pageIds"])) != marker["pageCount"]):
        raise ValueError("svg_source_template_binding_mismatch")
    from services.svg_templates.supplied_authoring import read_policy
    governing_policy = read_policy(snapshot)
    for index, receipt in enumerate(receipts):
        governing = (receipt or {}).get("source_governing_copy")
        if governing is not None and (governing_policy is None
                or governing_policy["governing"] != "grounded-body"
                or governing.get("policy_digest") != governing_policy["digest"]
                or governing.get("template_profile_digest") != governing_policy["template_profile_digest"]):
            raise ValueError("svg_source_governing_policy_mismatch")
        if receipt is not None and (
                receipt.get("source_page_id") != binding["pageIds"][index]
                or receipt.get("source_digest") != binding.get("sourceDigest")):
            raise ValueError("svg_source_template_binding_mismatch")
