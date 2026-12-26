"""Exercise the labels operators actually receive, including unwrapped metadata."""

import re
from html.parser import HTMLParser

import pytest
from django.contrib import admin
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse
from django.utils.translation import override

from core.models import MirrorDirection, Request, Team


def test_registered_model_metadata_has_russian_labels():
    # Product names and identifiers intentionally have the same spelling in RU/EN.
    invariant = {"ID", "Slack ID", "Email", "English"}
    missing = []
    with override("ru"):
        for model in admin.site._registry:
            if model._meta.app_label != "core":
                continue
            labels = [("name", model._meta.verbose_name), ("plural", model._meta.verbose_name_plural)]
            for field in model._meta.fields:
                labels.extend([(field.name, field.verbose_name), (f"{field.name}.help", field.help_text)])
                labels.extend((f"{field.name}.choice", label) for _, label in field.flatchoices)
            for name, label in labels:
                text = str(label)
                if text and text not in invariant and not re.search("[А-Яа-яЁё]", text):
                    missing.append(f"{model.__name__}.{name}: {text}")
    assert not missing, "Untranslated admin metadata:\n" + "\n".join(missing)


def test_mirror_directions_are_fully_localized():
    with override("ru"):
        assert str(MirrorDirection.SOURCE_TO_INTERNAL.label) == "Исходный канал → Канал команды"
        assert str(MirrorDirection.INTERNAL_TO_SOURCE.label) == "Канал команды → Исходный канал"


class _Tags(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.tags = []
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def by_id(self, value):
        return next(attrs for _, attrs in self.tags if attrs.get("id") == value)


@pytest.mark.django_db
def test_request_form_language_switch_including_related_controls():
    user = User.objects.create_superuser("locale-review", "locale@example.com", "test")
    team = Team.objects.create(trigger="support", internal_channel_id="CTEAM", created_by="UTEST")
    request = Request.objects.create(
        team=team, source_channel_id="CSOURCE", source_root_ts="1.1", author_user_id="UTEST",
        question_text="User content stays as entered",
    )
    client = Client()
    client.force_login(user)
    path = reverse("admin:core_request_change", args=[request.pk])
    # Exercise the real language endpoint, cookie, middleware and lazy field metadata.
    for language in ("ru", "en", "ru"):
        response = client.post(reverse("set_language"), {"language": language, "next": path}, follow=True)
        assert response.status_code == 200
        body = response.content.decode()
        tags = _Tags(body)
        if language == "ru":
            assert "Один канал для запросов и ответов" in body
            assert "Канал уведомления о закрытии" in body
            assert "Single-channel mode" not in body
            assert "Closed-thread notice" not in body
            assert "/ open)" not in body
            for prefix in ("change", "add", "delete", "view"):
                assert "Направление" in tags.by_id(f"{prefix}_id_zone")["title"]
        else:
            assert "Single-channel mode" in body
            assert "Closed-thread notice channel" in body
            assert tags.by_id("change_id_zone")["title"] == "Change selected Topic"
        assert "User content stays as entered" in body

    response = client.get(reverse("admin:core_request_changelist"))
    tags = _Tags(response.content.decode())
    search_images = [attrs for tag, attrs in tags.tags if tag == "img" and attrs.get("src", "").endswith("search.svg")]
    assert search_images and search_images[0]["alt"] == "Найти"
