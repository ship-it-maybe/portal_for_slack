"""Local checks for links from the guides and the demo site. No network required."""

import posixpath
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO = "https://github.com/ship-it-maybe/portal_for_slack"
SITE = "https://ship-it-maybe.github.io/portal_for_slack/"
GUIDE = "docs/USER_GUIDE.md"


def test_documentation_and_demo():
    docs = [*ROOT.glob("*.md")]
    for folder in ("docs", "deploy", ".github", "examples"):
        docs.extend((ROOT / folder).rglob("*.md"))
    links = []
    sections = {}
    for path in docs:
        source = path.relative_to(ROOT).as_posix()
        body = path.read_text(encoding="utf-8")
        sections[source] = headings(body)
        links.extend(markdown_links(source, body))

    site = Site()
    site.feed((ROOT / "site/index.html").read_text(encoding="utf-8"))
    sections["site/index.html"] = site.ids
    links.extend(site.links)
    styles = (ROOT / "site/style.css").read_text(encoding="utf-8")
    for url in re.findall(r"""url\(['"]?([^'")]+)""", styles):
        links.append(("site/style.css", url, ""))
    for source, url, label in links:
        check_link(source, url, label, sections)
    assert any("set deadlines" in label.lower() for _, _, label in site.links)
    assert any("assign someone" in label.lower() for _, _, label in site.links)
    assert "choose-when-the-clock-stops" in sections[GUIDE]  # Preserve existing inbound links.


def test_roster_setup_links_reach_the_right_guide():
    operator = headings((ROOT / "docs/SELF_HOSTING.md").read_text(encoding="utf-8"))
    assert "Google Calendar ID" in operator["connect-google-calendar"]
    assert "Integrate calendar" in operator["connect-google-calendar"]
    sheets = operator["use-a-service-account-for-google-sheets"]
    assert "Viewer" in sheets and "GOOGLE_SHEETS_AUTH" in sheets
    assert "examples/compose.sheets.yaml" in sheets
    assert "GOOGLE_SHEETS_AUTH=oauth" in (ROOT / ".env.template").read_text(encoding="utf-8")
    team = headings((ROOT / GUIDE).read_text(encoding="utf-8"))["cover-overlapping-shifts"]
    assert "Shared role" in team and "Restore calendar shifts" in team


def test_deadline_link_must_show_the_actual_controls():
    sections = {GUIDE: headings((ROOT / GUIDE).read_text(encoding="utf-8"))}
    other = "choose-when-the-clock-stops"
    assert other in sections[GUIDE]
    with pytest.raises(AssertionError, match="Missing instructions"):
        check_link("site/index.html", f"{REPO}/blob/main/{GUIDE}#{other}", "Deadline settings", sections)


def test_check_paths_case_sensitively_on_every_platform():
    with pytest.raises(AssertionError, match="Missing path"):
        check_link("README.md", "docs/user_guide.md", "", {})


def test_deadline_control_names_match_the_form():
    from django.utils.translation import override

    from core.team_management import TeamForm

    section = headings((ROOT / GUIDE).read_text(encoding="utf-8"))["set-deadlines-and-working-hours"]
    with override("en"):
        for name in ("sla_normal_hours", "sla_urgent_hours", "auto_close_unanswered"):
            assert str(TeamForm.base_fields[name].label) in section
    template = (ROOT / "core/templates/admin/teams/teams.html").read_text(encoding="utf-8")
    for action in ("Calculate example without saving", "Save team settings"):
        assert action in template and action in section


def headings(text):
    """GitHub-style anchors for the ATX headings used in the guides."""
    matches = list(re.finditer(r"^(#{1,6}) +(.+)$", text, re.MULTILINE))
    sections = {}
    for i, match in enumerate(matches):
        slug = re.sub(r"[^\w -]", "", match[2].lower()).replace(" ", "-")
        key = slug
        suffix = 0
        while key in sections:
            suffix += 1
            key = f"{slug}-{suffix}"
        end = next((m.start() for m in matches[i + 1:] if len(m[1]) <= len(match[1])), len(text))
        sections[key] = text[match.start():end]
    return sections


def markdown_links(source, text):
    # Unwrap inline images first so their surrounding links are checked too.
    text = re.sub(r"^```.*?^```", "", text, flags=re.MULTILINE | re.DOTALL)
    for pattern in (r"!\[([^\]]*)\]\(([^)\s]+)\)", r"\[([^\]]*)\]\(([^)\s]+)\)"):
        for label, url in re.findall(pattern, text):
            yield source, url, " ".join(label.split())
        text = re.sub(pattern, r"\1", text)


class Site(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.ids = {}
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        args = dict(attrs)
        if key := args.get("id"):
            assert key not in self.ids, f"Duplicate site ID {key}"
            self.ids[key] = ""
        if tag == "a":
            self.anchor = (args["href"], "")
        elif args.get("href"):
            self.add(args["href"])
        for name in ("src", "poster"):
            if args.get(name):
                self.add(args[name])
        for name in ("data-play", "aria-labelledby", "aria-describedby"):
            for key in args.get(name, "").split():
                self.add("#" + key)
        if tag == "meta" and args.get("property") in {"og:url", "og:image"}:
            self.add(args["content"])

    def handle_data(self, data):
        if self.anchor:
            url, label = self.anchor
            self.anchor = (url, label + data)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor:
            self.add(*self.anchor)
            self.anchor = None

    def add(self, url, label=""):
        self.links.append(("site/index.html", url, label.strip()))


def check_link(source, url, label, sections):
    dest = urlsplit(url)
    anchor = unquote(dest.fragment)
    path = unquote(dest.path)
    if url.startswith((REPO + "/blob/main/", REPO + "/tree/main/")):
        path = path.split("/main/", 1)[1]
    elif url.startswith(SITE):
        path = "site/" + (path.removeprefix("/portal_for_slack/") or "index.html")
    elif dest.scheme in ("https", "http"):
        return
    else:
        assert not dest.scheme and not dest.netloc, (source, url)
        path = posixpath.normpath(posixpath.join(posixpath.dirname(source), path)) if path else source

    target = ROOT
    for part in Path(path).parts:
        assert part in {p.name for p in target.iterdir()}, f"Missing path {url} in {source}"
        target /= part
    if target.is_file():
        assert target.stat().st_size, f"Empty target {url} in {source}"
    if anchor:
        assert anchor in sections.get(path, {}), f"Missing anchor {url} in {source}"
    if re.search(r"deadline settings|set deadlines|configure deadlines", label, re.IGNORECASE):
        expected = ["Normal requests, working hours", "Urgent requests, working hours",
                    "Calculate example without saving", "Save team settings"]
    elif label.lower().startswith("assign someone"):
        expected = ["Add duty officer", "Assign for today"]
    elif label.lower().startswith("create your first team"):
        expected = ["Create a team", "Save draft"]
    else:
        return
    section = sections.get(path, {}).get(anchor, "")
    for action in expected:
        assert action in section, f"Missing instructions for {action} at {url} in {source}"
