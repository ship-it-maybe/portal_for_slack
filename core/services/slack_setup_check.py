"""Check Slack access from the admin using read-only API calls."""

from __future__ import annotations

from dataclasses import dataclass

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from slack_sdk.errors import SlackApiError

_CALL_TIMEOUT_SEC = 5

_INVITE_HINT = gettext_lazy(
    "Invite the bot: type `/invite @portal-for-slack` in the channel."
)


@dataclass(frozen=True)
class ConnectivityResult:

    ok: bool
    auth_ok: bool
    auth_message: str
    channel_ok: bool
    channel_message: str
    bot_user: str = ""


def run_connectivity_check(internal_channel_id: str) -> ConnectivityResult:
    from core.slack_client import slack_client

    auth_ok = False
    bot_user = ""
    try:
        resp = slack_client.auth_test(timeout=_CALL_TIMEOUT_SEC)
        bot_user = resp.get("user") or resp.get("user_id") or ""
        auth_ok = True
        auth_message = (
            _("Slack accepted the token for bot @%(user)s.") % {"user": bot_user}
            if bot_user
            else _("Slack accepted the bot token.")
        )
    except SlackApiError as exc:
        err = exc.response.get("error") if exc.response else str(exc)
        auth_message = _(
            "Slack rejected the token (%(err)s). Check SLACK_OAUTH_TOKEN in "
            "the service settings."
        ) % {"err": err}
    except Exception:  # noqa: BLE001
        auth_message = _(
            "Slack didn't respond in time. Check the network and retry the check."
        )

    channel_ok = False
    if not internal_channel_id:
        channel_message = _(
            "Enter the team channel Slack ID above before checking the channel."
        )
    elif not auth_ok:
        channel_message = _(
            "Channel check skipped — fix the token first."
        )
    else:
        try:
            resp = slack_client.conversations_info(
                channel=internal_channel_id, timeout=_CALL_TIMEOUT_SEC
            )
            ch = resp.get("channel") or {}
            if ch.get("is_member"):
                name = ch.get("name")
                channel_ok = True
                channel_message = (
                    _("Channel found (#%(name)s), the bot is invited.")
                    % {"name": name}
                    if name
                    else _("Channel found, the bot is invited.")
                )
            else:
                channel_message = _("Channel found, but the bot is not in it. %(hint)s") % {
                    "hint": _INVITE_HINT
                }
        except SlackApiError as exc:
            err = exc.response.get("error") if exc.response else str(exc)
            if err == "channel_not_found":
                channel_message = _(

                        "Slack could not find this channel. Check its ID, for example C0123ABCDEF, in the "
                        "channel details. Invite the bot if the channel is private."
                )
            else:
                channel_message = _(
                    "Slack returned an error (%(err)s) while checking the channel."
                ) % {"err": err}
        except Exception:  # noqa: BLE001
            channel_message = _(
                "Slack didn't respond in time while checking the channel. "
                "Retry the check."
            )

    return ConnectivityResult(
        ok=auth_ok and channel_ok,
        auth_ok=auth_ok,
        auth_message=auth_message,
        channel_ok=channel_ok,
        channel_message=channel_message,
        bot_user=bot_user,
    )
