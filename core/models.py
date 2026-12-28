from django.conf import settings as dj_settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q, UniqueConstraint
from django.utils.translation import gettext_lazy as _

_TRIGGER_WORD_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"


def validate_trigger_prefix(value: str) -> None:
    if value is None or value == "":
        return
    if len(value) > 8:
        raise ValidationError(_("Prefix must be at most 8 characters."))
    if any(ch.isspace() for ch in value):
        raise ValidationError(_("Prefix must not contain spaces."))
    if any(ch in _TRIGGER_WORD_CHARS for ch in value):
        raise ValidationError(
            _(
                "Prefix must not contain letters/digits/`_`/`-` "
                "(otherwise it merges with the trigger word). Use, e.g., ! ? . > ^ $"
            )
        )


def _reject_if_over_slack_option_limit(value: str, *, field: str) -> None:
    """Slack Block Kit silently truncates `static_select`/`radio_buttons`
    option text (and its `description`) past a length limit when rendering
    (`bolt/blocks/intake_wizard.py`, `bolt/blocks/request_modal.py`) — reject
    it on save instead of silently truncating at runtime. The limit is the
    shared constant `core.services.intake.MAX_OPTION_TEXT_LENGTH`, the same
    one the truncation code reads (guards against drift). Lazy import
    follows the `Team.clean()` pattern (see `_clean_outcome` in this file),
    avoiding a models↔services import cycle.
    """
    from core.services.intake import MAX_OPTION_TEXT_LENGTH

    if len(value) > MAX_OPTION_TEXT_LENGTH:
        raise ValidationError(
            {
                field: _(
                    "Longer than the Slack limit for this option — max "
                    "%(limit)d characters (currently %(length)d)."
                )
                % {"limit": MAX_OPTION_TEXT_LENGTH, "length": len(value)}
            }
        )


class RequestUrgency(models.TextChoices):
    NORMAL = "normal", _("Normal")
    URGENT = "urgent", _("Urgent")


class RequestStatus(models.TextChoices):
    OPEN = "open", _("Open")
    ANSWERED = "answered", _("Answered")
    RESOLVED = "resolved", _("Resolved")
    CLOSED = "closed", _("Closed")


class MirrorDirection(models.TextChoices):
    SOURCE_TO_INTERNAL = "source->internal", _("Source → Internal")
    INTERNAL_TO_SOURCE = "internal->source", _("Internal → Source")


class MirrorTextStatus(models.TextChoices):
    """Text and file delivery progress independently."""

    PENDING = "pending", _("Pending / retrying")
    SENDING = "sending", _("Claimed, posting")
    OK = "ok", _("Text delivered")
    SKIPPED = "skipped", _("Delivery skipped")
    FAILED = "failed", _("Retries exhausted")


class MirrorFilesStatus(models.TextChoices):

    PENDING = "pending", _("Pending / retrying")
    # Claim-before-effect, symmetric with MirrorTextStatus.SENDING: atomic
    # PENDING->SENDING claim BEFORE uploading files, so redelivery
    # (acks_late/janitor) doesn't upload the same attachments again in
    # parallel with an upload already in progress.
    SENDING = "sending", _("Claimed, uploading")
    OK = "ok", _("Attachments copied")
    FAILED = "failed", _("Retries exhausted")
    SKIPPED = "skipped", _("No attachments")


class ZoneOutcomeType(models.TextChoices):
    """A route either opens a request or completes immediately in Slack."""

    MIRROR = "mirror", _("Create a request")
    STUB_LINK = "stub_link", _("Show a channel link")
    DUTY_PING = "duty_ping", _("Notify the duty officer")
    SUGGEST = "suggest", _("Show a saved reply")


class Team(models.Model):
    class Meta:
        verbose_name = _("Team")
        verbose_name_plural = _("Teams")

    trigger = models.CharField(
        max_length=32,
        unique=True,
        verbose_name=_("Trigger word"),
        help_text=_(

                "Command word without a prefix or bot mention. For example, enter «it» for «!it laptop broke» "
                "or «@bot it laptop broke». The prefix is configured separately."
        ),
    )
    internal_channel_id = models.CharField(
        max_length=32,
        unique=True,
        verbose_name=_("Team channel Slack ID"),
        help_text=_(

                "Enter a Slack channel ID, for example C0123ABCDEF, not a URL. Open the channel details in "
                "Slack and copy the channel ID at the bottom. The bot sends requests to this channel."
        ),
    )
    duty_tz = models.CharField(
        max_length=64,
        default="UTC",
        verbose_name=_("Time zone"),
        help_text=_(
            "For example, Europe/Berlin. Sets the local date and time used to find the duty officer."
        ),
    )
    # Published CSV needs no credentials. Private Sheets use the configured Google identity.
    duty_sheet_url = models.URLField(
        blank=True,
        default="",
        verbose_name=_("Duty schedule — Google Sheets link"),
        help_text=_(
            "Published CSV link or private Google Sheets link. Private sheets require access for the "
            "connected Google account. Synced hourly."
        ),
    )
    is_active = models.BooleanField(default=True, verbose_name=_("Active"))
    resolution_workflow = models.BooleanField(
        default=False, db_default=False,
        verbose_name=_("Track requests until resolution"),
        help_text=_(
            "New requests only. The deadline runs until the assignee marks a solution. "
            "After five silent days the bot reminds the assignee instead of closing the request."
        ),
    )
    auto_close_unanswered = models.BooleanField(
        default=False, db_default=False,
        verbose_name=_("Close unanswered requests automatically"),
        help_text=_(
            "In answer mode, also close unanswered questions after the inactivity timer. "
            "Leave off to keep them open. Waiting for clarification uses its own timer."
        ),
    )
    created_by = models.CharField(
        max_length=32, verbose_name=_("Created by (Slack ID)")
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created"))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Updated"))

    # A blank team value inherits the installation default.
    _INHERIT_HELP = _("Empty — the global value from «Global settings» is used.")
    trigger_prefix = models.CharField(
        max_length=8,
        blank=True,
        default="",
        validators=[validate_trigger_prefix],
        verbose_name=_("Trigger prefix"),
        help_text=_INHERIT_HELP,
    )
    sla_normal_hours = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Response SLA for normal requests (working hours)"),
        help_text=_INHERIT_HELP,
    )
    sla_urgent_hours = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Response SLA for urgent requests (working hours)"),
        help_text=_INHERIT_HELP,
    )
    work_day_start = models.CharField(
        max_length=5,
        blank=True,
        default="",
        verbose_name=_("Work day start"),
        help_text=_INHERIT_HELP,
    )
    work_day_end = models.CharField(
        max_length=5,
        blank=True,
        default="",
        verbose_name=_("Work day end"),
        help_text=_INHERIT_HELP,
    )
    skip_weekends = models.BooleanField(
        null=True, blank=True, verbose_name=_("Skip weekends"), help_text=_INHERIT_HELP
    )
    auto_close_hours = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Auto-close after an answer (hours)"),
        help_text=_INHERIT_HELP,
    )
    auto_close_clarify_hours = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Auto-close while awaiting clarification (hours)"),
        help_text=_INHERIT_HELP,
    )
    rate_limit_per_user_per_min = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Commands per minute"),
        help_text=_INHERIT_HELP,
    )
    language = models.CharField(
        max_length=8,
        blank=True,
        default="",
        choices=dj_settings.LANGUAGES,
        verbose_name=_("Bot language in Slack"),
        help_text=_INHERIT_HELP,
    )

    def clean(self) -> None:
        super().clean()
        from core.services.hhmm import normalize_hhmm
        from core.services.timing_validation import validate_timing_clean

        if self.trigger:
            self.trigger = self.trigger.strip().lower()
        validate_trigger_prefix(self.trigger_prefix)
        validate_timing_clean(self)
        if self.work_day_start:
            self.work_day_start = normalize_hhmm(self.work_day_start)
        if self.work_day_end:
            self.work_day_end = normalize_hhmm(self.work_day_end)

        if self.pk and Team.objects.filter(pk=self.pk).exclude(internal_channel_id=self.internal_channel_id).exists():
            unresolved = Request.objects.filter(
                team_id=self.pk, internal_channel_id="", status__in=[RequestStatus.OPEN, RequestStatus.ANSWERED],
            ).count()
            if unresolved:
                raise ValidationError({"internal_channel_id": _(
                    "Check the original channel for %(count)s active requests before changing it. "
                    "Run the review_request_routes command."
                ) % {"count": unresolved}})

        if self.duty_sheet_url:
            from core.signals import importing_configuration
            from core.services.duty.sheet_sync import (
                SheetURLNotAllowed,
                check_sheet_url_live,
                validate_sheet_url,
            )

            try:
                validate_sheet_url(self.duty_sheet_url)
            except SheetURLNotAllowed as exc:
                raise ValidationError({"duty_sheet_url": str(exc)})

            # An unrelated edit must not depend on Google being reachable.
            prior = (
                Team.objects.filter(pk=self.pk).values_list("duty_sheet_url", flat=True).first()
                if self.pk
                else None
            )
            if not importing_configuration() and self.duty_sheet_url != prior:
                err = check_sheet_url_live(self.duty_sheet_url)
                if err:
                    raise ValidationError({"duty_sheet_url": err})

    def save(self, *args, **kwargs):
        from core.services.timing_validation import validate_timing_save

        validate_timing_save(self, update_fields=kwargs.get("update_fields"))
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        # A team label must not invent a command when the prefix is inherited.
        return f"{self.trigger_prefix}{self.trigger}"


