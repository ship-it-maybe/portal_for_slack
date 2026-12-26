"""Regression tests for Alpine base image and Trivy policy (no .trivyignore)."""

from __future__ import annotations

import re
import ssl
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / "Dockerfile"
POETRY_LOCK = ROOT / "poetry.lock"


def _dockerfile_text() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


class TestAlpineDockerfile:
    def test_package_proxy_is_opt_in(self):
        """Build without a package proxy unless the operator chooses one."""
        default = re.search(r'^ARG PYPI_PROXY=(.*)$', _dockerfile_text(), re.MULTILINE)
        assert default is not None
        assert default.group(1).strip().strip('"\'') == ""

    def test_dockerfile_uses_alpine_base(self):
        text = _dockerfile_text()
        assert "python:3.13-alpine" in text
        assert "python:3.13-slim" not in text

    def test_dockerfile_multi_stage_builder_and_runtime(self):
        text = _dockerfile_text()
        assert "AS builder" in text
        assert "AS runtime" in text

    def test_dockerfile_alpine_build_deps_for_musl_extensions(self):
        text = _dockerfile_text()
        for pkg in ("postgresql-dev", "libffi-dev", "libev-dev", "musl-dev"):
            assert pkg in text, f"missing builder apk package {pkg}"

    def test_dockerfile_runtime_libs_for_psycopg_and_gevent(self):
        text = _dockerfile_text()
        assert "postgresql-libs" in text
        assert "libev" in text

    def test_dockerfile_non_root_user_uid_1000(self):
        text = _dockerfile_text()
        assert re.search(r"adduser.*-u\s+1000", text)
        assert "USER app" in text

    def test_runtime_uses_the_built_environment_without_reinstalling_poetry(self):
        runtime = _dockerfile_text().split(" AS runtime", 1)[1]
        assert "pip install" not in runtime
        assert 'SCB_PYTHON="/usr/src/portal-for-slack/.venv/bin/python"' in runtime

    def test_no_trivyignore_in_repo(self):
        assert not (ROOT / ".trivyignore").exists()

    def test_no_trivyignore_bypass_patterns_in_repo(self):
        """CRITICAL CVE bypass via ignore files is forbidden by project policy."""
        scan_roots = [ROOT / "Dockerfile", ROOT / ".github/workflows/ci.yml", ROOT / "deploy"]
        perl_cve_marker = "CVE-2026-42496"
        for base in scan_roots:
            paths = [base] if base.is_file() else base.rglob("*")
            for path in paths:
                if not path.is_file():
                    continue
                if path.suffix in {".pyc", ".png", ".jpg"}:
                    continue
                try:
                    content = path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if perl_cve_marker in content:
                    pytest.fail(f"Debian perl-base CVE ignore leaked into {path.relative_to(ROOT)}")


class TestRuntimeImports:
    def test_django_import(self):
        import django

        assert django.VERSION >= (5, 2, 20)

    def test_requests_uses_the_installed_urllib3(self):
        # urllib3-future used to overwrite urllib3's files in an order-dependent way.
        from importlib.metadata import version

        import requests
        import urllib3

        assert requests.adapters.PoolManager is urllib3.PoolManager
        assert urllib3.__version__ == version("urllib3")

    def test_celery_import(self):
        import celery

        assert celery.__version__

    def test_slack_bolt_import(self):
        from slack_bolt import App

        assert App is not None

    def test_psycopg2_import(self):
        import psycopg2

        assert psycopg2.__version__

    def test_cryptography_and_ssl_stack(self):
        import cryptography
        from cryptography.hazmat.primitives.asymmetric import rsa

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        assert key.key_size == 2048
        assert ssl.OPENSSL_VERSION
        assert cryptography.__version__


class TestPoetryLockAlpineHints:
    def test_lock_contains_native_deps_needed_on_alpine(self):
        lock = POETRY_LOCK.read_text(encoding="utf-8")
        for pkg in ("psycopg2-binary", "gevent", "cryptography", "greenlet"):
            assert f'name = "{pkg}"' in lock


class TestReplyFormatting:

    @pytest.mark.django_db
    def test_laconic_answer_no_at_mention(self):
        from unittest.mock import MagicMock

        from django.utils import timezone

        from bolt.constants import ANSWER_TEXT_ACTION, ANSWER_TEXT_BLOCK
        from bolt.handlers import answer
        from core.models import Request, RequestStatus, Team
        from core.services.payload import encode_payload

        team = Team.objects.create(
            trigger="alpine", internal_channel_id="C_INT", created_by="t"
        )
        req = Request.objects.create(
            team=team,
            source_channel_id="C_SRC",
            source_root_ts="100.0",
            source_invocation_ts="100.0",
            internal_thread_ts="200.0",
            author_user_id="U_AUTH",
            question_text="вопрос",
            status=RequestStatus.OPEN,
            last_activity_at=timezone.now(),
        )
        view = {
            "state": {
                "values": {ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "готово"}}}
            },
            "private_metadata": encode_payload(
                {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
            ),
        }
        ack = MagicMock()
        body = {"user": {"id": "U_RESP"}}
        client = MagicMock()
        client.conversations_members.return_value = {"members": ["U_RESP"]}
        answer.handle_answer_submit(ack, body, view, client)
        ack.assert_called_once()
        for call in client.chat_postMessage.call_args_list:
            posted = call.kwargs.get("text", "")
            assert "<@" not in posted
