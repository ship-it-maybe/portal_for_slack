"""First run: create the owner from the login page when there's no
superuser in the DB.

Before this fix, a superuser was only created via `manage.py
ensure_superuser` from `DJANGO_SUPERUSER_*` env — a self-hoster who brought
up the stack without them would open `/admin/` and hit a login form with no
hint at all about what to log in with.

Evidence: core/views_firstrun.py, core/context_processors.py (admin_bootstrap),
core/templates/admin/login.html, core/templates/admin/first_run.html.
"""

from __future__ import annotations

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

pytestmark = pytest.mark.django_db


def _first_run_url() -> str:
    return reverse("admin_first_run")


def _login_url() -> str:
    return reverse("admin:login")


def test_login_page_offers_first_run_when_no_superuser_exists():
    c = Client()
    resp = c.get(_login_url())

    assert resp.status_code == 200
    assert resp.context["first_run_url"] == _first_run_url()
    assert _first_run_url().encode() in resp.content


def test_first_run_form_renders_when_no_superuser_exists():
    c = Client()
    resp = c.get(_first_run_url())

    assert resp.status_code == 200
    assert b"form" in resp.content.lower()


def test_first_run_creates_superuser_and_logs_in():
    c = Client()
    resp = c.post(
        _first_run_url(),
        {
            "email": "owner@example.com",
            "password1": "correct-horse-battery-staple",
            "password2": "correct-horse-battery-staple",
        },
    )

    user = User.objects.get(email="owner@example.com")
    assert user.is_staff is True
    assert user.is_superuser is True
    assert user.check_password("correct-horse-battery-staple")

    # Auto-login — the owner is in immediately, no need to enter the password again.
    assert resp.status_code == 302
    resp2 = c.get(reverse("admin:index"))
    assert resp2.status_code == 200
    assert resp2.wsgi_request.user.is_authenticated


def test_first_run_form_rejects_weak_password():
    """Django password validators (`AUTH_PASSWORD_VALIDATORS`) are applied —
    not a bare `User.objects.create`."""
    c = Client()
    resp = c.post(
        _first_run_url(),
        {
            "email": "owner@example.com",
            "password1": "short",
            "password2": "short",
        },
    )

    assert resp.status_code == 200  # form re-rendered with an error, not a redirect
    assert User.objects.filter(email="owner@example.com").count() == 0


def test_first_run_form_rejects_mismatched_passwords():
    c = Client()
    resp = c.post(
        _first_run_url(),
        {
            "email": "owner@example.com",
            "password1": "correct-horse-battery-staple",
            "password2": "something-else-entirely",
        },
    )

    assert resp.status_code == 200
    assert User.objects.filter(email="owner@example.com").count() == 0


def test_login_page_hides_first_run_once_superuser_exists():
    User.objects.create_superuser("admin", "admin@example.com", "x")

    c = Client()
    resp = c.get(_login_url())

    assert resp.context["first_run_url"] == ""
    assert _first_run_url().encode() not in resp.content


def test_first_run_get_closes_once_superuser_exists():
    User.objects.create_superuser("admin", "admin@example.com", "x")

    c = Client()
    resp = c.get(_first_run_url())

    # The form is unavailable in any form — redirect to the normal login, not 200.
    assert resp.status_code == 302
    assert resp.url == _login_url()


def test_first_run_post_closes_once_superuser_exists_even_with_valid_payload():
    """Even a fully valid payload doesn't create a second owner through this
    door — the only way to add another superuser after closing is the
    regular admin/CLI, not the public form."""
    User.objects.create_superuser("admin", "admin@example.com", "x")

    c = Client()
    resp = c.post(
        _first_run_url(),
        {
            "email": "attacker@example.com",
            "password1": "correct-horse-battery-staple",
            "password2": "correct-horse-battery-staple",
        },
    )

    assert resp.status_code == 302
    assert resp.url == _login_url()
    assert User.objects.filter(email="attacker@example.com").count() == 0
    assert User.objects.filter(is_superuser=True).count() == 1


def test_first_run_closes_even_for_non_superuser_staff_bootstrap_race():
    """Race: a superuser appears BETWEEN the GET (form shown) and the POST of
    the same client (e.g. a second, parallel first-run in another tab, or
    the ensure_superuser bootstrap ran at that moment). A re-check right
    before creation — not just at the start of the request — must catch
    this and refuse, rather than create a second superuser through the race."""
    c = Client()
    get_resp = c.get(_first_run_url())
    assert get_resp.status_code == 200  # window still open

    User.objects.create_superuser("admin", "admin@example.com", "x")

    resp = c.post(
        _first_run_url(),
        {
            "email": "racer@example.com",
            "password1": "correct-horse-battery-staple",
            "password2": "correct-horse-battery-staple",
        },
    )

    assert resp.status_code == 302
    assert User.objects.filter(email="racer@example.com").count() == 0
    assert User.objects.filter(is_superuser=True).count() == 1


