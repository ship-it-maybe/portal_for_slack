# Operating Portal

[Run the local example](QUICKSTART.md) first. Compose serves the admin and
health endpoints on loopback. A deployed service also needs private access
to PostgreSQL and Redis, a way to store secrets and backups, and outbound
HTTPS and WebSocket access to Slack.

[Admin access](#admin-access) · [Defaults](#team-defaults) · [Duty roster](#import-a-duty-roster) · [Health checks](#health-checks) · [Troubleshooting](#troubleshooting) · [Retention](#data-and-retention) · [Configuration](#transfer-team-settings) · [Updates](#updates)

## Before opening the admin

1. Keep the admin private until you have [created the first administrator](QUICKSTART.md#create-the-first-administrator).
   With no superuser, the first visitor to `/admin/first-run/` can create one.
2. For a network deployment, put the admin behind an HTTPS proxy under
   your control. Set `DEBUG=False`, leave `DEV_INSECURE` unset, list the actual hostnames in
   `ALLOWED_HOSTS` and list full HTTPS origins in `CSRF_TRUSTED_ORIGINS`.
   Have the proxy discard untrusted forwarded headers and set
   `X-Forwarded-Proto` and the host itself. Block direct access to
   the application port. Public hostnames enable HTTPS redirects and HSTS,
   including subdomains.
3. Store the application secret, database and Redis passwords, and Slack
   tokens outside Git. Keep `SECRET_KEY` stable across services and
   restarts. The [template](../.env.template) lists the local defaults.
4. Limit the bot's channel memberships. A private team channel is a real
   audience for submitted text, replies and files. Check the route and
   [duty schedule](USER_GUIDE.md#assign-the-person-on-duty) before enabling
   **Accept requests**. Review the [Django deployment checklist](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/).

## Admin access

A Slack duty assignment and an admin login serve different purposes.
Assigning a shift does not grant access to the admin.

A superuser can create the optional **Observer** and **Team lead** groups
with `docker compose exec admin python manage.py ensure_default_groups`.
The command adds the predefined permissions to those groups if they already
exist. Review group membership first.

1. As a superuser, open **Team access → Employee accounts and permissions**.
   Open the account or create one and reopen it. Enable **Active** and
   **Staff status**. Give it the required permissions directly or through
   a group. To set up a group, use **Access groups and permissions**.
2. Return to **Team access**, select the team and click **Open team**.
   For one person, select them under **Employees** and click **Grant employee
   access**. For a group, select it under **Groups** and click **Grant group
   access**.
3. Under **Check employee access**, choose the employee and click
   **Check access**. Verify both the team and permitted actions. For example,
   an Observer with access to `helpdesk` can view requests but cannot
   edit team settings. Permissions apply across all teams the account
   can access.

Direct and group grants add up. Check both when revoking access.
Superusers can see every team. [Set up single sign-on](SSO_OIDC.md).

## Team defaults

Use **General bot settings → SLA and working hours** for common deadlines.
A value on the team takes priority. For fields that allow inheritance,
the team form shows the effective value and its source. The server
configuration supplies the fallback when there is no saved setting.

On a fresh installation, normal requests get 24 working hours and urgent
requests get 4. The working day runs from 10:00 to 19:00 and skips
weekends. Check the team's time zone and [calculate an example](USER_GUIDE.md#set-deadlines-and-working-hours).
[Automatic closing](USER_GUIDE.md#automatic-closing) uses elapsed hours.

On the first migration, Portal saves timing defaults from the environment,
including `AUTO_CLOSE_CLARIFY_HOURS` (24 hours by default). To change them
later, edit **General bot settings**. Editing `.env` and restarting the
containers leaves saved values in place.

A channel change applies to new requests. Keep the bot in the old
channel until its conversations finish. If Portal can't identify the
original destination of an active request, [review its card](#check-a-missing-card)
before changing the team channel.

## Import a duty roster

For one shift, [assign a person manually](USER_GUIDE.md#assign-the-person-on-duty).
For several, open **Duty schedule** for the team.

1. Add the people under **Duty officers**. Copy the [sample CSV](../examples/duty-roster-example.csv)
   and save it as UTF-8. Keep the `date` and `role` columns. An empty
   role cell means `default`. Use the role key from the route, up to 32
   ASCII letters, digits, hyphens or underscores.
2. Use one row per date and role. Enter the active officer's `slack_user_id`
   or a `display_name` that identifies just one active officer on the team.
3. Under **CSV import**, select the file. Leave **Validate without saving**
   checked and click **Import**. Review the existing officer, replacement
   and source for each change. Fix any errors. A rejected file changes no
   shifts.
4. Select the file again, clear **Validate without saving** and click
   **Import**. Check **Schedule** and **Who is on duty today**. CSV updates
   manual assignments. To override a shift imported from Google, use the
   assignment form in the schedule.

For hourly updates, [connect Google Calendar](#connect-google-calendar)
or [connect Google Sheets](#connect-google-sheets). Use Calendar for
overlapping shifts. Use Sheets for one person per role and date.

### Connect Google Calendar

1. [Enable the Calendar API](https://developers.google.com/workspace/guides/enable-apis) and
   [connect a Google user](#connect-a-google-user) with
   [read-only calendar access](https://developers.google.com/workspace/calendar/api/auth).
   Share the calendar with that user. Choose **See all event details**
   so Portal can read the contact in each description.
2. In Google Calendar on a computer, open the calendar's **Settings and
   sharing → Integrate calendar**. Copy the [Calendar ID](https://support.google.com/calendar/answer/44105?hl=en).
   A shared calendar ID often ends in `@group.calendar.google.com`.
   A browser URL or an iCal address won't work.
3. In **Duty schedule → Schedule sources and connection → Google Calendar**,
   choose **Connect or edit Calendar sources**. Enter a name and paste
   the ID into **Google Calendar ID**. Select **Active**. For a single
   calendar, select **Default calendar** too. Check the team's time zone.
4. Choose how to read the events, save the calendar and
   [test the import](#check-and-apply-a-schedule).

| Coverage | Shared role | What to put in each event |
| --- | --- | --- |
| [Overlapping shifts or handoffs](USER_GUIDE.md#cover-overlapping-shifts) | Role from the route, such as `desk` | One event per person. Put their Slack member ID or email in the description. Set the start and end on the event itself. Any title works. |
| One person per role per day | Leave blank | Put the contact on the first line of the description and `role: desk` on the next. Two events for the same date and role stop the import, even if their hours differ. |

Use `default` for a route with no role. In daily mode, a `role:` line
overrides the event title. Without that line, `Duty 1` becomes `duty-1`
and a blank title becomes `default`. For a shared role, omit the line or
make it match the calendar. Use a Slack member ID if email lookup is
unavailable.

Changing the calendar ID, changing its shared role or deactivating it
clears that calendar's saved intervals. Arrange cover and run the import
again before relying on the new settings.

### Connect Google Sheets

1. [Enable the Sheets API](https://developers.google.com/workspace/guides/enable-apis). Choose
   [a Google user](#connect-a-google-user) or
   [a service account](#use-a-service-account-for-google-sheets).
   Share the spreadsheet with that account as a **Viewer**. Keep it private.
2. On the first tab, put `date`, `role` and `who` in separate columns.
   Use one row per date and role, with a Slack member ID in `who`.
   Portal reads `A:Z` on the first tab even when a link selects another
   tab. Replace the example date and ID.

   | date | role | who |
   | --- | --- | --- |
   | 2027-01-12 | desk | U12345678 |

3. In **Duty schedule → Schedule sources and connection → Google Sheets**,
   choose **Set the link in team settings**. Paste the **full spreadsheet
   URL** (`https://docs.google.com/spreadsheets/d/…/edit`), save the team
   and [check the schedule](#check-and-apply-a-schedule).

An existing published CSV link still works without credentials. Anyone
with access to that link can read the published data. Use a private sheet
for staff schedules.

### Connect a Google user

Calendar always uses user OAuth. Private Sheets use the same account
by default (`GOOGLE_SHEETS_AUTH=oauth`). Skip this step if you only use
a service account for Sheets.

[Create an OAuth client](https://developers.google.com/workspace/guides/create-credentials) and
[request offline access](https://developers.google.com/identity/protocols/oauth2/web-server)
for the user who can read the sources. Use `https://www.googleapis.com/auth/calendar.readonly` for
Calendar and `https://www.googleapis.com/auth/spreadsheets.readonly`
for Sheets. Request only the scopes you need. Save `GOOGLE_CLIENT_ID`,
`GOOGLE_CLIENT_SECRET` and `GOOGLE_REFRESH_TOKEN` in your secret store
or the local [.env](../.env.template). Recreate affected services to
load changes, keeping one Bolt instance.

### Use a service account for Google Sheets

This choice applies to **all private sheets on this installation**.
Existing sheets need to be shared with the service account before you
switch. Calendar keeps its user OAuth connection.

1. In the Google Cloud project with the Sheets API enabled, go to
   **IAM & Admin → Service Accounts → Create service account**.
   Enter a name such as `portal-roster-reader`. Choose **Create and
   continue**, skip the optional project roles and finish with **Done**.
   [Google's service account guide](https://docs.cloud.google.com/iam/docs/service-accounts-create) covers the permissions
   needed to create the account.
2. Copy the service account email. In the spreadsheet, choose **Share**,
   add that address as a **Viewer** and save. Reading this
   file requires neither a project-wide role nor domain-wide
   delegation.
3. Set `GOOGLE_SHEETS_AUTH=adc` on the admin and Celery worker.
   Portal requests the [read-only Sheets scope](https://developers.google.com/workspace/sheets/api/scopes)
   through [Application Default Credentials](https://docs.cloud.google.com/docs/authentication/application-default-credentials).
   Prefer an attached service account or workload identity. If credentials
   are missing, Portal keeps existing shifts and reports the error.
   It won't retry as the Calendar user.

**Local Compose with a credentials file.** Use an approved Google
credentials file outside the checkout. If your environment requires
a key and your organization allows it, select the account, then
**Keys → Add key → Create new key → JSON**. Store the downloaded file
securely. [Avoid long-lived keys](https://docs.cloud.google.com/iam/docs/best-practices-service-accounts)
where possible and [remove unused keys](https://docs.cloud.google.com/iam/docs/keys-create-delete).

- Copy [examples/compose.sheets.yaml](../examples/compose.sheets.yaml) to
  `docker-compose.override.yml` next to `docker-compose.yml`. If you
  already have an override, merge the settings into it.
- In `.env`, set `PORTAL_SHEETS_CREDENTIALS_FILE` to the absolute host path
  of the file. Keep the JSON itself out of `.env` and Git. The override
  sets `adc` and mounts the file as a [Compose secret](https://docs.docker.com/compose/how-tos/use-secrets/)
  only for the admin and worker. The app user (UID 1000) must be able to read it.
- Recreate the admin with `docker compose up -d --wait admin`. If the
  Slack profile is running, also run
  `docker compose --profile slack up -d celery-worker`.
  [Test a private sheet](#check-and-apply-a-schedule) before relying on
  hourly updates.

### Check and apply a schedule

1. Open the team's **Duty schedule → Schedule sources and connection**.
   Choose **Test reading without saving shifts** for the source. Verify
   the dates, names and proposed removals. Calendar reads all active
   calendars for 14 days starting today. One bad event, even next week,
   prevents that calendar batch from replacing the saved schedule.
2. Choose **Read and update imported shifts**. Portal reads the source
   again. Check **Last complete read**, **Who is on duty today** and
   **Request routing → Preview in Slack**. A successful preview alone
   leaves assignments unchanged.
3. If access fails, check the account, its grant and the file or calendar
   sharing settings. If someone changed the saved schedule during the
   read, preview again. A failed import keeps the previous assignments.

With the worker and scheduler running, Portal checks each source hourly.
A complete read removes imported shifts that have disappeared within
the import window. An empty scheduled read keeps existing shifts.
To clear them intentionally, select **If the source is empty, remove
its imported shifts** for both the preview and the update. Manual
assignments survive either operation.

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
A successful admin readiness probe alone doesn't check PostgreSQL. To check
the database and both background heartbeats in a running Slack installation,
use the following commands.

```sh
docker compose exec admin make healthcheck
docker compose --profile slack exec celery-worker make alive-worker
docker compose --profile slack exec celery-scheduler make alive-beat
```

## Troubleshooting

| Symptom | First check |
| --- | --- |
| No prompt in Slack | Open **Teams → Check connection**. Verify the exact command prefix, **Accept requests**, the bot's membership in both channels and the Bolt connection. |
| The wrong person is on duty | Match the route's duty role to today's assignment in the team's time zone. A manual replacement takes precedence. |
| A request exists but its card is missing | [Find the original card](#check-a-missing-card). A timeout may mean Slack accepted the message. |
| An answer appears to be missing | [Check the original thread and the delivery state](#check-a-missing-reply) before retrying. |
| Reminders stopped | Check [worker and scheduler heartbeats](#health-checks), Redis access and the [team's deadline mode](USER_GUIDE.md#choose-when-the-clock-stops). |
| No logs for a previous container | Compose shows the logs available for existing containers. Forward logs to a private store before replacing containers if you need older history. |

```sh
docker compose --profile slack logs --since 30m bolt celery-worker celery-scheduler
```

For a missed command, match the channel ID and Slack message timestamp
(`event_ts`). A reply also has a parent timestamp (`thread_ts`). For
example, a message link ending in `/C0123ABCDEF/p1770000000000100` has
a timestamp of `1770000000.000100`.

```sh
docker compose --profile slack logs --since 1h bolt | grep -F 'trigger:C0123ABCDEF:1770000000.000100'
```

Check the socket and dispatch logs around that time too. Trigger decisions
use a stable pseudonym for the Slack user. A command that never reached
the handler has no trigger entry. **Events** holds short-lived keys used
to suppress duplicates. An empty list doesn't tell you whether the socket
received a message. For a week of history across container replacements,
forward logs to a restricted store with at least seven days of retention
and check that you can find an event from a removed container.

### Check a missing card

1. Find the request number in **Requests**. Check the channel that owned
   the request at creation, even if the team now uses a different channel.
2. Run `docker compose exec admin python manage.py review_request_routes`.
   This lists conflicting active requests, missing channel IDs and
   unconfirmed cards without contacting Slack.
3. For a legacy request with a missing channel, verify the original Slack
   card, its thread and request number. Only then record the channel.
   Replace both example values in the command below.

```sh
docker compose exec admin python manage.py review_request_routes --request 42 --confirm-channel C0123ABCDEF
```

This records the original destination without posting a message. An
existing destination cannot be moved. For an unconfirmed post, repeat
the command that opened the request in the same Slack thread. Portal
looks for a single matching card from the bot. If the result is still
unclear, keep the request pending and investigate access and message
history. Don't delete it or submit another copy.

### Check an overdue notification

Search the worker logs for `sla delivery needs attention` and the request
number. Each recipient has a separate `receipt` for that work period. A
shared thread gets a single notification. Delivery to one recipient can
succeed while the other still needs attention.

- **Rate limit**. The next eligible check respects Slack's `Retry-After`.
  Portal makes at most eight attempts before marking the receipt failed.
- **Uncertain**. Check Slack and the worker logs. Portal looks for the
  exact message metadata on later checks, without posting again. A send
  left in progress for five minutes becomes eligible for this check.
  Further lookups wait at least ten minutes.
- **Failed**. After a definite rejection, fix the cause, such as missing
  channel membership. To allow another attempt, use the `receipt` number
  from the warning. The example uses receipt 42. The request has its own
  number.

```sh
docker compose exec admin python manage.py shell -c "from core.services.sla_notifications import retry_declined_notification; print(retry_declined_notification(42))"
```

`True` queues the failed receipt for a later check. The worker rechecks
the deadline, destination and work period. `False` leaves it unchanged.
Never reset an uncertain send to force delivery.

### Check a missing reply

Start with the request number in **Requests** and the original Slack
thread. A timeout can happen after Slack accepted a message.

- **Team to author, solution mode.** The assignee can reopen **Send
  solution** or **Ask the author** on the current card. If offered, use
  **Check delivery** to look for the message without sending it again.
  **Update card** finishes a confirmed delivery. **Retry attachments**
  sends only missing files. If file delivery is uncertain, stop and have
  the operator check the thread and Bolt logs for `delivery paused` and
  the request number.
- **Team to author, answer mode.** Check the original thread and the
  request status before sending another answer. A private team note
  stays in the team thread.
- **Author to team.** A superuser can check **Mirror** for copied
  messages and files. It tracks these copies separately from solution
  delivery. In [one shared thread](USER_GUIDE.md#use-one-channel) there
  is no second copy.

## Data and retention

PostgreSQL stores configuration, request content, user identifiers, work
periods and delivery state. Redis carries queued work, short-lived drafts
and cached settings. Restrict both services and protect backups and logs.

Check **General bot settings → Data retention** before shortening the
period for all teams. The default is 90 days (`RETENTION_DAYS`). On save,
review the counts for the proposed period and confirm the change. The same
check applies to a configuration import. Zero makes records eligible
immediately. The next daily cleanup runs through the scheduler and worker.

- For closed requests, the period starts at closure. Cleanup clears the
  question, additions and selected identity fields, removes associated
  **Mirror** records and keeps timing data. It also clears actor IDs on
  expired work periods and handovers.
- For requests still open in solution mode, cleanup uses the creation
  date. It clears old question text and additions but keeps routing data.
- **Instant replies** keep the requester's Slack ID outside this cleanup.
  Department data and channel references can also remain.
- Duplicate-event keys become eligible for cleanup after 24 hours.

Manage Slack messages and files, backups and logs separately.

To keep history, turn off **Accept requests**. Deleting a team after its
requests close also removes its closed history following confirmation.

## Transfer team settings

As a superuser, open **General bot settings → Export or import system
configuration**. Choose **Export configuration** to download JSON for
all teams. Keep the file private. It includes Slack IDs, channel
destinations, schedule sources and reply text.

The version 3 file includes bot and team languages, closing rules,
routes, calendars and duty officers. It omits access grants, shifts,
requests, downtime mode and credentials. Use a PostgreSQL backup for
a full restore.

1. Back up the destination. Review team commands, channel IDs and
   **Accept requests**. Try the file with Slack disconnected first.
2. Upload the file and click **Preview changes**. Review the counts and
   any retention warning. Fix every error and preview again. A preview
   saves nothing. Version 2 files still work. Missing fields keep their
   existing values. An explicit inherited value removes the override.
3. Choose **Import changes**. An error rolls back the whole import.
   A successful import creates or updates the listed settings and leaves
   unrelated records alone.
4. Check both languages, [team access](#admin-access) and [shifts](#import-a-duty-roster).
   Test Google access separately. [Preview each route](QUICKSTART.md#preview-a-request)
   before accepting requests.

## Updates

Back up PostgreSQL and verify that you can restore it. Keep the previous
image and configuration. Review migrations and manifest changes. Test an
upgrade on a copy before scheduling the change.

### Upgrade from v0.1.0

Migration `0062` checks both the original thread and the team card.
It stops if two open or answered requests share either thread, including
when a card is the starting point for another request. Nothing is
automatically closed or deleted. Migration `0063` preserves the previous
automatic closing policy for existing teams. Review [unanswered requests](USER_GUIDE.md#automatic-closing)
before resuming work. Migration `0064` adds deadline notification receipts
and the scan position. Review [shared shifts in 0065](#upgrade-from-migration-0064)
before continuing.

1. Pause intake and let active deliveries finish. Keep the original `.env`,
   Compose project name and database volume. Stop the application
   processes, leave PostgreSQL and Redis running and take a final backup.
   Build the updated checkout and inspect the data **before** migrating.

```sh
docker compose --profile slack stop bolt celery-worker celery-scheduler admin
docker compose build migrate
docker compose run --rm --no-deps admin python manage.py review_request_routes
```

2. If there are conflicts, keep the previous version in service until
   the teams have closed or cancelled the duplicate through their normal
   workflow. Repeat the backup and check. For unknown destinations,
   [verify the original card](#check-a-missing-card) using
   `docker compose run --rm --no-deps admin` in place of `docker compose exec admin`.
   Never guess a destination from the team's current channel.
3. Start the admin. Compose runs migrations first. Check the settings and
   the schedule before starting the Slack profile.

```sh
docker compose up -d --wait admin
docker compose exec admin make healthcheck
docker compose --profile slack up -d
```

Run the [health checks](#health-checks), then [send a test question](QUICKSTART.md#send-a-test-question).
If delivery is wrong or uncertain, stop the listener, scheduler and
worker. Preserve the database and reconcile accepted messages before
restarting them. Use a previous image only after checking its behavior
with the current schema and pending deliveries. Test a backup restore
in a separate database and account for writes after the backup before
switching over.

### Upgrade from migration 0064

[Migration 0065](../core/migrations/0065_shared_calendar_shifts.py) adds
shared roles, shift intervals and extra recipients for a request. Keep
the backup and stop application processes as described above. From
`0064`, expect only `0065_shared_calendar_shifts` for `core` in
`python manage.py migrate --plan`. Apply it before running the new
services and check `python manage.py migrate --check`.

Existing calendars start with a blank shared role. Daily assignments stay
in place. Live fallback now requires a matching role and a single active
event. Check any routes that relied on the first available event.
Wait for all services to run the new version before setting a shared role
or adding `role:` lines. [Test overlapping shifts](USER_GUIDE.md#cover-overlapping-shifts)
and repeat the import. An unchanged calendar should produce no changes.

If you roll back the application, pause imports, arrange manual cover
and restore daily event titles before older workers resume. Keep the
schema. Reversing `0065` discards saved intervals and extra recipients
for pending deliveries.

[Example Kubernetes manifests](../deploy/reference/README.md) · [Architecture](ARCHITECTURE.md) · [Back to Portal](../README.md)