class TeamAdmin(models.Model):
    class Meta:
        verbose_name = _("Team admin")
        verbose_name_plural = _("Team admins")
        unique_together = [("team", "slack_user_id")]

    team = models.ForeignKey(
        Team, on_delete=models.CASCADE, related_name="admins", verbose_name=_("Team")
    )
    slack_user_id = models.CharField(max_length=32, verbose_name=_("Slack ID"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created"))

    def __str__(self) -> str:
        return f"{self.team} / {self.slack_user_id}"


class Zone(models.Model):
    class Meta:
        verbose_name = _("Topic")
        verbose_name_plural = _("Topics")
        constraints = [
            UniqueConstraint(
                fields=["team", "intake_path", "name"],
                name="uniq_zone_team_path_name",
                violation_error_message=_(
                    "A topic with this name already exists in this request type."
                ),
            ),
            UniqueConstraint(
                fields=["team", "name"],
                condition=Q(intake_path__isnull=True),
                name="uniq_zone_team_legacy_name",
                violation_error_message=_(
                    "A topic without a request type already has this name in this team."
                ),
            ),
        ]
        ordering = ["team", "sort_order", "name"]

    team = models.ForeignKey(
        Team, on_delete=models.CASCADE, related_name="zones", verbose_name=_("Team")
    )
    name = models.CharField(
        max_length=128,
        verbose_name=_("Name"),
        # Without a hint on the field it's easy to leave an internal note in
        # it — it goes straight into the Slack wizard as typed.
        help_text=_("Shown to the user as a topic or department name in Slack."),
    )
    description = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name=_("Description"),
        help_text=_("Short description below the topic name in Slack."),
    )
    # A domain can override the calendar selected by its request type or team.
    duty_calendar = models.ForeignKey(
        "DutyCalendar",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="zones",
        verbose_name=_("Duty calendar"),
        help_text=_("Leave blank to inherit the calendar from the request type or team."),
    )
    sort_order = models.IntegerField(default=0, verbose_name=_("Sort order"))
    is_active = models.BooleanField(default=True, verbose_name=_("Active"))

    # --- Intake branching: Zone is already a "level 2 domain", so we extend
    # it with a path (level 1) and an outcome, instead of adding a new
    # Outcome entity.
    intake_path = models.ForeignKey(
        "IntakePath",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="zones",
        verbose_name=_("Request type"),
        help_text=_(
            "The request type that contains this topic. Leave empty for a team that uses topics without request types."
        ),
    )
    outcome_type = models.CharField(
        max_length=16,
        choices=ZoneOutcomeType.choices,
        default=ZoneOutcomeType.MIRROR,
        verbose_name=_("Bot action"),
        help_text=_("What the bot does when the user selects this topic."),
    )
    target_channel_id = models.CharField(
        max_length=32,
        blank=True,
        default="",
        verbose_name=_("Slack channel ID for the link"),
        help_text=_(

                "Enter a Slack channel ID, for example C0123ABCDEF, not a URL. Find it at the bottom of the "
                "channel details in Slack. For «Show a channel link», the bot shows a link without posting in "
                "that channel. Put links to documents in the reply text."
        ),
    )
    duty_role = models.SlugField(
        max_length=32,
        blank=True,
        default="",
        verbose_name=_("Duty role"),
        help_text=_(
            "Role in the duty schedule, for example default. Required for «Notify the duty officer»; "
            "that action uses the schedule only. Mirrored requests can also use a calendar fallback."
        ),
    )
    template = models.ForeignKey(
        "IntakeTemplate",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="zones",
        verbose_name=_("Reply template"),
        help_text=_("Reply text for the selected bot action. The template can include the supported variables."),
    )
    # "Departments" (third routing level): a child Zone under a MIRROR
    # domain, inherits the parent's outcome/channel/template and only
    # overrides duty_role. Depth is exactly 1 — the invariant is checked in
    # clean().
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="children",
        verbose_name=_("Parent topic"),
        help_text=_(

                "Select a topic to make this row its department. The department inherits the bot action; its "
                "duty role can be set separately."
        ),
    )

    @property
    def is_department(self) -> bool:
        return self.parent_id is not None

    def save(self, *args, **kwargs):
        """Keep a child zone on the same intake path as its parent."""
        # Cascade a changed path only if this save will actually write it.
        update_fields = kwargs.get("update_fields")
        if update_fields is None and len(args) > 3:
            update_fields = args[3]
        # Django accepts both the field name and its database attribute in update_fields.
        cascade = (
            self.pk is not None
            and self.parent_id is None
            and (
                update_fields is None
                or bool({"intake_path", "intake_path_id"} & set(update_fields))
            )
        )
        previous = (
            Zone.objects.filter(pk=self.pk).values("intake_path_id").first()
            if cascade
            else None
        )
        with transaction.atomic():
            super().save(*args, **kwargs)
            if previous is not None and previous["intake_path_id"] != self.intake_path_id:
                self.children.exclude(intake_path_id=self.intake_path_id).update(
                    intake_path_id=self.intake_path_id
                )

    def clean(self) -> None:
        super().clean()
        # Name/description are rendered as an option's text/description in
        # the intake wizard (intake_wizard.build_zone_step) and — name only —
        # in request_modal._zone_block/_otdel_block (legacy domain/dept UI).
        if self.name:
            _reject_if_over_slack_option_limit(self.name, field="name")
        if self.description:
            _reject_if_over_slack_option_limit(self.description, field="description")
        if self.duty_calendar_id is not None and self.team_id is not None:
            if self.duty_calendar.team_id != self.team_id:  # type: ignore[union-attr]
                raise ValidationError(
                    _("The duty calendar belongs to a different team.")
                )
        if self.intake_path_id is not None and self.team_id is not None:
            if self.intake_path.team_id != self.team_id:  # type: ignore[union-attr]
                raise ValidationError(
                    _("The request type belongs to a different team.")
                )
            if self.is_active and self.intake_path.outcome_type:  # type: ignore[union-attr]
                raise ValidationError(
                    _(
                        "This request type skips topic selection. Clear its bot action before adding active topics."
                    )
                )
        if self.template_id is not None and self.team_id is not None:
            if self.template.team_id != self.team_id:  # type: ignore[union-attr]
                raise ValidationError(
                    _("Choose a reply template from the same team.")
                )
        if self.parent_id is not None:
            if self.parent.parent_id is not None:  # type: ignore[union-attr]
                raise ValidationError(
                    _("A department cannot have its own departments (one level only).")
                )
            if (
                self.parent.team_id != self.team_id  # type: ignore[union-attr]
                or self.parent.intake_path_id != self.intake_path_id  # type: ignore[union-attr]
            ):
                raise ValidationError(
                    _(
                        "A department must belong to the same team and request type as its parent topic."
                    )
                )
            # The MIRROR-only guard below is only checked when the PARENT is
            # re-saved (`self.pk is not None and self.children.exists()`) —
            # a new child under a non-MIRROR domain would slip past it until
            # the parent is re-saved. The same check from the child's side
            # closes that hole on add.
            if self.parent.outcome_type != ZoneOutcomeType.MIRROR:  # type: ignore[union-attr]
                raise ValidationError(
                    _("Departments are only available for the «Create a request» outcome.")
                )
            # Check both directions to prevent a parent and a child from forming a third level.
            if self.pk is not None and self.children.exists():
                raise ValidationError(
                    _(
                        "This topic already has departments. Remove or move them before making it a department."
                    )
                )
        # Guard: departments are only allowed under a domain whose outcome
        # is "create a request" (MIRROR). Other outcomes don't create a
        # Request, so there's nothing to page a department duty officer on.
        if (
            self.parent_id is None
            and self.pk is not None
            and self.outcome_type != ZoneOutcomeType.MIRROR
            and self.children.exists()
        ):
            raise ValidationError(
                _("Departments are only available for the «Create a request» outcome.")
            )
        if (
            self.parent_id is None
            and self.pk is not None
            and self.intake_path_id is not None
            and self.intake_path.outcome_type  # type: ignore[union-attr]
            and self.children.filter(is_active=True).exists()
        ):
            raise ValidationError(
                _(

                        "This request type already has a bot action without topic selection. Clear that action "
                        "before using active departments."
                )
            )
        self._clean_outcome()

    def _clean_outcome(self) -> None:
        """An outcome requires its own minimum set of fields — otherwise it
        silently does nothing or breaks at runtime, and the error only
        surfaces there.

        The rules themselves live in `core.services.intake.outcome_problems`
        (a single source for both this validation and the read-only tree
        preview in the admin) — here we just raise the first problem found.
        """
        from core.services.intake import outcome_problems

        problems = outcome_problems(self)
        if problems:
            raise ValidationError(problems[0])

    def __str__(self) -> str:
        return f"{self.team} / {self.name}"


