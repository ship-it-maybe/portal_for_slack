"""Logs from an on-call perspective: identify the cause without opening code.

The checks start from failure scenarios: no trigger response, no internal card,
a reply not reaching its author, or auto-close selecting the wrong request. These
tests preserve the minimum context required to investigate with `kubectl logs`
without consulting source code or the database.
"""

from __future__ import annotations

import json
import logging
import logging.config
import pathlib
import re

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _configure(log_type: str = "text", log_level: str = "INFO"):
    """Build LOGGING as runtime does, with environment read during import."""
    import importlib
    import os

    os.environ["LOG_TYPE"] = log_type
    os.environ["LOG_LEVEL"] = log_level
    import core.settings.logging as log_settings

    importlib.reload(log_settings)
    return log_settings.LOGGING


@pytest.fixture
def restore_logging():
    yield
    _configure("text", "INFO")


def test_console_handler_has_formatter_with_time_level_and_logger(restore_logging, capsys):
    """A bare StreamHandler emits only `%(message)s`.

    Observed Celery lines included timestamp, level, and process context while
    application lines contained only messages such as
    `mirror deliver start id=1 req=7 ...`, without logger metadata.
    Such lines cannot be correlated during an incident.
    """
    logging.config.dictConfig(_configure("text", "INFO"))
    logging.getLogger("support_comms.probe").warning("boom code=%s", "not_in_channel")
    err = capsys.readouterr().err

    assert "boom code=not_in_channel" in err
    assert "WARNING" in err, f"Log entry has no level {err!r}"
    assert "support_comms.probe" in err, f"Log entry has no logger name {err!r}"
    assert re.search(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}", err), (
        f"Log entry has no timestamp {err!r}"
    )


def test_log_type_json_emits_parseable_json(restore_logging, capsys):
    """Configured `LOG_TYPE: json` must be read and applied by the code."""
    logging.config.dictConfig(_configure("json", "INFO"))
    logging.getLogger("support_comms.probe").error("mirror files FAILED id=%s", 42)
    line = capsys.readouterr().err.strip().splitlines()[-1]

    payload = json.loads(line)
    assert payload["message"] == "mirror files FAILED id=42"
    assert payload["level"] == "ERROR"
    assert payload["logger"] == "support_comms.probe"
    assert payload["timestamp"]


def test_json_formatter_includes_traceback(restore_logging, capsys):
    """A JSON exception record is not actionable without its traceback."""
    logging.config.dictConfig(_configure("json", "INFO"))
    try:
        raise ValueError("canonical message not found")
    except ValueError:
        logging.getLogger("support_comms.probe").exception("deliver_mirror failed id=%s", 7)
    line = capsys.readouterr().err.strip().splitlines()[-1]

    payload = json.loads(line)
    assert "ValueError: canonical message not found" in payload["exception"]


