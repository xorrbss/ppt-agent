"""Trusted SVG authoring selection and immutable snapshot agreement."""

from collections.abc import Mapping
from typing import Literal, TypedDict

from utils.hashing import canonical_json_digest

INTERNAL_SVG_AUTHORING_PROFILE_KEY = "_internal_svg_authoring_profile"


class SvgAuthoringProfile(TypedDict):
    id: Literal["art-direction-v1"]
    version: Literal[1, 2, 3, 4, 5, 6, 7, 8, 9, 10]


ART_DIRECTION_PROFILE: SvgAuthoringProfile = {"id": "art-direction-v1", "version": 1}
ART_DIRECTION_PROFILE_V2: SvgAuthoringProfile = {"id": "art-direction-v1", "version": 2}
ART_DIRECTION_PROFILE_V3: SvgAuthoringProfile = {"id": "art-direction-v1", "version": 3}
ART_DIRECTION_PROFILE_V4: SvgAuthoringProfile = {"id": "art-direction-v1", "version": 4}
ART_DIRECTION_PROFILE_V5: SvgAuthoringProfile = {"id": "art-direction-v1", "version": 5}
ART_DIRECTION_PROFILE_V6: SvgAuthoringProfile = {"id": "art-direction-v1", "version": 6}
ART_DIRECTION_PROFILE_V7: SvgAuthoringProfile = {"id": "art-direction-v1", "version": 7}
ART_DIRECTION_PROFILE_V8: SvgAuthoringProfile = {"id": "art-direction-v1", "version": 8}
# Revision nine keeps revision eight's rules, gates and receipts. It changes only the
# author request layout -- a deck-stable system block (rules and design JSON; a
# prompt-cache breakpoint on Anthropic) with the per-call correction and visual-intent
# rules in the user message -- and drops operational plans from the design JSON.
ART_DIRECTION_PROFILE_V9: SvgAuthoringProfile = {"id": "art-direction-v1", "version": 9}
# Revision ten keeps revision nine's gates, receipts and cacheable request layout. It
# replaces the author rules of a new-copy free svg page with one layered rule text
# (``authoring/author_rules_v10.py``, plan item S3, with the S7 stacked chart rule) and
# sends benchmark-specific blocks only with a page whose source carries their signal.
# Source-preserving and template pages keep revision nine's rule text.
ART_DIRECTION_PROFILE_V10: SvgAuthoringProfile = {"id": "art-direction-v1", "version": 10}
#: The revision a fresh svg admission freezes unless the internal measurement knob
#: ``SVG_AUTHORING_PROFILE_REVISION`` selects another (``admission_default_profile``).
CURRENT_ART_DIRECTION_PROFILE = ART_DIRECTION_PROFILE_V9
#: Revisions a fresh admission may freeze through that knob.
_ADMISSION_REVISIONS = {9: ART_DIRECTION_PROFILE_V9, 10: ART_DIRECTION_PROFILE_V10}
#: Revisions that behave as revision eight everywhere outside the author request layout.
_REVISION_EIGHT_BEHAVIOUR = frozenset({8, 9, 10})

QUALITY_RECOVERY_POLICY = {"id": "svg-quality-first", "version": 1}
QUALITY_RECOVERY_POLICY_V2 = {"id": "svg-quality-first", "version": 2}
REVIEW_CONTRACT_VERSION = "svg-axis-review/v2"
#: Local review groups hold at most this many pages; a larger deck adds one
#: global flow call after its local groups.
REVIEW_GROUP_SIZE = 5
#: ``svg-quality-recovery-plan/v5``: a deck of at most this many pages gets one
#: full review per round instead of local groups plus a serial global call. The
#: full scope reviews every page and the deck flow in one call; its schema and
#: prompt are page-count agnostic, and the saved quality review already sends
#: whole decks through it (``services/svg_quality_recovery_review.py``).
FULL_REVIEW_PAGE_LIMIT = 8