class Request(models.Model):
    class Meta:
        verbose_name = _("Request")
        verbose_name_plural = _("Requests")
        constraints = [
            UniqueConstraint(
                fields=["source_channel_id", "source_root_ts"],
                condition=Q(status__in=["open", "answered"]),
                name="uniq_active_request_per_thread",
            ),
        ]
        indexes = [
            models.Index(fields=["team", "status"]),
            models.Index(fields=["status", "sla_deadline"]),
            models.Index(fields=["internal_thread_ts"]),
            models.Index(fields=["source_channel_id", "source_root_ts"]),
            models.Index(fields=["team", "created_at"]),
            models.Index(fields=["team", "status", "created_at"]),
            models.Index(fields=["answered_by_user_id"]),
            models.Index(fields=["duty_user_id"]),
            # auto_close_tick filters by team+status+last_activity_at every
            # 15 minutes for every team.
            models.Index(fields=["team", "status", "last_activity_at"]),
        ]

    team = models.ForeignKey(
        Team, on_delete=models.PROTECT, related_name="requests", verbose_name=_("Team")
    )
    zone = models.ForeignKey(
        Zone,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requests",
        verbose_name=_("Topic"),
    )
    intake_path = models.ForeignKey(
        "IntakePath",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requests",
        verbose_name=_("Request type"),
    )

    source_channel_id = models.CharField(
        max_length=32, verbose_name=_("Source channel ID")
    )
    source_root_ts = models.CharField(
        max_length=32, verbose_name=_("Source root ts (thread root)")
    )
    source_invocation_ts = models.CharField(
        max_length=32, verbose_name=_("Source invocation ts (message with !trigger)")
    )
    internal_thread_ts = models.CharField(
        max_length=32, blank=True, default="", verbose_name=_("Internal thread ts")
    )

    # If these identifiers match, the requester and team share a single thread.
    single_channel = models.BooleanField(
        default=False, verbose_name=_("Single-channel mode")
    )

    # Keep live threads on the rules and destination the author agreed to.
    resolution_workflow = models.BooleanField(
        default=False, db_default=False, verbose_name=_("Track requests until resolution")
    )
    internal_channel_id = models.CharField(
        max_length=32, blank=True, default="", db_default="", verbose_name=_("Team channel at creation")
    )
    source_status_ts = models.CharField(
        max_length=32, blank=True, default="", db_default="", verbose_name=_("Source status message")
    )
    share_source_context = models.BooleanField(
        default=True, db_default=True, verbose_name=_("Show original question to team")
    )
    requested_by_user_id = models.CharField(
        max_length=32, blank=True, default="", db_default="", verbose_name=_("Submitted by (Slack ID)")
    )
    question_addition = models.TextField(
        blank=True, default="", db_default="", verbose_name=_("Details added in the form")
    )
    assignee_user_id = models.CharField(
        max_length=32, blank=True, default="", db_default="", verbose_name=_("Current assignee (Slack ID)")
    )
    replacement_user_id = models.CharField(
        max_length=32, blank=True, default="", db_default="", verbose_name=_("Proposed replacement (Slack ID)")
    )
    work_period = models.PositiveIntegerField(default=1, db_default=1, verbose_name=_("Current work period"))
    card_refresh_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Pending Slack update"))
    idle_reminded_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Inactivity reminder"))
    waiting_for = models.CharField(
        max_length=16,
        blank=True,
        default="",
        db_default="",
        choices=[("author", _("Author")), ("partner", _("Partner"))],
        verbose_name=_("Waiting for"),
    )
    next_update_on = models.DateField(null=True, blank=True, verbose_name=_("Next update"))
    resolution_ts = models.CharField(
        max_length=32, blank=True, default="", db_default="", verbose_name=_("Solution message in Slack")
    )
    resolved_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Resolution recorded at"))
    resolved_by_user_id = models.CharField(
        max_length=32, blank=True, default="", db_default="", verbose_name=_("Resolved by (Slack ID)")
    )
    cancellation_reason = models.CharField(
        max_length=16, blank=True, default="", db_default="",
        choices=[("duplicate", _("Duplicate request")), ("withdrawn", _("Request withdrawn"))],
        verbose_name=_("Reason for cancellation"),
    )

    def save(self, *args, **kwargs):
        if self._state.adding and not self.internal_channel_id:
            self.internal_channel_id = self.team.internal_channel_id
        super().save(*args, **kwargs)

    @property
    def team_channel_id(self) -> str:
        # A historic thread ID is valid only in its original channel.
        return self.internal_channel_id

    @property
    def team_thread_ts(self) -> str:
        return self.source_root_ts if self.single_channel else self.internal_thread_ts

    @property
    def owner_id(self) -> str:
        return self.assignee_user_id or self.duty_user_id

    closed_notice_sent_at = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Closed-thread notice sent at")
    )
    closed_notice_channel_id = models.CharField(
        max_length=32, blank=True, default="", verbose_name=_("Closed-thread notice channel")
    )
    closed_notice_ts = models.CharField(
        max_length=32, blank=True, default="", verbose_name=_("Closed-thread notice ts")
    )

    urgency = models.CharField(
        max_length=16,
        choices=RequestUrgency.choices,
        default=RequestUrgency.NORMAL,
        verbose_name=_("Urgency"),
    )
    status = models.CharField(
        max_length=16,
        choices=RequestStatus.choices,
        default=RequestStatus.OPEN,
        verbose_name=_("Status"),
    )

    author_user_id = models.CharField(max_length=32, verbose_name=_("Author (Slack ID)"))
    author_name = models.CharField(
        max_length=128,
        blank=True,
        default="",
        verbose_name=_("Author (name from Slack)"),
    )
    author_department = models.CharField(
        max_length=128,
        blank=True,
        default="",
        verbose_name=_("Author (department)"),
    )
    duty_user_id = models.CharField(
        max_length=32,
        blank=True,
        default="",
        verbose_name=_("Duty officer at creation (Slack ID)"),
    )
    # Frozen for delivery recovery. These people do not acquire owner permissions.
    additional_duty_user_ids = models.JSONField(
        default=list, db_default=[], editable=False, blank=True, verbose_name=_("Also on duty (Slack IDs)"),
    )
    duty_user_name = models.CharField(
        max_length=128,
        blank=True,
        default="",
        verbose_name=_("Duty officer at creation (name)"),
    )
    answered_by_user_id = models.CharField(
        max_length=32,
        blank=True,
        default="",
        verbose_name=_("Answered by (Slack ID)"),
        help_text=_("Who actually sent the answer."),
    )
    first_response_seconds = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Time to first answer (seconds)"),
        help_text=_("Time from request creation to the first answer."),
    )
    last_activity_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Last activity"),
        help_text=_("Used to compute auto-close on inactivity."),
    )
    last_clarify_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Last clarification"),
        help_text=_(

                "When the team last asked the author for clarification. A separate auto-close timer applies "
                "while waiting for a reply."
        ),
    )
    routed_calendar = models.ForeignKey(
        "DutyCalendar",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="requests",
        verbose_name=_("Matched duty calendar"),
        help_text=_("The calendar the duty officer was found in."),
    )

    question_text = models.TextField(verbose_name=_("Question text"))

    sla_deadline = models.DateTimeField(
        null=True, blank=True, verbose_name=_("SLA deadline")
    )
    sla_breach_notified_at = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Breach notification")
    )

    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created"))
    answered_at = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Answered")
    )
    closed_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Closed"))

    @property
    def outcome_label(self) -> str:
        if self.cancellation_reason:
            return str(_("Cancelled"))
        if self.resolved_at:
            return str(RequestStatus.RESOLVED.label)
        return self.get_status_display()

    def __str__(self) -> str:
        return f"#{self.id} ({self.team} / {self.outcome_label})"


