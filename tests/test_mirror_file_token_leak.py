"""The Slack OAuth token must not leak to a third-party host during file download.

`_download_slack_file` sends `Authorization: Bearer <token>`. urllib by
default carries this header over to the target of an HTTP redirect — a
`url_private` redirect outside Slack would leak the token. Fix: a
host-allowlist on the source URL + stripping `Authorization` on any
redirect outside `*.slack.com`."""

from __future__ import annotations

import urllib.request

import pytest

from core.services import mirror_files


def test_is_slack_host_allowlist():
    assert mirror_files._is_slack_host("https://files.slack.com/private/F1")
    assert mirror_files._is_slack_host("https://slack.com/x")
    # Lookalikes are not Slack.
    assert not mirror_files._is_slack_host("https://evil.example/F1")
    assert not mirror_files._is_slack_host("https://slack.com.evil.example/F1")
    assert not mirror_files._is_slack_host("https://notslack.com/F1")


def test_download_rejects_non_slack_url_without_sending_token():
    # Third-party source URL → rejected BEFORE the network call (token never sent).
    with pytest.raises(mirror_files.MirrorFileDownloadError):
        mirror_files._download_slack_file("https://evil.example/steal", "xoxb-secret")


def _req_with_token() -> urllib.request.Request:
    return urllib.request.Request(
        "https://files.slack.com/private/F1",
        headers={"Authorization": "Bearer xoxb-secret"},
    )


def test_redirect_off_slack_strips_authorization():
    handler = mirror_files._SlackTokenRedirectHandler()
    new = handler.redirect_request(
        _req_with_token(), None, 302, "Found", {}, "https://evil.example/steal"
    )
    assert new is not None
    # The token is NOT carried over to the third-party host.
    assert new.get_header("Authorization") is None


def test_redirect_within_slack_keeps_authorization():
    handler = mirror_files._SlackTokenRedirectHandler()
    new = handler.redirect_request(
        _req_with_token(), None, 302, "Found", {}, "https://downloads.slack.com/private/F1"
    )
    assert new is not None
    # Between slack hosts the token is kept (a legitimate Slack CDN).
    assert new.get_header("Authorization") == "Bearer xoxb-secret"
