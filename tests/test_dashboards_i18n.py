"""i18n regression for forms in `core/dashboards.py`.

Class-body form fields are evaluated once at module import time — if labels
are wrapped in eager `gettext` (instead of `gettext_lazy`), they "freeze" in
whatever language was active at import time (default `LANGUAGE_CODE = ru-ru`),
and the language selector in the admin header has no effect on them. The
tests below verify that every class-level string (label/help_text/placeholder)
does switch along with the active language — i.e. stays lazy.

No need to instantiate the forms (and we'd rather not — many need `team`/
`teams_qs` and a DB): `base_fields` are the same field objects declared in
the class body.
"""

from __future__ import annotations

import pytest
from django.utils import translation

from core.dashboards import (
    DutyRosterGcalSyncForm,
    DutyRosterImportForm,
    DutyRosterSheetSyncForm,
    IntakePathQuickForm,
    IntakeSchemaImportForm,
    OrphanZoneNewPathForm,
    ZoneAttachExistingPathForm,
    _ZoneOutcomeFormBase,
)

_EXAMPLES_PLACEHOLDER = "e.g. «Question / consultation», «Report a problem»"

# (form, string getter from base_fields/widget, English msgid) — the full
# list of the module's class-level translatable strings (AST audit of `_()`
# calls outside functions); a new form with eager `_()` in the class body
# must be added here too.
CASES = [
    (IntakePathQuickForm, lambda f: f.base_fields["name"].widget.attrs["placeholder"],
     _EXAMPLES_PLACEHOLDER),
    (_ZoneOutcomeFormBase, lambda f: f.base_fields["new_template_text"].label,
     "…or create a new template"),
    (_ZoneOutcomeFormBase, lambda f: f.base_fields["new_template_text"].help_text,
     "Creates a reply template with a key based on the topic name. "
     "Supported variables: {duty_mention}, {channel_link}, {user}."),
    (_ZoneOutcomeFormBase,
     lambda f: f.base_fields["new_template_text"].widget.attrs["placeholder"],
     "e.g. Look here: {channel_link}"),
    (ZoneAttachExistingPathForm, lambda f: f.base_fields["intake_path"].label,
     "Request type"),
    (OrphanZoneNewPathForm, lambda f: f.base_fields["name"].widget.attrs["placeholder"],
     _EXAMPLES_PLACEHOLDER),
    (IntakeSchemaImportForm, lambda f: f.base_fields["team"].label, "Team"),
    (IntakeSchemaImportForm, lambda f: f.base_fields["csv_file"].label, "CSV file"),
    (IntakeSchemaImportForm, lambda f: f.base_fields["pasted_text"].label,
     "Or paste from a spreadsheet"),
    (IntakeSchemaImportForm, lambda f: f.base_fields["pasted_text"].help_text,
     "Tab- or «;»-separated pasted text is detected automatically."),
    (DutyRosterImportForm, lambda f: f.base_fields["team"].label, "Team"),
    (DutyRosterImportForm, lambda f: f.base_fields["csv_file"].label, "CSV file"),
    (DutyRosterImportForm, lambda f: f.base_fields["dry_run"].label,
     "Validate without saving"),
    (DutyRosterGcalSyncForm, lambda f: f.base_fields["team"].label, "Team"),
    (DutyRosterSheetSyncForm, lambda f: f.base_fields["team"].label, "Team"),
]

_IDS = [f"{form.__name__}:{msgid[:30]}" for form, _get, msgid in CASES]


@pytest.mark.parametrize("form_cls, getter, msgid", CASES, ids=_IDS)
def test_form_class_strings_follow_active_language(form_cls, getter, msgid):
    """An EN user sees the English msgid, RU sees the catalog translation.

    Before the fix, strings were frozen in Russian and returned Russian text
    even under `override("en")` (the module is imported with the default ru-ru).
    """
    with translation.override("en"):
        assert str(getter(form_cls)) == msgid
    with translation.override("ru"):
        ru = str(getter(form_cls))
    assert ru != msgid, f"Missing Russian translation for {msgid!r}"


def test_form_label_is_lazy_not_frozen_str():
    """Smoke test against the mechanism itself: the value must be a lazy
    promise, not a `str` frozen in whatever language was active at import time."""
    label = IntakeSchemaImportForm.base_fields["team"].label
    assert type(label) is not str, (
        "The label was translated at import time."
    )