class MirrorEvent(models.Model):
    class Meta:
        verbose_name = _("Mirror")
        verbose_name_plural = _("Mirror")
        unique_together = [("request", "direction", "src_ts")]
        indexes = [
            # bolt/handlers/edits.py filters by this pair on EVERY edit/delete
            # of a source message.
            models.Index(fields=["src_channel_id", "src_ts"]),
            models.Index(fields=["dst_ts", "created_at"]),
            models.Index(fields=["files_status", "created_at"]),
            models.Index(fields=["text_status"]),
        ]

    request = models.ForeignKey(
        Request,
        on_delete=models.CASCADE,
        related_name="mirror_events",
        verbose_name=_("Request"),
    )
    direction = models.CharField(
        max_length=24, choices=MirrorDirection.choices, verbose_name=_("Direction")
    )
    src_ts = models.CharField(max_length=32, verbose_name=_("Source ts"))
    dst_ts = models.CharField(max_length=32, verbose_name=_("Destination ts"))
    src_channel_id = models.CharField(
        max_length=32, blank=True, default="", verbose_name=_("Source channel ID")
    )
    dst_channel_id = models.CharField(
        max_length=32, blank=True, default="", verbose_name=_("Destination channel ID")
    )
    text_status = models.CharField(
        max_length=16,
        choices=MirrorTextStatus.choices,
        blank=True,
        default="",
        verbose_name=_("Text status"),
    )
    text_error = models.TextField(blank=True, default="", verbose_name=_("Text error"))
    text_attempts = models.PositiveSmallIntegerField(
        default=0, verbose_name=_("Text delivery attempts")
    )
    # The moment the text claim happens, PENDING→SENDING (claimed in
    # `mirror_pipeline.run_deliver_mirror`). The janitor reclaims a stuck
    # SENDING row by age FROM the claim, not from `created_at` — otherwise a
    # row created long ago but claimed just now would fall into the reclaim
    # window before the worker finishes delivering it (a race → duplicate
    # post). NULL on legacy rows (pre-migration) — the janitor falls back to
    # `created_at` via Coalesce.
    text_sending_at = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Text claim time (PENDING→SENDING)")
    )
    expected_file_ids = models.JSONField(
        default=list,
        blank=True,
        verbose_name=_("Expected source file_id"),
    )
    files_uploaded = models.JSONField(
        default=list,
        blank=True,
        verbose_name=_("Already copied source file_id"),
    )
    file_dst_ts = models.JSONField(
        default=list,
        blank=True,
        verbose_name=_("ts of internal messages with mirrored files"),
    )
    files_status = models.CharField(
        max_length=16,
        choices=MirrorFilesStatus.choices,
        blank=True,
        default="",
        verbose_name=_("Attachments status"),
    )
    files_error = models.TextField(blank=True, default="", verbose_name=_("Attachments error"))
    files_attempts = models.PositiveSmallIntegerField(
        default=0, verbose_name=_("Attachment copy attempts")
    )
    # The moment the files phase claim happens, PENDING→SENDING. Same
    # motivation as `text_sending_at` — reclaim a stuck files SENDING row by
    # age from the claim, not from `created_at`.
    files_sending_at = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Files claim time (PENDING→SENDING)")
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created"))

    def __str__(self) -> str:
        return f"#{self.pk} req={self.request_id} dir={self.direction}"


