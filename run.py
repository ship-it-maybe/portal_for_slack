import logging
import os
from pathlib import Path
from importlib.metadata import version

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

from slack_bolt.adapter.socket_mode import SocketModeHandler  # noqa: E402
from slack_sdk.errors import SlackApiError  # noqa: E402

logger = logging.getLogger("support_comms.run")


def _check_slack_auth() -> None:
    """Verify the bot token before accepting events."""
    from core.slack_client import slack_client

    try:
        resp = slack_client.auth_test()
        logger.info(
            "Slack auth OK: team=%s bot_user=%s",
            resp.get("team"),
            resp.get("user_id"),
        )
    except SlackApiError as exc:
        err = exc.response.get("error") if exc.response else str(exc)
        if err == "invalid_auth":
            logger.critical(
                "ALERT: Slack invalid_auth — SLACK_OAUTH_TOKEN is not valid; the bot "
                "cannot serve any request. Check the secrets."
            )
        else:
            logger.error("Slack auth.test failed: %s", err)
    except Exception as exc:  # noqa: BLE001
        logger.error("Slack auth.test error: %s", exc)


if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")

    import django

    django.setup()

    from bolt.app import app
    from core.health import bolt_readiness, run_health_server
    from core.slack_diagnostics import observe_socket

    logger.info("Bolt runtime started slack_sdk=%s slack_bolt=%s", version("slack-sdk"), version("slack-bolt"))
    handler = SocketModeHandler(
        app, os.environ["SLACK_APP_TOKEN"], logger=logging.getLogger("slack_sdk.socket_mode")
    )
    observe_socket(handler.client)

    def _ws_alive() -> bool:
        client = getattr(handler, "client", None)
        return bool(client and client.is_connected())

    # readiness = WS connected + Redis (see core.health.bolt_readiness for why
    # DB is deliberately excluded); liveness = WS state.
    run_health_server(
        liveness=_ws_alive,
        readiness=lambda: bolt_readiness(_ws_alive()),
    )

    _check_slack_auth()

    handler.start()