@pytest.mark.django_db(transaction=True)
def test_first_run_concurrent_posts_create_exactly_one_superuser(monkeypatch):
    """Two TRULY parallel POSTs with DIFFERENT emails (two first-run tabs
    opened at once, or a race with the `ensure_superuser` bootstrap) — before
    the fix, both passed the in-memory `superuser_exists()` check before
    either committed and created TWO different superusers: a unique
    constraint wouldn't have caught it (different email/username are both
    valid on their own), a DB-level lock was needed. A hook on the second
    (already-under-lock) call to `superuser_exists()` inside `first_run_view`
    deterministically raises the concurrent POST at exactly that point — the
    concurrent request must block on `select_for_update()`, wait for the
    first one to commit, and then itself observe
    `superuser_exists() is True`.

    Real threads/connections (`django_db(transaction=True)`) — otherwise the
    lock wouldn't be visible to the other connection.

    Evidence: core/views_firstrun.py (first_run_view — select_for_update on
    BotSettings(pk=1)).
    """
    import threading

    from core import views_firstrun

    real_superuser_exists = views_firstrun.superuser_exists
    owner_thread = threading.current_thread()
    lock_attempted = threading.Event()
    call_state = {"n": 0}
    bg = {}

    def _hooked_superuser_exists():
        result = real_superuser_exists()
        # Only the initiating request may launch a competitor. Counting after
        # Thread.start() used to let that competitor recursively spawn more.
        if threading.current_thread() is not owner_thread:
            return result
        call_state["n"] += 1
        # The first call is before entering the lock (view-level early
        # redirect). The second is already under select_for_update() inside
        # the atomic block: that's exactly where we raise the concurrent
        # request so it tries to enter the same lock.
        if call_state["n"] == 2 and not result:

            def _concurrent_post():
                from django.db import connections

                def _observe_lock(execute, sql, params, many, context):
                    if "FOR UPDATE" in sql and "core_botsettings" in sql:
                        lock_attempted.set()
                    return execute(sql, params, many, context)

                try:
                    connection = connections["default"]
                    with connection.cursor() as cursor:
                        cursor.execute("SET statement_timeout = '5s'")
                    with connection.execute_wrapper(_observe_lock):
                        resp2 = Client().post(
                            _first_run_url(),
                            {
                                "email": "racer-b@example.com",
                                "password1": "correct-horse-battery-staple",
                                "password2": "correct-horse-battery-staple",
                            },
                        )
                        bg["status"] = resp2.status_code
                except Exception as exc:
                    bg["error"] = exc
                finally:
                    connections.close_all()

            th = threading.Thread(target=_concurrent_post)
            th.start()
            bg["thread"] = th
            assert lock_attempted.wait(timeout=5), "Competing request did not reach the row lock"
        return result

    monkeypatch.setattr(views_firstrun, "superuser_exists", _hooked_superuser_exists)

    c = Client()
    try:
        resp = c.post(
            _first_run_url(),
            {
                "email": "racer-a@example.com",
                "password1": "correct-horse-battery-staple",
                "password2": "correct-horse-battery-staple",
            },
        )
    finally:
        if "thread" in bg:
            bg["thread"].join(timeout=10)

    assert not bg["thread"].is_alive()
    assert "error" not in bg, bg.get("error")
    assert bg["status"] == 302
    assert resp.status_code == 302
    assert User.objects.filter(is_superuser=True).count() == 1


def test_first_run_email_must_be_unique():
    """A duplicate email (even if there's no superuser yet) — the form
    rejects it, the same validation as `EmailUserCreationForm` in the
    regular admin."""
    User.objects.create_user("lead", "lead@example.com", "x", is_staff=True)

    c = Client()
    resp = c.post(
        _first_run_url(),
        {
            "email": "lead@example.com",
            "password1": "correct-horse-battery-staple",
            "password2": "correct-horse-battery-staple",
        },
    )

    assert resp.status_code == 200
    assert User.objects.filter(email="lead@example.com").count() == 1
    assert not User.objects.get(email="lead@example.com").is_superuser