def _read_only_review_plan(slide_count: int, *, full_review_page_limit: int = REVIEW_GROUP_SIZE,
                           single_page_rounds: int = 1) -> dict:
    rounds = single_page_rounds if slide_count == 1 else 2
    groups = (1 if slide_count <= full_review_page_limit
              else (slide_count + REVIEW_GROUP_SIZE - 1) // REVIEW_GROUP_SIZE + 1)
    calls = rounds * groups * 2
    plan = dict(schema="svg-quality-recovery-plan/v3", review_round_limit=rounds,
                page_attempt_limit=3, slide_count=slide_count, review_group_size=REVIEW_GROUP_SIZE,
                review_call_limit=calls, review_retry_limit=1)
    if slide_count > 1:
        from services.svg_final_selected_continuation import NAMESPACE
        local_groups = (slide_count + REVIEW_GROUP_SIZE - 1) // REVIEW_GROUP_SIZE
        control = dict(schema="svg-final-selected-review-control/v2", namespace=NAMESPACE,
                       page_count=slide_count, local_group_size=5, local_group_limit=local_groups,
                       global_format_retry_limit=0, review_call_limit=(local_groups + 1) * 2,
                       physical_offset=calls, run_limit=1, review_retry_limit=1)
        plan["final_selected_review_control"] = {
            **control, "digest": canonical_json_digest(control, allow_nan=True)}
    return plan


def review_physical_ordinal(ordinal: int, *, phase_group_limit: int, review_retry_limit=0,
                            review_attempt=0, phase=0, physical_offset=0) -> int:
    """Map a logical review and its read attempt to one reserved physical slot."""
    attempts = review_retry_limit + 1
    if (type(ordinal) is not int or not 0 <= ordinal < phase_group_limit // attempts
            or type(review_attempt) is not int or not 0 <= review_attempt < attempts):
        raise ValueError("svg_quality_recovery_review_limit")
    return physical_offset + phase * phase_group_limit + ordinal * attempts + review_attempt


def _axis_review_plan(slide_count: int) -> dict:
    return {**_read_only_review_plan(slide_count), "schema": "svg-quality-recovery-plan/v4",
            "review_contract_version": REVIEW_CONTRACT_VERSION}


def _full_review_plan_v5(slide_count: int) -> dict:
    """v4 with one full review per round for decks of at most ``FULL_REVIEW_PAGE_LIMIT`` pages.

    A one-page deck keeps a single review round, which ``recover_deck`` cannot
    follow with a repair (it has no second round to check the repair); stored v5
    operations keep that shape.
    """
    return {**_read_only_review_plan(slide_count, full_review_page_limit=FULL_REVIEW_PAGE_LIMIT),
            "schema": "svg-quality-recovery-plan/v5", "review_contract_version": REVIEW_CONTRACT_VERSION,
            "full_review_page_limit": FULL_REVIEW_PAGE_LIMIT}


def _full_review_plan(slide_count: int) -> dict:
    """v5 whose review round limit is two for every page count, a one-page deck included.

    A reviewed defect on a single page is repaired and re-reviewed like a defect on
    a page of a larger deck. Fresh admissions sealed it until v7 (``_objective_rewrite_plan``).
    """
    return {**_read_only_review_plan(slide_count, full_review_page_limit=FULL_REVIEW_PAGE_LIMIT,
                                     single_page_rounds=2),
            "schema": "svg-quality-recovery-plan/v6", "review_contract_version": REVIEW_CONTRACT_VERSION,
            "full_review_page_limit": FULL_REVIEW_PAGE_LIMIT}


#: ``rewrite_trigger`` of a v7 plan: the first review buys a page rewrite only for
#: an objective defect (``quality.quality_recovery_decisions``).
OBJECTIVE_REWRITE_TRIGGER = "objective-defect/v1"


def _objective_rewrite_plan(slide_count: int) -> dict:
    """v6 whose page rewrites are bought only for objective review defects.

    A page the first review failed only on taste axes (density, hierarchy, brand,
    deck flow) keeps its verdict as advisory evidence and is neither rewritten nor
    reviewed again for it. Budgets and review shape are v6's. Fresh admissions sealed
    it until v8 (``_global_projection_plan``); stored v3-v6 plans keep rewriting every
    failed axis.
    """
    return {**_full_review_plan(slide_count), "schema": "svg-quality-recovery-plan/v7",
            "rewrite_trigger": OBJECTIVE_REWRITE_TRIGGER}


#: ``global_wire_projection`` of a v8 plan: the GLOBAL deck-flow review carries each
#: source unit in the LOCAL review projection and drops the per-page render contracts,
#: authoring guidance and digests (``quality/source_review_projection``).
GLOBAL_WIRE_PROJECTION = "source-relations/v4"


def _global_projection_plan(slide_count: int) -> dict:
    """v7 whose GLOBAL review request carries the review projection of each source page.

    Only the GLOBAL request text changes; budgets, review shape, rewrite trigger,
    local reviews and every gate are v7's. A fresh admission seals this plan, and a
    stored v3-v7 plan keeps the ``source-relations/v3`` transport byte for byte.
    """
    return {**_objective_rewrite_plan(slide_count), "schema": "svg-quality-recovery-plan/v8",
            "global_wire_projection": GLOBAL_WIRE_PROJECTION}


def _post_generation_review_plan(slide_count: int) -> dict:
    """v8 without the in-generation vision review (``SVG_IN_GENERATION_REVIEW=opt_in``).

    The deck buys no review call, no review-driven page rewrite and no final
    selected review: ``recover_deck`` publishes it with the review recorded as
    unavailable, and the owner's saved quality review (``quality.review``) can
    review it later under its generating job. Everything outside the review --
    source-grounded author inputs, the numeric-claim check, validated adaptation
    and rescue (``page_attempt_limit``), composition observation -- is v8's, and
    the saved review reads v8's review contract and wire projection.
    """
    plan = {**_global_projection_plan(slide_count), "schema": "svg-quality-recovery-plan/v9",
            "in_generation_review": False, "review_round_limit": 0, "review_call_limit": 0}
    plan.pop("final_selected_review_control", None)
    return plan


#: Each sealed retry-plan schema and the builder its stored bytes must equal.
_RETRY_PLAN_BUILDERS = {
    "svg-quality-recovery-plan/v3": _read_only_review_plan,
    "svg-quality-recovery-plan/v4": _axis_review_plan,
    "svg-quality-recovery-plan/v5": _full_review_plan_v5,
    "svg-quality-recovery-plan/v6": _full_review_plan,
    "svg-quality-recovery-plan/v7": _objective_rewrite_plan,
    "svg-quality-recovery-plan/v8": _global_projection_plan,
    "svg-quality-recovery-plan/v9": _post_generation_review_plan,
}


def in_generation_review_admitted(snapshot: Mapping | None) -> bool:
    """Whether the deck's frozen plan admits an in-generation vision review.

    False for anything claiming to be a v9 plan, before (and whether or not)
    its bytes verify, so the answer fails closed; every stored v1-v8 plan, and a
    deck without the quality-first policy, keeps what it was admitted with.
    """
    plan = snapshot.get("quality_recovery_plan") if isinstance(snapshot, Mapping) else None
    return not (isinstance(plan, Mapping)
                and (plan.get("schema") == "svg-quality-recovery-plan/v9"
                     or plan.get("in_generation_review") is False))


def _user_requested_in_generation_review(request: object) -> bool:
    """The request's own ``vision_qa``, never the flag a source reflow forces internally.

    ``prepare_source_content_authored_reflow`` sets ``vision_qa`` (with
    ``_source_content_authored_reflow``) after admission; a source-content request
    cannot carry the user's flag at all (``source_content_generation_option_conflict``).
    """
    return (getattr(request, "vision_qa", False) is True
            and not getattr(request, "_source_content_authored_reflow", False))


def _fresh_review_plan(request: object, slide_count: int) -> dict:
    from utils.get_env_concurrency import get_svg_in_generation_review_env

    if (get_svg_in_generation_review_env() == "opt_in"
            and not _user_requested_in_generation_review(request)):
        return _post_generation_review_plan(slide_count)
    return _global_projection_plan(slide_count)


def validate_quality_recovery_policy(value: object) -> dict | None:
    if value is None:
        return None
    if (not isinstance(value, Mapping) or set(value) != {"id", "version"}
            or value.get("id") != QUALITY_RECOVERY_POLICY["id"]
            or type(value.get("version")) is not int or value["version"] not in (1, 2)):
        raise ValueError("svg_quality_recovery_policy_invalid")
    return dict(value)


def request_quality_recovery_policy(request: object) -> dict | None:
    return validate_quality_recovery_policy(getattr(request, "_svg_quality_recovery_policy", None))


def read_quality_recovery_policy(snapshot: Mapping | None) -> dict | None:
    if snapshot is None:
        return None
    policy = validate_quality_recovery_policy(snapshot.get("quality_recovery_policy"))
    if policy is not None and (read_authoring_profile(snapshot) or {}).get("version") not in _REVISION_EIGHT_BEHAVIOUR:
        raise ValueError("svg_quality_recovery_profile_invalid")
    return policy


def validate_quality_recovery_agreement(request: object, snapshot: Mapping) -> dict | None:
    frozen = read_quality_recovery_policy(snapshot)
    selected = request_quality_recovery_policy(request)
    if selected is not None and selected != frozen:
        raise ValueError("svg_quality_recovery_policy_conflict")
    request._svg_quality_recovery_policy = frozen
    plan = read_quality_recovery_plan(snapshot) if frozen else None
    selected_plan = getattr(request, "_svg_quality_recovery_plan", None)
    if selected_plan is not None and selected_plan != plan:
        raise ValueError("svg_quality_recovery_plan_conflict")
    request._svg_quality_recovery_plan = plan
    return frozen


def seal_new_quality_recovery_plan(request: object, slide_count: int) -> dict | None:
    """Seal only fresh supported requests; never alter an existing admission."""
    frozen = getattr(request, "_svg_style_snapshot", None)
    if frozen is not None:
        plan = read_quality_recovery_plan(frozen)
        if plan and plan["slide_count"] != slide_count:
            raise ValueError("svg_quality_recovery_plan_conflict")
        return plan
    if (getattr(request, "_svg_authoring_profile_selected", False)
            or request_authoring_profile(request) is not None
            or getattr(request, "_svg_stage_plan", None) is not None
            or getattr(request, "source_mode", None) == "raster_reconstruction"
            or type(slide_count) is not int or slide_count < 1):
        return None
    single_page = slide_count == 1
    policy = request_quality_recovery_policy(request) or dict(QUALITY_RECOVERY_POLICY_V2)
    if policy["version"] == 2:
        plan = _fresh_review_plan(request, slide_count)
        request._svg_quality_recovery_plan = plan
        request._svg_quality_recovery_policy = policy
        return plan
    plan = {"schema": "svg-quality-recovery-plan/v2" if single_page else "svg-quality-recovery-plan/v1",
            "review_round_limit": 1 if single_page else 2,
            "page_attempt_limit": 3, "slide_count": slide_count, "review_group_size": 5,
            "review_call_limit": (1 if single_page else
                2 * (((slide_count + 4) // 5) + 1) if slide_count > 5 else 2)}
    if policy["version"] == 2 and not single_page:
        from services.svg_final_selected_continuation import final_review_control
        physical_offset = plan["review_call_limit"] + (plan["review_round_limit"] if slide_count > 5 else 0)
        plan["final_selected_review_control"] = final_review_control(slide_count, physical_offset=physical_offset)
    request._svg_quality_recovery_plan = plan
    request._svg_quality_recovery_policy = policy
    return plan


def read_quality_recovery_plan(snapshot: Mapping) -> dict | None:
    policy = read_quality_recovery_policy(snapshot)
    if policy is None:
        return None
    plan = snapshot.get("quality_recovery_plan")
    builder = _RETRY_PLAN_BUILDERS.get(plan.get("schema")) if isinstance(plan, Mapping) else None
    if builder is not None:
        count = plan.get("slide_count")
        if (policy["version"] != 2 or type(count) is not int or count < 1
                or canonical_json_digest(plan, allow_nan=True)
                != canonical_json_digest(builder(count), allow_nan=True)):
            raise ValueError("svg_quality_recovery_plan_invalid")
        return dict(plan)
    single_page = (isinstance(plan, Mapping)
                   and plan.get("schema") == "svg-quality-recovery-plan/v2"
                   and type(plan.get("slide_count")) is int and plan["slide_count"] == 1)
    expected_keys = {"schema", "review_round_limit", "page_attempt_limit", "slide_count",
                     "review_group_size", "review_call_limit"}
    if policy["version"] == 2 and not single_page:
        expected_keys.add("final_selected_review_control")
    if (not isinstance(plan, Mapping)
            or set(plan) != expected_keys
            or (not single_page and plan.get("schema") != "svg-quality-recovery-plan/v1")
            or type(plan.get("slide_count")) is not int or plan["slide_count"] < (1 if single_page else 2)
            or type(plan.get("review_round_limit")) is not int
            or plan["review_round_limit"] != (1 if single_page else 2)
            or type(plan.get("page_attempt_limit")) is not int or plan["page_attempt_limit"] not in (2, 3)
            or type(plan.get("review_group_size")) is not int or plan["review_group_size"] != 5
            or type(plan.get("review_call_limit")) is not int
            or plan["review_call_limit"] != (1 if single_page else
                                           2 * (((plan["slide_count"] + 4) // 5) + 1)
                                           if plan["slide_count"] > 5 else 2)
            or plan["review_call_limit"] > plan["slide_count"]):
        raise ValueError("svg_quality_recovery_plan_invalid")
    if policy["version"] == 2 and not single_page:
        from services.svg_final_selected_continuation import verify_review_control
        physical_offset = plan["review_call_limit"] + (plan["review_round_limit"] if plan["slide_count"] > 5 else 0)
        final_control = plan["final_selected_review_control"]
        integer_fields = ("page_count", "local_group_size", "local_group_limit", "global_format_retry_limit",
                          "review_call_limit", "physical_offset", "run_limit")
        if (not isinstance(final_control, Mapping)
                or any(type(final_control.get(key)) is not int for key in integer_fields)):
            raise ValueError("svg_quality_recovery_plan_invalid")
        try:
            verify_review_control(final_control, plan["slide_count"], physical_offset)
        except ValueError as error:
            raise ValueError("svg_quality_recovery_plan_invalid") from error
    return dict(plan)


def has_versioned_review_retries(snapshot: Mapping) -> bool:
    plan = snapshot.get("quality_recovery_plan") or {}
    if plan.get("schema") not in _RETRY_PLAN_BUILDERS:
        return False
    return read_quality_recovery_plan(snapshot).get("review_retry_limit") is not None


def global_format_retry_control(snapshot: Mapping) -> dict | None:
    """Plan extra format slots outside the immutable authored style snapshot."""
    plan = read_quality_recovery_plan(snapshot)
    if (plan is None or plan.get("review_retry_limit") is not None
            or plan["slide_count"] <= plan["review_group_size"]):
        return None
    rounds = plan["review_round_limit"]
    calls = plan["review_call_limit"] + rounds
    if calls > plan["slide_count"] and read_quality_recovery_policy(snapshot)["version"] != 2:
        return None
    return {
        "schema": "svg-global-format-retry/v1",
        "slide_count": plan["slide_count"],
        "source_plan_digest": canonical_json_digest(plan, allow_nan=True),
        "base_review_call_limit": plan["review_call_limit"],
        "review_round_limit": rounds,
        "global_retry_limit": 1,
        "phase_group_limit": plan["review_call_limit"] // rounds + 1,
        "review_call_limit": calls,
    }


def read_quality_recovery_execution_plan(snapshot: Mapping, *, manifest=None) -> dict | None:
    """Read only admission-verified recovery control; absent control stays legacy."""
    if manifest is not None and not isinstance(manifest, Mapping):
        raise ValueError("svg_quality_recovery_execution_plan_invalid")
    plan = read_quality_recovery_plan(snapshot)
    if plan is None:
        if isinstance(manifest, Mapping) and "global_format_retry_control" in manifest:
            raise ValueError("svg_quality_recovery_execution_plan_invalid")
        return None
    result = dict(plan)
    result["global_format_retry_limit"] = 0
    # A v9 plan admits no review round (``_post_generation_review_plan``).
    result["phase_group_limit"] = (plan["review_call_limit"] // plan["review_round_limit"]
                                   if plan["review_round_limit"] else 0)
    if plan.get("review_retry_limit") is not None:
        final_control = plan.get("final_selected_review_control")
        if isinstance(manifest, Mapping):
            if manifest.get("global_format_retry_control") is not None:
                raise ValueError("svg_quality_recovery_execution_plan_invalid")
            if ("final_selected_review_control" in manifest
                    and canonical_json_digest(manifest["final_selected_review_control"], allow_nan=True)
                    != canonical_json_digest(final_control, allow_nan=True)):
                raise ValueError("svg_quality_recovery_execution_plan_invalid")
        if final_control is not None:
            result["final_selected_review"] = dict(final_control)
        return result
    policy = read_quality_recovery_policy(snapshot)
    if policy["version"] == 2:
        from services.svg_final_selected_continuation import verify_review_control
        control = (manifest.get("global_format_retry_control") if isinstance(manifest, Mapping)
                   and "global_format_retry_control" in manifest else global_format_retry_control(snapshot))
        expected = global_format_retry_control(snapshot)
        if canonical_json_digest(control, allow_nan=True) != canonical_json_digest(expected, allow_nan=True):
            raise ValueError("svg_quality_recovery_execution_plan_invalid")
        if control is not None:
            result["review_call_limit"] = control["review_call_limit"]
            result["phase_group_limit"] = control["phase_group_limit"]
            result["global_format_retry_limit"] = control["global_retry_limit"]
        final_control = plan.get("final_selected_review_control")
        if final_control is not None:
            result["final_selected_review"] = verify_review_control(
                final_control, plan["slide_count"], result["review_call_limit"],
            )
            if (isinstance(manifest, Mapping) and manifest.get("final_selected_review_control") is not None
                    and canonical_json_digest(manifest["final_selected_review_control"], allow_nan=True)
                    != canonical_json_digest(final_control, allow_nan=True)):
                raise ValueError("svg_quality_recovery_execution_plan_invalid")
        return result
    if not isinstance(manifest, Mapping) or "global_format_retry_control" not in manifest:
        return result
    control = manifest["global_format_retry_control"]
    expected = global_format_retry_control(snapshot)
    integer_fields = ("slide_count", "base_review_call_limit", "review_round_limit",
                      "global_retry_limit", "phase_group_limit", "review_call_limit")
    if (not isinstance(control, Mapping) or expected is None
            or set(control) != set(expected)
            or any(type(control.get(key)) is not int for key in integer_fields)
            or dict(control) != expected):
        raise ValueError("svg_quality_recovery_execution_plan_invalid")
    result["review_call_limit"] = control["review_call_limit"]
    result["phase_group_limit"] = control["phase_group_limit"]
    result["global_format_retry_limit"] = control["global_retry_limit"]
    if isinstance(manifest, dict) and manifest.get("final_selected_review_control") is not None:
        from services.svg_final_selected_continuation import verify_review_control
        result["final_selected_review"] = verify_review_control(
            manifest["final_selected_review_control"], result["slide_count"],
            result["review_call_limit"],
        )
    return result


def svg_quality_review_admission_budget(request: object, slide_count: int) -> int:
    """Reserve the sealed review plan without changing legacy or global caps."""
    frozen = getattr(request, "_svg_style_snapshot", None)
    if frozen is not None:
        snapshot = frozen
        plan = read_quality_recovery_plan(frozen)
    else:
        plan = getattr(request, "_svg_quality_recovery_plan", None)
        if plan is not None:
            if request_quality_recovery_policy(request) is None:
                raise ValueError("svg_quality_recovery_plan_invalid")
            # Validate the same immutable representation admission will freeze.
            snapshot = {"authoring_profile": dict(request_authoring_profile(request)
                                                  or admission_default_profile()),
                        "quality_recovery_policy": request_quality_recovery_policy(request),
                        "quality_recovery_plan": dict(plan)}
            snapshot["digest"] = canonical_json_digest(snapshot, allow_nan=True)
            plan = read_quality_recovery_plan(snapshot)
    if plan is not None:
        if plan["slide_count"] != slide_count:
            raise ValueError("svg_quality_recovery_plan_conflict")
        if read_quality_recovery_policy(snapshot)["version"] == 2:
            execution = read_quality_recovery_execution_plan(snapshot)
            final_control = execution.get("final_selected_review")
            return execution["review_call_limit"] + (final_control["review_call_limit"] if final_control else 0)
        return plan["review_call_limit"]
    return slide_count if getattr(request, "vision_qa", False) else 0


def validate_authoring_profile(value: object) -> SvgAuthoringProfile | None:
    if value is None or value == "current-v4":
        return None
    if value == "art-direction-v1":
        return dict(ART_DIRECTION_PROFILE)
    if value == "art-direction-v1@2":
        return dict(ART_DIRECTION_PROFILE_V2)
    if value == "art-direction-v1@3":
        return dict(ART_DIRECTION_PROFILE_V3)
    if value == "art-direction-v1@4":
        return dict(ART_DIRECTION_PROFILE_V4)
    if value == "art-direction-v1@5":
        return dict(ART_DIRECTION_PROFILE_V5)
    if value == "art-direction-v1@6":
        return dict(ART_DIRECTION_PROFILE_V6)
    if value == "art-direction-v1@7":
        return dict(ART_DIRECTION_PROFILE_V7)
    if value == "art-direction-v1@8":
        return dict(ART_DIRECTION_PROFILE_V8)
    if value == "art-direction-v1@9":
        return dict(ART_DIRECTION_PROFILE_V9)
    if value == "art-direction-v1@10":
        return dict(ART_DIRECTION_PROFILE_V10)
    if (
        isinstance(value, Mapping)
        and set(value) == {"id", "version"}
        and value.get("id") == ART_DIRECTION_PROFILE["id"]
        and type(value.get("version")) is int
        and value["version"] in {1, 2, 3, 4, 5, 6, 7, 8, 9, 10}
    ):
        return dict({1: ART_DIRECTION_PROFILE, 2: ART_DIRECTION_PROFILE_V2, 3: ART_DIRECTION_PROFILE_V3,
                     4: ART_DIRECTION_PROFILE_V4, 5: ART_DIRECTION_PROFILE_V5, 6: ART_DIRECTION_PROFILE_V6,
                     7: ART_DIRECTION_PROFILE_V7, 8: ART_DIRECTION_PROFILE_V8,
                     9: ART_DIRECTION_PROFILE_V9, 10: ART_DIRECTION_PROFILE_V10}[value["version"]])
    raise ValueError("svg_authoring_profile_invalid")


def select_svg_authoring_profile(request: object, profile_id: str, *, trusted_internal: bool = False) -> None:
    """Admission-only Python interface; callers must establish runner trust."""
    from utils.get_env_canvas_bench import is_canvas_bench_enabled

    profile = validate_authoring_profile(profile_id)
    if profile is not None and not trusted_internal and not is_canvas_bench_enabled():
        raise ValueError("bench_field_disabled")
    request._svg_authoring_profile = profile_id
    request._svg_authoring_profile_selected = True


def request_authoring_profile(request: object) -> SvgAuthoringProfile | None:
    return validate_authoring_profile(getattr(request, "_svg_authoring_profile", None))


def new_svg_admission_profile(request: object) -> dict[str, object] | None:
    profile = request_authoring_profile(request)
    if profile is not None or getattr(request, "_svg_authoring_profile_selected", False):
        return profile
    profile = admission_default_profile()
    request._svg_authoring_profile = profile
    return profile


def admission_default_profile() -> SvgAuthoringProfile:
    """The revision a fresh default admission freezes.

    ``CURRENT_ART_DIRECTION_PROFILE`` unless the internal measurement knob
    ``SVG_AUTHORING_PROFILE_REVISION`` names another admissible revision (paired runs of
    two backends, docs/svg-mode-improvement-plan-20261105.md section 5). Unlike an explicit
    bench selection, the knob keeps every other part of a fresh admission (readability,
    header and review plans); a malformed value refuses the admission.
    """
    from utils.get_env_canvas_bench import get_svg_authoring_profile_revision_env

    revision = get_svg_authoring_profile_revision_env()
    if revision is None:
        return dict(CURRENT_ART_DIRECTION_PROFILE)
    if revision not in _ADMISSION_REVISIONS:
        raise ValueError("svg_authoring_profile_revision_invalid")
    return dict(_ADMISSION_REVISIONS[revision])


def behaviour_profile(profile: SvgAuthoringProfile | None) -> SvgAuthoringProfile | None:
    """The revision whose rules, quality gates and receipts ``profile`` follows.

    Revision nine is revision eight with a cacheable author request layout, and revision
    ten adds layered author rules to that layout, so every check outside the author
    request reads both as revision eight.
    """
    if profile is not None and profile["version"] in _REVISION_EIGHT_BEHAVIOUR:
        return dict(ART_DIRECTION_PROFILE_V8)
    return profile


def uses_cacheable_author_layout(profile: SvgAuthoringProfile | None) -> bool:
    """Whether the author request splits into a deck-stable system block and a per-call part."""
    return profile is not None and profile["version"] in (9, 10)


def uses_layered_author_rules(profile: SvgAuthoringProfile | None) -> bool:
    """Whether a new-copy free svg page gets revision ten's layered author rules."""
    return profile is not None and profile["version"] == 10


def read_authoring_profile(snapshot: Mapping) -> SvgAuthoringProfile | None:
    value = snapshot.get("authoring_profile")
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("svg_authoring_profile_invalid")
    profile = validate_authoring_profile(value)
    expected = canonical_json_digest(
        {key: item for key, item in snapshot.items() if key != "digest"}, allow_nan=True,
    )
    if snapshot.get("digest") != expected:
        raise ValueError("svg_authoring_profile_snapshot_digest_mismatch")
    return profile


def validate_profile_agreement(request: object, snapshot: Mapping) -> SvgAuthoringProfile | None:
    """The frozen snapshot owns replay; explicit new choices cannot replace it."""
    frozen = read_authoring_profile(snapshot)
    selected = getattr(request, "_svg_authoring_profile", None)
    if selected is not None and validate_authoring_profile(selected) != frozen:
        raise ValueError("svg_authoring_profile_conflict")
    if selected is None and frozen is not None:
        request._svg_authoring_profile = frozen
    return frozen
