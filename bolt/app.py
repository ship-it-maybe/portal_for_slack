from core.slack_app import App
from core.slack_client import slack_client
from core.slack_retry import configure_slack_retries

configure_slack_retries(slack_client)

# Socket Mode authenticates the connection with the app token.
app = App()
