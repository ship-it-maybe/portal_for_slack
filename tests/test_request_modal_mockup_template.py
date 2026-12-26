"""Tech-debt regression: `_request_modal_mockup.html`'s `show_zone_block` condition.

`{% if show_zone_block|default:True %}` rendered the zone block even when
the caller explicitly passed `show_zone_block=False` — the Django `default`
filter substitutes its value for ANY falsy value (`None`, `""`, `0`,
`False`), i.e. `False|default:True` == `True`. The only real caller that
passes `False` explicitly is `_intake_tree_preview_tab.html` (line ~95, a
trimmed preview of a direct path with no zone selection, showing
`selected_path_name` instead).

Evidence: core/templates/admin/analytics/_request_modal_mockup.html,
core/templates/admin/analytics/_intake_tree_preview_tab.html (three call
sites: show_zone_block=False / True / not passed).
"""

from __future__ import annotations

from django.template.loader import render_to_string
from django.utils import translation

_TEMPLATE = "admin/analytics/_request_modal_mockup.html"
_ZONE_BLOCK_MARKER = "Choose the question domain"
_PATH_BLOCK_MARKER = "Request type"


def _render(context: dict) -> str:
    # RU is the only installed catalog (core/locale/ru), and the project's
    # LANGUAGE_CODE = ru-ru — without override("en") the markers below
    # (msgids) wouldn't match the translated output.
    with translation.override("en"):
        return render_to_string(_TEMPLATE, context)


def test_show_zone_block_false_hides_zone_block_and_shows_path_name():
    html = _render({"show_zone_block": False, "selected_path_name": "Учёт"})
    assert _ZONE_BLOCK_MARKER not in html
    assert _PATH_BLOCK_MARKER in html
    assert "Учёт" in html


def test_show_zone_block_false_without_path_name_shows_neither_block():
    html = _render({"show_zone_block": False})
    assert _ZONE_BLOCK_MARKER not in html
    assert _PATH_BLOCK_MARKER not in html


def test_show_zone_block_true_shows_zone_block():
    html = _render({"show_zone_block": True, "zones": []})
    assert _ZONE_BLOCK_MARKER in html


def test_show_zone_block_omitted_defaults_to_shown():
    """The third caller (`_intake_tree_preview_tab.html`, the no-JS static
    fallback) doesn't pass show_zone_block at all — the contract is still
    "True by default" as long as there's no explicit False."""
    html = _render({"zones": []})
    assert _ZONE_BLOCK_MARKER in html
