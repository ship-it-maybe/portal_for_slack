"""Task-oriented admin navigation and shared model breadcrumb labels.

Custom task pages replace raw team/access forms in the main directory;
advanced Django forms remain available through their canonical URLs.
Requests are an operational destination, while technical logs and global
settings are superuser destinations. The menu never grants permissions:
model entries use Django's permission-filtered list and custom views enforce
their role and team scope themselves.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from django.http import HttpRequest, QueryDict
from django.urls import reverse
from django.utils.translation import gettext_lazy as _


def positive_id(value: Any) -> int | None:
    """Parse an admin object ID before filtering, even for a stale or malformed link."""
    raw = str(value)
    if not (raw.isascii() and raw.isdecimal() and len(raw) <= 19):
        return None
    number = int(raw)
    return number if 0 < number < 2**63 else None


def navigation_team_id(request: HttpRequest) -> int | None:
    """One scoped selection per request, never a session-wide team shared by tabs."""
    from core.services.analytics import scoped_teams

    if hasattr(request, "_navigation_team_id"):
        return getattr(request, "_navigation_team_id")
    match = request.resolver_match
    query = request.GET
    raw = query.get("team") or query.get("team__id__exact") or query.get("tree_team")
    if not raw and match:
        raw = match.kwargs.get("team_id")
        if match.url_name == "core_team_change":
            raw = match.kwargs.get("object_id")
        elif match.url_name == "core_request_change":
            raw = QueryDict(query.get("_changelist_filters", "")).get("team__id__exact")
    key = positive_id(raw)
    if key and not scoped_teams(request.user).filter(pk=key).exists():
        key = None
    setattr(request, "_navigation_team_id", key)
    return key


class MenuEntry(NamedTuple):
    kind: str  # "model" | "url"
    key: str
    label: Any
    model_object_name: str | None = None


class MenuChapter(NamedTuple):
    label: Any | None
    entries: tuple[MenuEntry, ...]
    # Hide the whole chapter, even if individual model permissions exist.
    superuser_only: bool = False


MENU_CHAPTERS: tuple[MenuChapter, ...] = (
    MenuChapter(None, (MenuEntry("model", "Request", _("Requests")),)),
    MenuChapter(None, (MenuEntry("url", "duty_page", _("Duty schedule")),)),
    MenuChapter(None, (MenuEntry("url", "teams", _("Teams"), "Team"),)),
    MenuChapter(None, (MenuEntry("url", "intake_tree", _("Request routing")),)),
    MenuChapter(
        _("Analytics"),
        (
            MenuEntry("url", "analytics_team_load", _("Team load")),
            MenuEntry("url", "analytics_member_load", _("Member load")),
        ),
    ),
    MenuChapter(
        _("Settings"),
        (
            MenuEntry("url", "team_access", _("Team access"), "TeamMembership"),
            MenuEntry("model", "BotSettings", _("General bot settings")),
        ),
        superuser_only=True,
    ),
    MenuChapter(
        _("Diagnostics and logs"),
        (
            MenuEntry("model", "MirrorEvent", _("Mirror")),
            MenuEntry("model", "ProcessedEvent", _("Events")),
            MenuEntry("url", "core_intakeoutcomelog_changelist", _("Instant replies (no request)"), "IntakeOutcomeLog"),
        ),
        superuser_only=True,
    ),
)

# These have a task page or live in its advanced editing fallback. Never
# append them to "Other", even when Django grants their model permissions.
_TASK_PAGE_MODELS = {"Team", "TeamMembership", "TeamGroupMembership", "TeamAdmin"}


def _build_chapter_label_by_model() -> dict[str, Any]:
    result: dict[str, Any] = {}
    for chapter in MENU_CHAPTERS:
        for entry in chapter.entries:
            if entry.kind == "model":
                result[entry.key] = chapter.label or entry.label
            elif entry.model_object_name is not None:
                result[entry.model_object_name] = chapter.label or entry.label
    return result


_CHAPTER_LABEL_BY_MODEL: dict[str, Any] = _build_chapter_label_by_model()


def chapter_label_for_model(object_name: str) -> Any:
    return _CHAPTER_LABEL_BY_MODEL.get(object_name, _("Other"))


def chapter_url(entry_key: str) -> str:
    return reverse(f"admin:{entry_key}")


def build_menu_models(existing_models: list[dict[str, Any]], is_superuser: bool = True) -> list[dict[str, Any]]:
    """Build task navigation from Django's permission-filtered model list.

    Custom view entries enforce their own role/team scope. Raw models covered
    by a task page are suppressed, and technical/system chapters are omitted
    for non-superusers. Unknown future models stay visible under Other.
    """
    by_object_name = {m.get("object_name", ""): m for m in existing_models}
    matched: set[str] = set(_TASK_PAGE_MODELS)
    result: list[dict[str, Any]] = []

    for chapter in MENU_CHAPTERS:
        if chapter.superuser_only and not is_superuser:
            for entry in chapter.entries:
                if entry.kind == "model":
                    matched.add(entry.key)
            continue
        chapter_items: list[dict[str, Any]] = []
        for entry in chapter.entries:
            # Teams replaces a visible ModelAdmin; hidden reports intentionally
            # have no incoming model row and must keep their separate contract.
            if entry.key == "teams" and "Team" not in by_object_name:
                continue
            if entry.kind == "model":
                model = by_object_name.get(entry.key)
                if model is None:
                    continue
                matched.add(entry.key)
                model = dict(model)
                model["name"] = entry.label
                chapter_items.append(model)
            else:
                chapter_items.append(
                    {
                        "name": entry.label,
                        "object_name": f"view-{entry.key}",
                        "admin_url": chapter_url(entry.key),
                        "add_url": None,
                        "view_only": True,
                        "perms": {"view": True},
                    }
                )
        for idx, item in enumerate(chapter_items):
            item["chapter"] = chapter.label
            item["chapter_first"] = idx == 0
        result.extend(chapter_items)

    leftovers = [m for m in existing_models if m.get("object_name", "") not in matched]
    for idx, model in enumerate(leftovers):
        item = dict(model)
        item["chapter"] = _("Other")
        item["chapter_first"] = idx == 0
        result.append(item)

    return result
