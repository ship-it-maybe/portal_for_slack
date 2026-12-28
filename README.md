# Portal for Slack

[![CI](https://github.com/ship-it-maybe/portal_for_slack/actions/workflows/ci.yml/badge.svg)](https://github.com/ship-it-maybe/portal_for_slack/actions/workflows/ci.yml)
[![Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-34556e.svg)](LICENSE)

Portal is a self-hosted Slack help desk for IT and internal support teams.
People ask for help in the channels they already use. The bot brings each
request into a separate thread in your private support channel. Your
team can discuss it there and send the answer back to the original thread.

[![Maya asks for folder access. Leo sends the solution. Sam’s note about the budget stays in the private channel.](docs/media/poster.png)](docs/DEMO.md)

[Follow a request (30s)](docs/DEMO.md) · [Configure three routes (45s)](docs/ROUTING_DEMO.md) · [Set up a team](docs/QUICKSTART.md)

## How it works

- **Route requests.** Invite the bot to several channels and use the same
  command, such as `!helpdesk`, in each one. [Try the setup](docs/QUICKSTART.md#route-several-channels-to-one-team).
- **Assign an owner.** [Schedule one person](docs/USER_GUIDE.md#assign-the-person-on-duty)
  or [notify everyone on shift](docs/USER_GUIDE.md#cover-overlapping-shifts) with one owner.
  [Set deadlines](docs/USER_GUIDE.md#set-deadlines-and-working-hours) in working hours.
- **Control the reply.** The form explains which messages and files the team
  receives. Discuss a request in the private channel, then choose what to
  send back. [See who can read what](docs/USER_GUIDE.md#who-can-read-what).

If everyone already works in [one channel](docs/USER_GUIDE.md#use-one-channel),
Portal can track a request in place. For common questions, a route can
show a saved reply, point to another channel or call the people on duty.

## Try the admin without Slack

[Clone the repository](docs/QUICKSTART.md#start-locally), then run these
commands from its root with Python 3 and Docker Compose v2.

```sh
python examples/init_env.py
docker compose up --build -d --wait admin
```

On that computer, [create the first administrator](http://127.0.0.1:8080/admin/first-run/),
then [preview a request with sample IDs](docs/QUICKSTART.md#preview-a-request).
The admin listens on your machine. To take requests, connect one Slack app
using Socket Mode. This connection needs no public webhook.

## Run your own

- [Connect Slack](docs/QUICKSTART.md#connect-slack) and [send a test question](docs/QUICKSTART.md#send-a-test-question).
- [Use Portal](docs/USER_GUIDE.md) to reply, hand off work and reopen a request.
- [Grant team access](docs/SELF_HOSTING.md#admin-access) or [configure single sign-on](docs/SSO_OIDC.md).
- [Operate the service](docs/SELF_HOSTING.md) and [troubleshoot delivery](docs/SELF_HOSTING.md#troubleshooting).
- [Follow a request through the code](docs/ARCHITECTURE.md) or [run the tests](docs/CONTRIBUTING.md#run-the-tests).

[Report a vulnerability privately](docs/SECURITY.md) · [Apache 2.0](LICENSE) · [Third-party notices](NOTICE)
