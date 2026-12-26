# Operating Portal

[Run the local example](QUICKSTART.md) first. Compose serves the admin and
health endpoints on loopback. A deployed service also needs private access
to PostgreSQL and Redis, a way to store secrets and backups, and outbound
HTTPS and WebSocket access to Slack.

## Before opening the admin

1. Keep the admin private until you have [created the first administrator](QUICKSTART.md#start-locally).
   With no superuser, the first visitor to `/admin/first-run/` can create one.
2. For a network deployment, put the admin behind an HTTPS proxy under
   your control. Set `DEBUG=False`, list the actual hostnames in
   `ALLOWED_HOSTS` and list full HTTPS origins in `CSRF_TRUSTED_ORIGINS`.
   Have the proxy set `X-Forwarded-Proto` itself. Block direct access to
   the application port. Public hostnames enable HTTPS redirects and HSTS,
   including subdomains.
3. Store the application secret, database and Redis passwords, and Slack
   tokens outside Git. Keep `SECRET_KEY` stable across services and
   restarts. The [template](../.env.template) lists the local defaults.
4. Limit the bot's channel memberships. A private team channel is a real
   audience for submitted text, replies and files. Check the route and
   duty schedule before enabling **Accept requests**.

## Admin access

A Slack duty assignment and an admin login serve different purposes.
Assigning a shift does not grant access to the admin.

A superuser can create the optional **Observer** and **Team lead** groups
with `docker compose exec admin python manage.py ensure_default_groups`.
The command adds the predefined permissions to those groups if they already
exist. Review group membership first.

1. In **Team access → Employee accounts and permissions**, open or create
   the account. Enable **Active** and **Staff status**. Add it to a group
   with the required permissions, or set individual permissions.
2. In **Team access**, select the team. Use **Grant group access** or
   **Grant employee access**. Permissions determine what someone can do.
   A team grant determines where they can do it.
3. Choose the account under **Check employee access**. For example,
   an Observer with access to `helpdesk` can view requests but cannot
   edit team settings. Permissions apply across all teams the account
   can access.

Direct and group grants add up. Check both when revoking access.
Superusers can see every team. [Set up single sign-on](SSO_OIDC.md).

## Health checks

| Check | What success means |
| --- | --- |
| Admin `:8080/healthz` | The web process responds. |
| Admin `:8080/readyz` | The web process can reach Redis. |
| Bolt `:7070/healthz` | The Socket Mode client is connected. |
| Bolt `:7070/readyz` | The socket is connected and Redis responds. |
| `docker compose exec admin make healthcheck` | PostgreSQL and Redis respond. |

A healthy HTTP probe returns 204. Keep one Bolt listener per Slack app
and one scheduler. Check their status with `docker compose --profile slack ps`.
For the background processes, run `make alive-worker` in `celery-worker`
and `make alive-beat` in `celery-scheduler`. These check local heartbeat files.

## Troubleshooting

| Symptom | First check |
| --- | --- |
| No prompt in Slack | Open **Teams → Check connection**. Verify the exact command prefix, **Accept requests**, the bot's membership in both channels and the Bolt connection. |
| The wrong person is on duty | Match the route's duty role to today's assignment in the team's time zone. A manual replacement takes precedence. |
| An answer appears to be missing | Check the original thread, then look up the request in **Requests** and delivery attempts in **Mirror** before retrying. |
| Reminders stopped | Check worker and scheduler heartbeats, Redis access, working hours and the team's deadline mode. |

```sh
docker compose --profile slack logs --since 30m bolt celery-worker celery-scheduler
```

For a missed message, use the channel ID and Slack message timestamp
(`event_ts`). A reply also has a parent timestamp (`thread_ts`).
Look for receipt, dispatch and the handler's result. **Events** holds
short-lived keys used to suppress duplicates. An empty list cannot tell
you whether the socket received a message.

## Data and retention

PostgreSQL stores configuration, request content, user identifiers, work
periods and delivery state. Redis carries queued work, short-lived drafts
and cached settings. Restrict both services and protect backups and logs.

`RETENTION_DAYS` defaults to 90. The cleanup task clears question text
and selected identity fields on old closed requests, removes their old
delivery records and keeps timing data. It also clears old free text on
open requests tracked to a solution. This is partial cleanup. Messages and
files in Slack, backups and container logs have their own retention policies.
Duplicate-event keys are eligible for deletion after 24 hours.

To keep history, turn off **Accept requests**. Deleting a team after its
requests close also removes its closed history following confirmation.

## Updates

Back up PostgreSQL and verify that you can restore it. Keep the previous
image and configuration. Review migrations and manifest changes. Test an
upgrade on a copy before scheduling the change.

For a small Compose installation, stop application processes during the
change. Keep the database volume. Run the following from the updated
checkout with the original `.env` and Compose project name.

```sh
docker compose --profile slack stop bolt celery-worker celery-scheduler admin
docker compose up --build -d --wait admin
docker compose exec admin make healthcheck
docker compose --profile slack up -d
```

Compose runs migrations before starting the admin. Check a sample request
after the update. If a migration prevents an older version from running,
restore the matching backup in a separate database before switching back.
Plan how to reconcile requests received after the backup.

[Example Kubernetes manifests](../deploy/reference/README.md) · [Architecture](ARCHITECTURE.md) · [Back to Portal](../README.md)

