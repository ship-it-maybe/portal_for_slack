"""The unified "Duty roster" page:
a single source of column names for both duty-table formats (CSV import
`core/services/duty/roster_import.py` and the Sheets sync
`core/services/duty/sheet_sync.py`) — `expected_columns(kind)`. Guarantee:
both the parser validation and any (future) example rendering read from ONE
place, without duplicating the column list — otherwise an example could
silently drift from what the real parser accepts.

A drift-guard test: feeds the REAL parser CSV/Sheets text built ONLY from
`expected_columns(...)` — if the constant ever disagrees with what the
parser actually recognizes, the row fails to parse and the test fails.
"""

from __future__ import annotations

import io
from datetime import date

import pytest

from core.models import DutyMember, DutyRosterEntry, Team
from core.services.duty.roster_import import import_roster_csv
from core.services.duty.sheet_sync import _normalize_headers, expected_columns

pytestmark = pytest.mark.django_db


def _team(trigger="qa"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t"
    )


def test_expected_columns_unknown_kind_raises():
    with pytest.raises(ValueError):
        expected_columns("bogus")


def test_csv_import_columns_are_accepted_by_the_real_parser():
    """The CSV import example is built from `expected_columns("csv")`: date, role,
    and one of slack_user_id/display_name — as actually documented
    (`duty_roster_import.html`) and required by `roster_import._resolve_member`."""
    date_col, role_col, uid_col, _display_col = expected_columns("csv")
    t = _team()
    DutyMember.objects.create(team=t, slack_user_id="U1", display_name="Аня")
    csv_text = f"{date_col},{role_col},{uid_col}\n2026-07-11,default,U1\n"

    report = import_roster_csv(t, io.BytesIO(csv_text.encode("utf-8")), dry_run=False)

    assert report.errors == []
    assert report.created == 1
    assert DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 11)).exists()


def test_sheet_sync_columns_are_recognized_by_the_real_header_normalizer():
    """The Sheets format example is built from `expected_columns("sheet")` — the
    same "Date"/"Role"/"Who" headers that `_normalize_headers` actually recognizes."""
    date_col, role_col, who_col = expected_columns("sheet")

    mapping = _normalize_headers([date_col, role_col, who_col])

    assert mapping == {"date": date_col, "role": role_col, "who": who_col}
