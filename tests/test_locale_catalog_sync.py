"""Check the shipped translations against the message catalog."""

from __future__ import annotations

import ast
import gettext
import re
from pathlib import Path

from django.template.base import Lexer, TokenType
from django.utils.text import unescape_string_literal

LOCALE_DIR = (
    Path(__file__).resolve().parent.parent / "core" / "locale" / "ru" / "LC_MESSAGES"
)
PO_PATH = LOCALE_DIR / "django.po"
MO_PATH = LOCALE_DIR / "django.mo"

_UNESCAPE = {r"\n": "\n", r"\t": "\t", r'\"': '"', "\\\\": "\\"}


def _unescape(s: str) -> str:
    return re.sub(r'\\n|\\t|\\"|\\\\', lambda m: _UNESCAPE[m.group(0)], s)


def _parse_quoted_lines(lines: list[str]) -> str:
    """Join consecutive `"..."` lines (continuations of one value)."""
    parts = []
    for line in lines:
        m = re.match(r'^"(.*)"$', line.strip())
        if m:
            parts.append(_unescape(m.group(1)))
    return "".join(parts)


def _parse_simple_po_entries(text: str) -> dict[str, str]:
    """msgid -> msgstr for non-fuzzy, non-plural, non-empty `.po` entries.

    Returns only the subset for which an exact `.mo` match can be expected
    unambiguously — plural forms (`msgid_plural`) are harder to compare this
    way (different `msgstr[N]` keys), so they're deliberately excluded from
    this check (see the separate test for one specific plural entry below).
    """
    entries: dict[str, str] = {}
    for block in text.split("\n\n"):
        block_lines = [ln for ln in block.splitlines() if ln.strip() != ""]
        if not block_lines:
            continue
        if any(
            ln.startswith("#,") and "fuzzy" in ln for ln in block_lines
        ):
            continue
        if any(ln.startswith("msgid_plural") for ln in block_lines):
            continue
        if any(ln.startswith("msgctxt") for ln in block_lines):
            # The template check below uses composite gettext keys for contextual labels.
            continue

        msgid_start = next(
            (i for i, ln in enumerate(block_lines) if ln.startswith("msgid ")), None
        )
        msgstr_start = next(
            (i for i, ln in enumerate(block_lines) if ln.startswith("msgstr ")), None
        )
        if msgid_start is None or msgstr_start is None:
            continue

        msgid_lines = [block_lines[msgid_start][len("msgid ") :]] + [
            ln for ln in block_lines[msgid_start + 1 : msgstr_start] if ln.startswith('"')
        ]
        msgstr_lines = [block_lines[msgstr_start][len("msgstr ") :]] + [
            ln for ln in block_lines[msgstr_start + 1 :] if ln.startswith('"')
        ]

        msgid = _parse_quoted_lines(msgid_lines)
        msgstr = _parse_quoted_lines(msgstr_lines)
        if msgid and msgstr:  # empty msgid is the catalog header; empty msgstr means untranslated
            entries[msgid] = msgstr
    return entries


def _load_mo_catalog() -> dict[str, str]:
    with MO_PATH.open("rb") as fp:
        catalog = gettext.GNUTranslations(fp)
    return {k: v for k, v in catalog._catalog.items() if isinstance(k, str)}  # type: ignore[attr-defined]


def test_po_and_mo_have_no_stale_translations():
    """Every non-empty non-fuzzy non-plural `.po` entry gives EXACTLY the
    same translation in the compiled `.mo`. A mismatch means `.mo` wasn't
    rebuilt after editing `.po` (or the entry was fuzzy and msgfmt silently
    skipped it)."""
    po_entries = _parse_simple_po_entries(PO_PATH.read_text(encoding="utf-8"))
    mo_catalog = _load_mo_catalog()

    assert po_entries, "Expected a nonempty message catalog."

    stale = []
    missing = []
    for msgid, po_msgstr in po_entries.items():
        if msgid not in mo_catalog:
            missing.append(msgid)
        elif mo_catalog[msgid] != po_msgstr:
            stale.append((msgid, po_msgstr, mo_catalog[msgid]))

    assert not missing, f"Entries missing from the compiled catalog {missing[:10]}"
    assert not stale, f"Stale translations in the compiled catalog {stale[:10]}"


def test_no_fuzzy_entries_remain_in_po():
    """A fuzzy entry isn't just a TODO for the translator: `msgfmt` by
    default doesn't put it into `.mo` at all, so the translation is missing
    entirely (not "stale" but "absent" — Django falls back to msgid, i.e.
    the English text). Zero fuzzy entries is the only safe state for the
    compiled catalog."""
    text = PO_PATH.read_text(encoding="utf-8")
    fuzzy_lines = [ln for ln in text.splitlines() if ln.startswith("#,") and "fuzzy" in ln]
    assert fuzzy_lines == []


def test_claimed_uploading_translation_matches_new_msgid_not_old():
    mo_catalog = _load_mo_catalog()
    assert mo_catalog.get("Claimed, uploading") == "Захвачен, идёт загрузка"
    assert mo_catalog.get("Claimed, uploading") != mo_catalog.get("Claimed, posting")


def test_downtime_message_help_text_translation_includes_char_limit_sentence():
    mo_catalog = _load_mo_catalog()
    msgid = (
        "Only the author sees this reply while downtime mode is enabled. "
        "Maximum 3000 characters."
    )
    assert "3000" in mo_catalog.get(msgid, "")


def test_error_below_plural_has_all_three_russian_forms_compiled():
    """Separate build bug: the plural entry only carried 2 of the 3 forms
    declared by `nplurals=3` — `msgfmt` fails the whole build on that, not a
    single entry in the file compiles (explains why `.mo` had gone stale)."""
    with MO_PATH.open("rb") as fp:
        translations = gettext.GNUTranslations(fp)
    assert translations.ngettext(
        "Please correct the error below.", "Please correct the errors below.", 1
    ) == "Исправьте ошибку ниже."
    assert translations.ngettext(
        "Please correct the error below.", "Please correct the errors below.", 3
    ) == "Исправьте ошибки ниже."
    assert translations.ngettext(
        "Please correct the error below.", "Please correct the errors below.", 11
    ) == "Исправьте ошибки ниже."


def test_python_and_template_labels_are_in_the_shipped_catalog():
    """Include aliased gettext calls that makemessages can miss."""
    root = LOCALE_DIR.parents[3]
    catalog = _load_mo_catalog()
    missing = set()
    for folder in (root / "core", root / "bolt"):
        for path in folder.rglob("*.py"):
            if "migrations" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            names = {
                alias.asname or alias.name
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.module == "django.utils.translation"
                for alias in node.names if alias.name in ("gettext", "gettext_lazy", "gettext_noop")
            }
            for call in ast.walk(tree):
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id in names
                        and call.args and isinstance(call.args[0], ast.Constant)):
                    message = call.args[0].value
                    if isinstance(message, str) and not catalog.get(message):
                        missing.add((path.name, message))
    for path in (root / "core" / "templates").rglob("*.html"):
        for token in Lexer(path.read_text(encoding="utf-8")).tokenize():
            if token.token_type != TokenType.BLOCK:
                continue
            parts = token.split_contents()
            if len(parts) < 2 or parts[0] not in {"trans", "translate"} or "noop" in parts:
                continue
            if parts[1][0] not in ("'", '"'):
                continue
            message = unescape_string_literal(parts[1])
            if "context" in parts:
                context = unescape_string_literal(parts[parts.index("context") + 1])
                message = f"{context}\x04{message}"
            if message and not catalog.get(message):
                missing.add((path.name, message))
    assert not missing, sorted(missing)