class BotSettings(models.Model):
    """Installation defaults inherited by teams with no override."""

    class Meta:
        verbose_name = _("Global settings")
        verbose_name_plural = _("Global settings")

    trigger_prefix = models.CharField(
        max_length=8,
        default="!",
        validators=[validate_trigger_prefix],
        verbose_name=_("Trigger prefix"),
    )
    sla_normal_hours = models.PositiveIntegerField(
        default=24, verbose_name=_("Response SLA for normal requests (working hours)")
    )
    sla_urgent_hours = models.PositiveIntegerField(
        default=4, verbose_name=_("Response SLA for urgent requests (working hours)")
    )
    work_day_start = models.CharField(
        max_length=5, default="10:00", verbose_name=_("Work day start")
    )
    work_day_end = models.CharField(
        max_length=5, default="19:00", verbose_name=_("Work day end")
    )
    skip_weekends = models.BooleanField(
        default=True, verbose_name=_("Skip weekends")
    )
    auto_close_hours = models.PositiveIntegerField(
        default=48, verbose_name=_("Auto-close after an answer (hours)")
    )
    auto_close_clarify_hours = models.PositiveIntegerField(
        default=24,
        verbose_name=_("Auto-close while awaiting clarification (hours)"),
        help_text=_(
            "Applies while the team is waiting for the author to clarify the request."
        ),
    )
    retention_days = models.PositiveIntegerField(
        default=90,
        verbose_name=_("Data retention (days)"),
        help_text=_("Global only, not changed per team."),
    )
    rate_limit_per_user_per_min = models.PositiveIntegerField(
        default=10, verbose_name=_("Commands per minute")
    )
    gcal_timeout_sec = models.PositiveIntegerField(
        default=5,
        verbose_name=_("Google Calendar timeout (s)"),
        help_text=_("Global only."),
    )
    slack_department_field_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        verbose_name=_("«Department» field in Slack"),
        help_text=_(
            "Optional. ID of the profile field the author's department is taken "
            "from. In Slack: org admin → Profile field manager → the field → "
            "ID like «Xf0123ABCDEF». Global only."
        ),
    )
    language = models.CharField(
        max_length=8,
        blank=True,
        default="",
        choices=dj_settings.LANGUAGES,
        verbose_name=_("Bot language in Slack"),
        help_text=_(
            "Language of the bot messages in Slack. Empty — falls back to the "
            "BOT_LANGUAGE environment variable. The admin interface language "
            "is switched separately, by the selector in the header."
        ),
    )
    ops_alert_channel_id = models.CharField(
        max_length=32,
        blank=True,
        default="",
        verbose_name=_("Notifications channel Slack ID"),
        help_text=_(

                "Slack channel ID for failure alerts and the weekly digest, for example C0123ABCDEF. Leave "
                "empty to use OPS_ALERT_CHANNEL_ID from the service environment."
        ),
    )
    ops_alerts_enabled = models.BooleanField(
        default=False,
        verbose_name=_("Failure notifications enabled"),
        help_text=_("Failure alerts for background tasks and message delivery, checked hourly."),
    )
    ops_digest_enabled = models.BooleanField(
        default=False,
        verbose_name=_("Weekly digest enabled"),
        help_text=_("Load and SLA digest for all teams — on Mondays."),
    )
    downtime_mode = models.BooleanField(
        default=False,
        verbose_name=_("Downtime mode"),
        help_text=_(

                "While enabled, commands for all teams receive only the message below. The bot does not open "
                "the request form or create and forward new requests."
        ),
    )
    downtime_message = models.TextField(
        default=(
            ":warning: We're experiencing technical issues. Please contact "
            "your support team directly until this is resolved."
        ),
        verbose_name=_("Downtime message"),
        help_text=_(
            "Only the author sees this reply while downtime mode is enabled. Maximum 3000 characters."
        ),
    )
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Updated"))

    def clean(self) -> None:
        super().clean()
        from core.services.hhmm import normalize_hhmm
        from core.services.timing_validation import validate_timing_clean
        from core.services.intake import MAX_TEMPLATE_TEXT_LENGTH

        validate_trigger_prefix(self.trigger_prefix)
        validate_timing_clean(self, global_change=True)
        if self.work_day_start:
            self.work_day_start = normalize_hhmm(self.work_day_start)
        if self.work_day_end:
            self.work_day_end = normalize_hhmm(self.work_day_end)
        # downtime_message renders as-is in chat.postEphemeral text /
        # view-submission errors — this is the one new text field without a
        # length limit alongside the other Slack-option-limited fields. Same
        # Block Kit text limit (`MAX_TEMPLATE_TEXT_LENGTH`) as
        # IntakeTemplate.text above, instead of a silent truncation on
        # Slack's side.
        if self.downtime_message and len(self.downtime_message) > MAX_TEMPLATE_TEXT_LENGTH:
            raise ValidationError(
                {
                    "downtime_message": _(
                        "Longer than the Slack text limit — max %(limit)d "
                        "characters (currently %(length)d)."
                    )
                    % {"limit": MAX_TEMPLATE_TEXT_LENGTH, "length": len(self.downtime_message)}
                }
            )

    def save(self, *args, **kwargs):
        self.pk = 1
        from core.services.timing_validation import validate_timing_save

        validate_timing_save(self, global_change=True, update_fields=kwargs.get("update_fields"))
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> "BotSettings":
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self) -> str:
        return str(_("Global settings"))


