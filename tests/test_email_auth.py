"""Admin login by email and email-first user creation."""

from django.contrib.auth import authenticate, get_user_model

User = get_user_model()

_PW = "pw-strong-13579"


def _make(username: str, email: str):
    return User.objects.create_user(username=username, email=email, password=_PW)


def test_login_by_email_case_insensitive(db):
    u = _make("alice", "Alice@example.org")
    assert authenticate(username="alice@example.org", password=_PW) == u


def test_login_by_username_still_works(db):
    """The bootstrap superuser and old username-based logins must keep working."""
    u = _make("admin", "admin@example.org")
    assert authenticate(username="admin", password=_PW) == u


def test_wrong_password_denied(db):
    _make("bob", "bob@example.org")
    assert authenticate(username="bob@example.org", password="nope") is None


def test_ambiguous_email_denied(db):
    """Same email on two users (email isn't unique in Django) → safe rejection."""
    _make("u1", "dup@example.org")
    _make("u2", "dup@example.org")
    assert authenticate(username="dup@example.org", password=_PW) is None


def test_unknown_email_denied(db):
    assert authenticate(username="ghost@example.org", password=_PW) is None


def test_creation_form_sets_username_to_email(db):
    from core.admin import EmailUserCreationForm

    form = EmailUserCreationForm(
        data={
            "email": "carol@example.org",
            "password1": "Sup3r-strong-xyz",
            "password2": "Sup3r-strong-xyz",
        }
    )
    assert form.is_valid(), form.errors
    user = form.save()
    assert user.username == "carol@example.org"
    assert user.email == "carol@example.org"
    # a user created this way can log in by email
    assert authenticate(username="carol@example.org", password="Sup3r-strong-xyz") == user


def test_creation_form_rejects_duplicate_email(db):
    from core.admin import EmailUserCreationForm

    _make("existing", "taken@example.org")
    form = EmailUserCreationForm(
        data={
            "email": "Taken@example.org",  # same email, different case
            "password1": "Sup3r-strong-xyz",
            "password2": "Sup3r-strong-xyz",
        }
    )
    assert not form.is_valid()
    assert "email" in form.errors
