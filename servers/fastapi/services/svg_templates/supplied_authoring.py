"""Validate the immutable authoring policy when reading a saved source deck."""

from utils.hashing import canonical_json_digest, sha256_prefixed

KEY = "supplied_template_authoring"
VERSION = "svg-supplied-template-authoring/v1"
PROFILE_KEY = "supplied_authoring_profile"


def read_policy(snapshot):
    policy = (snapshot or {}).get(KEY)
    if policy is None:
        return None
    binding = snapshot.get("source_template_binding")
    instruction = policy.get("instruction") if isinstance(policy, dict) else None
    if (not isinstance(policy, dict) or policy.get("version") != VERSION
            or not isinstance(instruction, str) or not instruction.strip()
            or policy.get("instruction_digest") != sha256_prefixed(instruction.encode("utf-8"))
            or policy.get("instruction_bytes") != len(instruction.encode("utf-8"))
            or policy.get("digest") != canonical_json_digest({k: v for k, v in policy.items() if k != "digest"})
            or not isinstance(binding, dict) or policy.get("source_template_binding") != binding
            or policy.get("page_evidence_digest") != (snapshot.get("source_template_page_evidence") or {}).get("digest")
            or policy.get("header_owner") != "registered-template-frame"
            or not isinstance(policy.get("request_instruction"), str)
            or policy.get("request_instruction_digest") != sha256_prefixed(policy["request_instruction"].encode("utf-8"))
            or not isinstance(policy.get("frame_id"), str)):
        raise ValueError("svg_supplied_template_policy_invalid")
    from services.svg_templates.generation import template_selection
    selection = template_selection(snapshot)
    profile = (selection or {}).get("style_projection", {}).get(PROFILE_KEY)
    if (selection is None or selection.get("mode") != "template-redesign"
            or binding.get("selectionDigest") != selection["digest"]
            or binding.get("templatePin") != selection["template_pin"]
            or not isinstance(profile, dict) or policy.get("template_profile_digest") != profile.get("digest")
            or profile.get("digest") != canonical_json_digest({k: v for k, v in profile.items() if k != "digest"})
            or policy["instruction"] != profile.get("instruction") or policy.get("governing") != profile.get("governing")):
        raise ValueError("svg_supplied_template_policy_identity_mismatch")
    return policy