class TeamMembership(models.Model):
    """Grant an admin account access to a team."""

    class Meta:
        verbose_name = _("Employee team access")
        verbose_name_plural = _("Employee team access")
        unique_together = [("user", "team")]

    user = models.ForeignKey(
        "auth.User",
        on_delete=models.CASCADE,
        related_name="team_memberships",
        verbose_name=_("Employee"),
    )
    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name=_("Team"),
    )

    def __str__(self) -> str:
        return f"{self.user} → {self.team}"


class TeamGroupMembership(models.Model):
    """Grant team scope to the current members of a Django permission group."""

    class Meta:
        verbose_name = _("Group team access")
        verbose_name_plural = _("Group team access")
        constraints = [
            models.UniqueConstraint(fields=["group", "team"], name="uniq_team_group_membership"),
        ]

    group = models.ForeignKey(
        "auth.Group", on_delete=models.CASCADE, related_name="team_memberships", verbose_name=_("Access group"),
    )
    team = models.ForeignKey(
        Team, on_delete=models.CASCADE, related_name="group_memberships", verbose_name=_("Team"),
    )

    def __str__(self) -> str:
        return f"{self.group} → {self.team}"


class ProcessedEvent(models.Model):
    """A short-lived deduplication key for a Slack event or interaction."""

    class Meta:
        verbose_name = _("Processed event")
        verbose_name_plural = _("Processed events")

    event_key = models.CharField(
        max_length=191, primary_key=True, verbose_name=_("Event key")
    )
    processed_at = models.DateTimeField(
        auto_now_add=True, db_index=True, verbose_name=_("Processed")
    )

    def __str__(self) -> str:
        return self.event_key


class DutyCalendar(models.Model):
    """Calendar used to resolve the on-call person for a role."""

    class Meta:
        verbose_name = _("Duty calendar")
        verbose_name_plural = _("Duty calendars")
        constraints = [
            UniqueConstraint(
                fields=["team"],
                condition=Q(is_default=True),
                name="uniq_one_default_calendar_per_team",
            ),
        ]
        ordering = ["team", "id"]

    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="duty_calendars",
        verbose_name=_("Team"),
    )
    name = models.CharField(max_length=150, verbose_name=_("Name"))
    calendar_id = models.CharField(
        max_length=255,
        verbose_name="Google Calendar ID",
        help_text=_("E.g. c_abc123@group.calendar.google.com"),
    )
    shared_role = models.SlugField(
        max_length=32, blank=True, default="", db_default="", db_index=False, verbose_name=_("Shared role"),
        help_text=_(
            "Enter a role such as default to notify everyone on shift. Leave blank for one person per role per day."
        ),
    )
    is_default = models.BooleanField(
        default=False,
        verbose_name=_("Default calendar"),
        help_text=_("Used when no rule has matched."),
    )
    is_active = models.BooleanField(default=True, verbose_name=_("Active"))

    def save(self, *args, **kwargs):
        if self._state.adding:
            return super().save(*args, **kwargs)
        # Intervals from a previous source must not silently move to a new role or team.
        with transaction.atomic():
            fields = ("team_id", "calendar_id", "shared_role", "is_active")
            old = DutyCalendar.objects.select_for_update().values(*fields).get(pk=self.pk)
            super().save(*args, **kwargs)
            updated = kwargs.get("update_fields")
            if any((not updated or k in updated or (k == "team_id" and "team" in updated))
                   and old[k] != getattr(self, k) for k in fields):
                self.shifts.all().delete()

    def __str__(self) -> str:
        suffix = str(_(" (default)")) if self.is_default else ""
        return f"{self.team} / {self.name}{suffix}"


class DutyMember(models.Model):
    """A member eligible for shifts on one team."""

    class Meta:
        verbose_name = _("Duty officer")
        verbose_name_plural = _("Duty officers")
        constraints = [
            UniqueConstraint(
                fields=["team", "slack_user_id"],
                name="uniq_duty_member_team_slack_user_id",
            ),
        ]
        ordering = ["team", "display_name"]

    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="duty_members",
        verbose_name=_("Team"),
    )
    slack_user_id = models.CharField(max_length=32, verbose_name=_("Slack ID"))
    display_name = models.CharField(
        max_length=150, blank=True, default="", verbose_name=_("Display name")
    )
    is_active = models.BooleanField(default=True, verbose_name=_("Active"))

    def __str__(self) -> str:
        return f"{self.team} / {self.display_name or self.slack_user_id}"


class DutyCalendarShift(models.Model):
    """Time intervals imported from an opt-in shared calendar. The end is exclusive."""

    calendar = models.ForeignKey(DutyCalendar, related_name="shifts", on_delete=models.CASCADE)
    member = models.ForeignKey(DutyMember, on_delete=models.CASCADE)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()

    class Meta:
        constraints = [
            UniqueConstraint(fields=["calendar", "starts_at", "ends_at", "member"], name="uniq_duty_calendar_shift"),
            models.CheckConstraint(condition=Q(ends_at__gt=models.F("starts_at")), name="duty_calendar_positive_shift"),
        ]


class DutyRosterEntrySource(models.TextChoices):

    MANUAL = "manual", _("Manual")
    GCAL = "gcal", _("Google Calendar sync")
    SHEET = "sheet", _("Google Sheets sync")


class DutyRosterEntry(models.Model):
    """One assignment per team, local date and role."""

    class Meta:
        verbose_name = _("Duty shift")
        verbose_name_plural = _("Duty schedule")
        constraints = [
            UniqueConstraint(
                fields=["team", "date", "role"],
                name="uniq_duty_roster_team_date_role",
            ),
        ]
        indexes = [
            models.Index(fields=["team", "role"], name="idx_duty_roster_team_role"),
        ]
        ordering = ["team", "-date", "role"]

    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="duty_roster_entries",
        verbose_name=_("Team"),
    )
    date = models.DateField(verbose_name=_("Date"))
    role = models.SlugField(
        max_length=32,
        default="default",
        verbose_name=_("Duty role"),
        help_text=_(

                "Role identifier, for example «sos» for emergencies or «day» for the day shift. «default» is "
                "the regular duty role."
        ),
    )
    member = models.ForeignKey(
        DutyMember,
        on_delete=models.CASCADE,
        related_name="roster_entries",
        verbose_name=_("Duty officer"),
    )
    source = models.CharField(
        max_length=16,
        choices=DutyRosterEntrySource.choices,
        default=DutyRosterEntrySource.MANUAL,
        verbose_name=_("Source"),
        help_text=_(

                "Manual shifts are not changed by synchronization. Calendar and Sheets synchronization each "
                "create, update and delete only shifts from their own source."
        ),
    )

    def clean(self) -> None:
        super().clean()
        if self.member_id is not None and self.team_id is not None:
            if self.member.team_id != self.team_id:  # type: ignore[union-attr]
                raise ValidationError(_("The duty member belongs to a different team."))

    def __str__(self) -> str:
        return f"{self.team} / {self.date} / {self.role}: {self.member}"


