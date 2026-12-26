"""Template helpers for admin navigation and table cells."""

import re

from django import template
from django.utils.safestring import mark_safe

from core.admin_order import chapter_label_for_model

register = template.Library()


@register.simple_tag
def scb_request_discussions(model_admin, obj):
    """Keep request cards and the detail form on the same permalink rendering."""
    return {
        "source": model_admin.source_discussion(obj),
        "internal": model_admin.internal_discussion(obj),
        "solution": model_admin.solution_link(obj) if obj.resolution_ts else "",
    }


@register.filter
def chapter_label(object_name):
    return chapter_label_for_model(object_name)

_OUTER_CELL = re.compile(
    r"^\s*<(td|th)\b[^>]*>(?P<inner>.*)</\1>\s*$", re.IGNORECASE | re.DOTALL
)


@register.filter
def scb_zip_cells(result, headers):
    pairs = []
    seen_link = False
    for header, cell in zip(headers, result):
        text = (header or {}).get("text") if hasattr(header, "get") else None
        class_attrib = ""
        if hasattr(header, "get"):
            class_attrib = str(header.get("class_attrib") or "")
        is_checkbox = "action-checkbox" in class_attrib or "action_checkbox" in class_attrib
        cell_str = str(cell)
        m = _OUTER_CELL.match(cell_str)
        inner = mark_safe(m.group("inner")) if m else mark_safe(cell_str)
        is_link = False
        if not is_checkbox and not seen_link and "<a " in cell_str and "<th" in cell_str:
            is_link = True
            seen_link = True
        pairs.append(
            {
                "header": text,
                "cell": cell,
                "inner": inner,
                "is_checkbox": is_checkbox,
                "is_link": is_link,
            }
        )
    return pairs
