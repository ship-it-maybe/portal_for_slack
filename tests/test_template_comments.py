"""Guard against multi-line `{# … #}` in templates.

A Django comment `{# … #}` only works within a single line. If it spans
several, the template engine doesn't treat it as a comment and prints the
content to the user as plain text. That's how an internal note about
unconfigured OIDC ended up on the login page — right above the login form.

Separately unpleasant: no test caught it — the login-page tests check
structural markers (classes, href) rather than the absence of stray text.
Hence a static guard across every template at once.

Evidence: core/templates/admin/login.html (first-run and the SSO hint).
"""

from pathlib import Path

TEMPLATES_ROOT = Path(__file__).resolve().parent.parent / "core" / "templates"


def test_no_multiline_django_comments_in_templates():
    offenders = []
    for path in TEMPLATES_ROOT.rglob("*.html"):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "{#" in line and "#}" not in line:
                offenders.append(f"{path.relative_to(TEMPLATES_ROOT)}:{lineno}")

    assert not offenders, (
        "Use a Django comment block for multiline notes in " + ", ".join(offenders)
    )