class IntakePath(models.Model):
    """Level 1 of the intake wizard: "what's your question".

    Per-team — content, not code: teams set up their own paths in the admin.
    `is_urgent_flow` marks branches with the shortest possible customer
    journey ("Report a problem" — 2 clicks to a duty-officer mention, no
    questionnaire).

    "Intake paths" turned out to be a confusing name — unclear what to
    actually set up. In the UI the model is called "Request type" /
    "Request types" (verbose_name below) — the technical class/related_name
    (`IntakePath`/`intake_paths`) was left as-is to avoid a table-rename
    migration.
    """

    class Meta:
        verbose_name = _("Request type")
        verbose_name_plural = _("Request types")
        unique_together = [("team", "name")]
        ordering = ["team", "sort_order", "name"]

    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="intake_paths",
        verbose_name=_("Team"),
    )
    name = models.CharField(
        max_length=128,
        verbose_name=_("Name"),
        help_text=_("Request type name shown at the first step in Slack."),
    )
    description = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name=_("Description"),
        help_text=_("Short description below the request type name in Slack."),
    )
    sort_order = models.IntegerField(default=0, verbose_name=_("Sort order"))
    is_active = models.BooleanField(default=True, verbose_name=_("Active"))
    is_urgent_flow = models.BooleanField(
        default=False,
        verbose_name=_("Urgent by default"),
        help_text=_(

                "For «Create a request», selects «Urgent» in the request form. The user can turn it off. Does "
                "not affect actions that do not create a request."
        ),
    )
    outcome_type = models.CharField(
        max_length=16,
        choices=ZoneOutcomeType.choices,
        blank=True,
        default="",
        verbose_name=_("Bot action without topic selection"),
        help_text=_(

                "Optional. Select an action to skip topic selection for this request type. Leave empty to let "
                "the user choose a topic."
        ),
    )
    target_channel_id = models.CharField(
        max_length=32,
        blank=True,
        default="",
        verbose_name=_("Slack channel ID for the link"),
        help_text=_(

                "Enter a Slack channel ID, for example C0123ABCDEF, not a URL. Find it at the bottom of the "
                "channel details in Slack. For «Show a channel link», the bot shows a link without posting in "
                "that channel. Put links to documents in the reply text."
        ),
    )
    duty_role = models.SlugField(
        max_length=32,
        blank=True,
        default="",
        verbose_name=_("Duty role"),
        help_text=_(
            "Role in the duty schedule, for example default. Required for «Notify the duty officer»; "
            "that action uses the schedule only. Mirrored requests can also use a calendar fallback."
        ),
    )
    duty_calendar = models.ForeignKey(
        "DutyCalendar",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="intake_paths",
        verbose_name=_("Duty calendar"),
        help_text=_("Leave blank to use the team’s default calendar."),
    )
    template = models.ForeignKey(
        "IntakeTemplate",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="intake_paths",
        verbose_name=_("Reply template"),
        help_text=_("Reply text for the selected bot action. The template can include the supported variables."),
    )

    def clean(self) -> None:
        super().clean()
        if self.name:
            # Without a direct outcome, the path leads to step 2 of the
            # wizard — the same name is duplicated in the `title.text` of
            # the domain modal (`intake_wizard.build_zone_step`), which has
            # a tighter Slack limit (24) than option text (75). Check this
            # first — it's the narrower condition on the same field.
            if not self.outcome_type:
                from core.services.intake import MAX_MODAL_TITLE_LENGTH

                if len(self.name) > MAX_MODAL_TITLE_LENGTH:
                    raise ValidationError(
                        {
                            "name": _(

                                    "Shorten the name to %(limit)d characters (currently %(length)d), or choose"
                                    " a bot action without topic selection. Slack uses this name as the title "
                                    "of the topic selection window."
                            )
                            % {
                                "limit": MAX_MODAL_TITLE_LENGTH,
                                "length": len(self.name),
                            }
                        }
                    )
            _reject_if_over_slack_option_limit(self.name, field="name")
        if self.description:
            _reject_if_over_slack_option_limit(self.description, field="description")
        if self.duty_calendar_id is not None and self.team_id is not None:
            if self.duty_calendar.team_id != self.team_id:  # type: ignore[union-attr]
                raise ValidationError(
                    _("The duty calendar belongs to a different team.")
                )
        if self.template_id is not None and self.team_id is not None:
            if self.template.team_id != self.team_id:  # type: ignore[union-attr]
                raise ValidationError(
                    _("Choose a reply template from the same team.")
                )
        if self.pk is not None and self.outcome_type:
            if self.zones.filter(is_active=True).exists():
                raise ValidationError(
                    _(
                        "This request type has active topics. Clear its bot action or deactivate the topics."
                    )
                )
        self._clean_outcome()

    def _clean_outcome(self) -> None:
        from core.services.intake import outcome_problems

        problems = outcome_problems(self)
        if problems:
            raise ValidationError(problems[0])

    def __str__(self) -> str:
        return f"{self.team} / {self.name}"


class IntakeTemplate(models.Model):
    """Reusable message for the end of an intake route."""

    class Meta:
        verbose_name = _("Reply template")
        verbose_name_plural = _("Reply templates")
        unique_together = [("team", "key")]
        ordering = ["team", "key"]

    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="intake_templates",
        verbose_name=_("Team"),
    )
    key = models.SlugField(
        max_length=64,
        verbose_name=_("Key"),
        help_text=_(
            "Internal name for finding the template in the list. Users see the reply text, not this name."
        ),
    )
    text = models.TextField(
        verbose_name=_("Reply text"),
        help_text=_(

                "Reply shown to the user. Supported variables: {duty_mention}, {channel_link}, {user}. Other "
                "variable names are rejected when saving. Paste links to documents or boards directly into this"
                " text."
        ),
    )

    def clean(self) -> None:
        super().clean()
        from core.services.intake import (
            MAX_TEMPLATE_TEXT_LENGTH,
            validate_link_template,
            validate_template_placeholders,
        )

        # The outcome text renders in an ephemeral reply to the user — cap it
        # at the shared Block Kit text limit instead of silently truncating.
        if self.text and len(self.text) > MAX_TEMPLATE_TEXT_LENGTH:
            raise ValidationError(
                {
                    "text": _(
                        "Longer than the Slack text limit — max %(limit)d "
                        "characters (currently %(length)d)."
                    )
                    % {"limit": MAX_TEMPLATE_TEXT_LENGTH, "length": len(self.text)}
                }
            )
        from core.signals import importing_configuration

        validate_template_placeholders(self.text)
        if not importing_configuration():
            validate_link_template(self)

    def __str__(self) -> str:
        # Cheap to add: a text preview right in the "Outcome template"
        # dropdown on the Zone form — the operator sees the start of the
        # actual reply, not just the technical key.
        preview = self.text[:80] + ("…" if len(self.text) > 80 else "")
        return f"{self.team} / {self.key} — {preview}"


