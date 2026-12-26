"""SLACK_TEAM_ID / SLACK_WORKSPACE_DOMAIN — env overrides for the profile
deep link (`core.slack_deeplinks.user_link`).

TEAM_ID/WORKSPACE_DOMAIN are read once at import time (module-level
constants), so exercising both the default and an env override needs a fresh
import per case — same technique as test_settings_database_ssl.py.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from contextlib import ExitStack
from unittest import mock

import core.slack_deeplinks as _live_module

_MODULE_PATH = _live_module.__file__


def _fresh_module(env: dict[str, str]) -> tuple[str, str, str]:
    """Compile and execute core.slack_deeplinks again under a patched
    environment, registered in sys.modules for the duration of the `with`
    block so nothing else picks up the stale cached import."""
    with ExitStack() as stack:
        stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
        spec = importlib.util.spec_from_file_location("core.slack_deeplinks", _MODULE_PATH)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        previous = sys.modules.get("core.slack_deeplinks")
        sys.modules["core.slack_deeplinks"] = mod

        def _restore():
            if previous is not None:
                sys.modules["core.slack_deeplinks"] = previous
            else:
                sys.modules.pop("core.slack_deeplinks", None)

        stack.callback(_restore)
        spec.loader.exec_module(mod)
        # Extract values before sys.modules/os.environ are restored.
        return mod.TEAM_ID, mod.WORKSPACE_DOMAIN, mod.user_link("U1")


def test_default_team_id_is_empty_without_env():
    # Without SLACK_TEAM_ID — empty, not someone else's ID (no default at all).
    team_id, _domain, _link = _fresh_module({})
    assert team_id == ""


def test_team_id_env_override():
    team_id, _domain, link = _fresh_module({"SLACK_TEAM_ID": "T0OTHERTEAM"})
    assert team_id == "T0OTHERTEAM"
    assert link == "slack://user?team=T0OTHERTEAM&id=U1"


def test_default_workspace_domain_and_link_without_env():
    """With SLACK_TEAM_ID/SLACK_WORKSPACE_DOMAIN unset entirely — degrades to
    a working https link on the shared `slack.com` domain, NOT a broken
    `slack://…?team=&id=…`."""
    team_id, domain, link = _fresh_module({})
    assert team_id == ""
    assert domain == "slack.com"
    assert link == "https://slack.com/team/U1"
    assert "team=&" not in link


def test_workspace_domain_without_team_id_still_degrades_to_https():
    """A self-hoster configured the domain but forgot SLACK_TEAM_ID —
    degradation uses THEIR domain (not slack.com), the link is still working,
    not broken."""
    _team_id, domain, link = _fresh_module({"SLACK_WORKSPACE_DOMAIN": "myteam.slack.com"})
    assert domain == "myteam.slack.com"
    assert link == "https://myteam.slack.com/team/U1"


def test_team_id_and_workspace_domain_env_override_changes_link():
    """Both env vars set — a `slack://` deep link (opens the app directly),
    not https degradation."""
    team_id, domain, link = _fresh_module(
        {"SLACK_WORKSPACE_DOMAIN": "myteam.slack.com", "SLACK_TEAM_ID": "T0OTHERTEAM"}
    )
    assert team_id == "T0OTHERTEAM"
    assert domain == "myteam.slack.com"
    assert link == "slack://user?team=T0OTHERTEAM&id=U1"
