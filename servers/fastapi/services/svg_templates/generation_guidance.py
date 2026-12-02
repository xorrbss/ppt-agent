"""Request-derived expression guidance; no reference body geometry or facts."""
from __future__ import annotations


# This exact line is frozen in composition_guidance at admission. Older snapshots
# do not gain a new per-page prompt payload when retried or edited.
CONTENT_COMPOSITION_GUIDANCE = (
    "Plan meaning before geometry. template_content_composition offers conditional expression"
    " candidates inferred from this request's content, not a layout or a requirement to use them."
    " Choose the expression that makes the page's actual relationships easiest to understand."
)

FREE_BODY_COMPOSITION_GUIDANCE = (
    CONTENT_COMPOSITION_GUIDANCE,
    "Choose components by meaning within each section: aligned rows or a table for shared attributes;"
    " steps for an explicit sequence; connected groups for stated hierarchy or dependencies; a chart"
    " only for comparable supplied data; grouped text for explanations. Parallel points may use rows,"
    " columns or compact cards. Do not default every section to equal cards or force different"
    " expressions just for variety. Reuse the template's component appearance for the chosen expression.",
    "Build a clear hierarchy from the supplied key message, meaningful section headings, supporting"
    " explanations and labels. Emphasize the main relationship through alignment, proximity, contrast"
    " and relative area. Connectors, arrows and enclosure must express relationships actually stated"
    " in the content. Do not repeat a title already supplied by the fixed header.",
    "Preserve supplied explanations, qualifications, labels and figures instead of reducing a detailed"
    " page to isolated keywords. Allocate space according to information load: give a substantial"
    " explanation or comparison more room than a short label. Use the template's typography hierarchy"
    " and readable body sizes; reflow and regroup dense content before considering smaller type, and"
    " never cross the required font floor. Source page counts, positions and density are not targets.",
    "Balance whitespace across the whole body and inside components. Size components to their content"
    " and padding, then arrange related groups into a coherent reading path. For brief content, use a"
    " compact intentional composition; for detailed content, retain its supporting detail and use the"
    " available body area. Avoid oversized empty cards, scattered fragments and page-dominating numbers."
    " Never invent metrics, comparisons, stages, causes or explanatory claims to fill space.",
)


_EXPRESSION_CANDIDATES = {
    "table": (
        "Compared attributes: use aligned comparison rows or a table when the supplied items share"
        " attributes. Keep supplied labels and values; do not create missing cells or comparisons."
    ),
    "chart": (
        "Possible data series: use a chart only when the content supplies comparable measures and"
        " labels, periods or categories. Numbers alone do not establish a series; unrelated values"
        " belong beside their own explanations. Do not invent axes, baselines, trends or totals."
    ),
    "kpi": (
        "Stated results or targets: use compact figure-and-explanation pairs with the supplied units"
        " and qualifications. Do not turn an ordinary number into a target, result or performance claim."
    ),
    "flow": (
        "Possible sequence: use steps or a timeline only if the text actually states order, stages"
        " or dates. Numbered enumeration alone is not a process; use grouped rows for unordered points."
    ),
    "hierarchy": (
        "Possible hierarchy: use layers or connected groups only for explicitly stated containment,"
        " reporting or dependency relationships. Otherwise use labeled groups without invented links."
    ),
    "cards": (
        "Parallel points or sections: choose grouped lists, aligned rows, columns or content-sized"
        " cards. Bullets and headings do not require cards, equal areas or one box per bullet; choose"
        " each section's expression from its meaning and amount of supporting explanation."
    ),
    "list": (
        "Explanation: use a readable heading/detail hierarchy and group related points by meaning."
        " A meaningful comparison or relationship stated in prose may use a visual expression even"
        " without a detected structural signal; do not fabricate one from unrelated sentences."
    ),
}


def content_expression_facts(content: str) -> dict:
    """Bounded hints from the existing selector, explicitly weaker than page facts.

    Its cheap structural signals also choose style exemplars. Treat them as
    possibilities: bullets are not cards, enumeration is not process evidence,
    and numeric matches do not prove comparable data. No source text is emitted.
    """
    from services.svg_templates.body_composition import content_kinds

    kinds, _sections = content_kinds(content)
    return {
        "selection_basis": "Request content signals only; confirm meaning against the supplied text.",
        "candidate_expressions": [_EXPRESSION_CANDIDATES[kind] for kind in kinds],
    }