class IntakeOutcomeLog(models.Model):
    """Record routes that finish without opening a request."""

    class Meta:
        verbose_name = _("Instant reply")
        verbose_name_plural = _("Instant replies")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["team", "created_at"]),
        ]

    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="intake_outcome_logs",
        verbose_name=_("Team"),
    )
    intake_path = models.ForeignKey(
        IntakePath,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="outcome_logs",
        verbose_name=_("Request type"),
    )
    zone = models.ForeignKey(
        Zone,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="outcome_logs",
        verbose_name=_("Topic"),
    )
    outcome_type = models.CharField(
        max_length=16,
        choices=ZoneOutcomeType.choices,
        verbose_name=_("Bot action"),
    )
    # slack_user_id is intentionally outside core.tasks.retention_tick,
    # unlike Request.author_user_id, duty_user_id, and answered_by_user_id.
    # It supports aggregate routing analytics for instant outcomes (who
    # receives them and how often), the same trade-off as
    # Request.author_department (an analytical field, not PII text).
    slack_user_id = models.CharField(
        max_length=32, verbose_name=_("Author (Slack ID)")
    )
    source_channel_id = models.CharField(
        max_length=32, blank=True, default="", verbose_name=_("Request channel Slack ID")
    )
    message_ts = models.CharField(
        max_length=32,
        blank=True,
        default="",
        verbose_name=_("Message ts"),
        help_text=_("Slack timestamp of the message that opened request routing, if known."),
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created"))

    def __str__(self) -> str:
        return f"{self.team} / {self.get_outcome_type_display()} / {self.slack_user_id}"


class OIDCIdentity(models.Model):
    """Bind an account to the provider's issuer and subject."""

    class Meta:
        verbose_name = _("OIDC identity")
        verbose_name_plural = _("OIDC identities")
        constraints = [
            UniqueConstraint(fields=["issuer", "sub"], name="uniq_oidc_identity_issuer_sub"),
        ]

    user = models.ForeignKey(
        "auth.User",
        on_delete=models.CASCADE,
        related_name="oidc_identities",
        verbose_name=_("Employee"),
    )
    issuer = models.CharField(max_length=255, verbose_name=_("Issuer (iss claim)"))
    sub = models.CharField(max_length=255, verbose_name=_("Subject (sub claim)"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created"))

    def __str__(self) -> str:
        return f"{self.user} ← {self.issuer}:{self.sub}"


class RequestEpisodeKind(models.TextChoices):
    INITIAL = "initial", _("Opened")
    REOPEN = "reopen", _("Reopened")


class RequestEpisode(models.Model):
    """A period during which a request was open, with its own deadline."""

    class Meta:
        verbose_name = _("Work period")
        verbose_name_plural = _("Work periods")
        ordering = ["request", "seq"]
        constraints = [
            models.UniqueConstraint(
                fields=["request", "seq"], name="uniq_episode_seq_per_request"
            ),
        ]

    request = models.ForeignKey(
        Request,
        on_delete=models.CASCADE,
        related_name="episodes",
        verbose_name=_("Request"),
    )
    seq = models.PositiveIntegerField(verbose_name=_("Number"))
    kind = models.CharField(
        max_length=16,
        choices=RequestEpisodeKind.choices,
        verbose_name=_("Kind"),
    )
    started_at = models.DateTimeField(verbose_name=_("Started"))
    sla_deadline = models.DateTimeField(
        null=True, blank=True, verbose_name=_("SLA deadline")
    )
    actor_user_id = models.CharField(
        max_length=32, blank=True, default="", verbose_name=_("Reopened by")
    )
    ended_at = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Ended")
    )
    end_reason = models.CharField(max_length=32, blank=True, default="", verbose_name=_("End reason"))
    ended_by_user_id = models.CharField(
        max_length=32, blank=True, default="", db_default="", verbose_name=_("Ended by (Slack ID)")
    )
    resolution_ts = models.CharField(
        max_length=32, blank=True, default="", db_default="", verbose_name=_("Solution message in Slack")
    )
    first_response_at = models.DateTimeField(null=True, blank=True, verbose_name=_("First reply"))
    breach_notified_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Breach notification"))

    def __str__(self) -> str:
        return f"#{self.request_id} · {self.seq} · {self.get_kind_display()}"


class RequestHandover(models.Model):
    """Accepted changes of responsibility, including assignment to an unstaffed request."""

    request = models.ForeignKey(Request, related_name="handovers", on_delete=models.CASCADE)
    work_period = models.PositiveIntegerField()
    previous_user_id = models.CharField(max_length=32, blank=True)
    assignee_user_id = models.CharField(max_length=32)
    accepted_at = models.DateTimeField(auto_now_add=True)


class ResolutionDelivery(models.Model):
    """In-flight send. No message body or file content is stored."""

    request = models.OneToOneField(Request, related_name="delivery", on_delete=models.CASCADE)
    work_period = models.PositiveIntegerField()
    actor_user_id = models.CharField(max_length=32)
    is_solution = models.BooleanField(default=True)
    waiting_for = models.CharField(max_length=16, blank=True, default="")
    next_update_on = models.DateField(null=True)
    message_ts = models.CharField(max_length=32, blank=True, default="")
    remaining_file_ids = models.JSONField(default=list)
    claimed_at = models.DateTimeField(null=True)
    uncertain = models.BooleanField(default=False)


class SLANotificationReceipt(models.Model):
    """One notification per destination and work period; never store message content."""

    class Status(models.TextChoices):
        PENDING = "pending", _("Pending")
        SENDING = "sending", _("Sending")
        RETRY = "retry", _("Retry scheduled")
        SENT = "sent", _("Confirmed")
        UNCERTAIN = "uncertain", _("Delivery unconfirmed")
        FAILED = "failed", _("Declined")

    request = models.ForeignKey(Request, related_name="sla_notifications", on_delete=models.CASCADE)
    work_period = models.PositiveIntegerField()
    recipient = models.CharField(max_length=8, choices=[("team", _("Team")), ("author", _("Author"))])
    deadline = models.DateTimeField()
    channel_id = models.CharField(max_length=32)
    thread_ts = models.CharField(max_length=32)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    claimed_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    message_ts = models.CharField(max_length=32, blank=True, default="")
    error_code = models.CharField(max_length=80, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["request", "work_period", "recipient"], name="uniq_sla_notification_recipient",
            ),
        ]
        indexes = [models.Index(fields=["status", "claimed_at"], name="sla_notification_status_idx")]


class SLANotificationScan(models.Model):
    """Durable position in the ordered overdue queue, independent of worker restarts."""

    key = models.CharField(max_length=16, primary_key=True, default="sla")
    deadline = models.DateTimeField(null=True)
    request_id = models.BigIntegerField(default=0)