def test_configmap_log_type_values_are_supported(restore_logging):
    """The code must support every LOG_TYPE declared by deployment manifests."""
    declared = set()
    for path in REPO_ROOT.glob("deploy/**/*configmap*.yaml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r'\s*LOG_TYPE:\s*"?(\w+)"?', line)
            if match:
                declared.add(match.group(1))
    assert declared, "The deployment example must declare LOG_TYPE."

    import core.settings.logging as log_settings

    for value in declared:
        formatters = _configure(value, "INFO")["handlers"]["console"]["formatter"]
        assert formatters in log_settings.LOGGING["formatters"], (
            f"No formatter configured for LOG_TYPE={value}"
        )


_FAKE_VERIFICATION_TOKEN = "FAKE0VERIFY0TOKEN00000001"  # shape of a legacy token, not a real one
_FAKE_USER_MESSAGE = "synthetic example ticket text, not from any real conversation"


def test_slack_debug_payloads_suppressed_even_at_log_level_debug(restore_logging, capsys):
    """WARNING logger settings alone did not constrain `slack_bolt`/`slack_sdk`.
    Bolt copies the root level onto its logger during setup, overriding
    dictConfig. With DEBUG enabled for diagnosis, a full event payload could
    reach the log, including user message text and the Slack verification
    token. The handler-level filter must prevent that disclosure.

    Fixtures below are synthetic — never copy verbatim tokens or user text
    out of live logs into a test fixture.
    """
    logging.config.dictConfig(_configure("text", "DEBUG"))

    from slack_bolt.logger import get_bolt_logger

    class App:  # The class name determines the "slack_bolt.App" logger name.
        pass

    bolt_logger = get_bolt_logger(App)
    assert bolt_logger.name == "slack_bolt.App"
    # Bolt has already overwritten the level, so filter at the handler.
    bolt_logger.debug(
        'on_message invoked: (message: {"payload":{"token":"'
        f'{_FAKE_VERIFICATION_TOKEN}","event":{{"text":"{_FAKE_USER_MESSAGE}"}}}}}})'
    )
    logging.getLogger("slack_sdk.socket_mode.builtin.client").debug(
        f'on_message invoked: (message: {{"token":"{_FAKE_VERIFICATION_TOKEN}"}})'
    )
    err = capsys.readouterr().err

    assert _FAKE_VERIFICATION_TOKEN not in err, (
        f"Slack verification token in log {err!r}"
    )
    assert _FAKE_USER_MESSAGE not in err, f"User message in log {err!r}"


def test_slack_warnings_still_pass_through(restore_logging, capsys):
    """Suppress sensitive noise without hiding the Slack client failure."""
    logging.config.dictConfig(_configure("text", "INFO"))
    logging.getLogger("slack_sdk.web.client").warning("ratelimited: retry after 30s")
    assert "ratelimited" in capsys.readouterr().err


def test_app_logs_survive_at_debug_level(restore_logging, capsys):
    """The noise filter must not affect the application logger."""
    logging.config.dictConfig(_configure("text", "DEBUG"))
    logging.getLogger("support_comms.mirror").debug("mirror reserve skipped request=1")
    assert "mirror reserve skipped" in capsys.readouterr().err


def test_socket_lifecycle_visible_without_opening_payload_logs(restore_logging, capsys):
    logging.config.dictConfig(_configure("json", "INFO"))
    from slack_sdk.socket_mode.builtin import SocketModeClient

    logger = logging.getLogger("slack_sdk.socket_mode")
    client = SocketModeClient(app_token="xapp-test", logger=logger)
    client.close()  # no connection; exercise the installed SDK's actual reconnect caller
    client.auto_reconnect_enabled = True
    client.connect_to_new_endpoint = lambda: logger.info("Connected to a new endpoint...")
    client._on_close(1000)
    logger.info("unrecognized INFO containing PRIVATE_PAYLOAD")
    output = capsys.readouterr().err
    assert "Reconnecting" in output
    assert "Connected to a new endpoint" in output
    assert "PRIVATE_PAYLOAD" not in output


_LOG_CALL = re.compile(
    r"(?i)\blog[\w.]*(?:\([^()]*\))?\.(?:debug|info|warning|error|exception|critical)\("
)
# ImproperlyConfigured/RuntimeError/ValueError raised at startup
# (core/settings/**) — what actually ends up in the crash traceback
# (django.core.exceptions.ImproperlyConfigured: OIDC is enabled...).
_RAISE_CALL = re.compile(r"\braise\s+(?:ImproperlyConfigured|RuntimeError|ValueError)\(")
# self.stdout.write/self.stderr.write/raise CommandError — output of commands
# run as part of migrate/bootstrap (see Makefile: migrate target).
_MGMT_OUTPUT_CALL = re.compile(
    r"\bself\.(?:stdout|stderr)\.write\(|\braise\s+CommandError\("
)
_CYRILLIC = re.compile("[Ѐ-ӿ]")


def _iter_calls(pattern: re.Pattern[str], files: list[pathlib.Path]):
    for path in files:
        lines = path.read_text(encoding="utf-8").split("\n")
        for index, line in enumerate(lines):
            if not pattern.search(line):
                continue
            call, depth, cursor = line, line.count("(") - line.count(")"), index
            while depth > 0 and cursor + 1 < len(lines):
                cursor += 1
                call += "\n" + lines[cursor]
                depth += lines[cursor].count("(") - lines[cursor].count(")")
            yield path, index + 1, call


def _py_files(*roots: pathlib.Path) -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for root in roots:
        files.extend([root] if root.is_file() else sorted(root.rglob("*.py")))
    return files


def _iter_log_calls():
    files = _py_files(REPO_ROOT / "bolt", REPO_ROOT / "core", REPO_ROOT / "run.py")
    yield from _iter_calls(_LOG_CALL, files)


def test_log_messages_are_english():
    offenders = [
        f"{path.relative_to(REPO_ROOT).as_posix()}:{line}"
        for path, line, call in _iter_log_calls()
        if _CYRILLIC.search(call)
    ]
    assert not offenders, "Expected English log messages in " + ", ".join(offenders)


def test_settings_startup_errors_are_english():
    files = _py_files(REPO_ROOT / "core" / "settings")
    offenders = [
        f"{path.relative_to(REPO_ROOT).as_posix()}:{line}"
        for path, line, call in _iter_calls(_RAISE_CALL, files)
        if _CYRILLIC.search(call)
    ]
    assert not offenders, "Expected English startup errors in " + ", ".join(offenders)


def test_bootstrap_command_output_is_english():
    """Output of migrate/bootstrap commands (Makefile: `migrate` runs
    ensure_superuser) is read by an international SRE in kubectl logs."""
    files = _py_files(
        REPO_ROOT / "core" / "management" / "commands" / "ensure_superuser.py",
        REPO_ROOT / "core" / "management" / "commands" / "ensure_default_groups.py",
        REPO_ROOT / "core" / "management" / "commands" / "healthcheck.py",
    )
    offenders = [
        f"{path.relative_to(REPO_ROOT).as_posix()}:{line}"
        for path, line, call in _iter_calls(_MGMT_OUTPUT_CALL, files)
        if _CYRILLIC.search(call)
    ]
    assert not offenders, "Expected English command output in " + ", ".join(offenders)
