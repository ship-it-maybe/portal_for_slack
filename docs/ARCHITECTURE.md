# How a request travels

The [demo](DEMO.md) follows a request across two channels. These are the
parts of the application that make that trip.

## 1. Slack delivers a message

[run.py](../run.py) opens an outbound Socket Mode connection.
[Listeners](../bolt/listeners.py) dispatch messages and interactions.
The [trigger parser](../core/services/trigger_parser.py) recognizes a
team command. The [message handler](../bolt/handlers/trigger_message.py)
decides whether to offer a form.

Keep one active listener per app. Running a second copy during a rollout
can split events between processes. No inbound Slack endpoint is needed.

## 2. The author confirms the request

[Request creation](../bolt/handlers/create_request.py) combines the selected
route, duty assignment and working hours. A route may finish with an
immediate response. For a tracked request, PostgreSQL holds the request
and the destination channel chosen at submission. [Thread routing](../core/services/thread_routing.py)
allows one open or answered request per source thread across teams. A
database constraint enforces this when submissions race.

[Shift selection](../core/services/duty/shifts.py) uses the active calendar
on the topic, then the request type, then the team's default calendar.
A [shared role](USER_GUIDE.md#cover-overlapping-shifts) uses the last
saved intervals. Portal stores one owner and the other recipients on the
request so a later handoff doesn't change the original notification.
For a daily role without an assignment, Portal can look up a single
matching event live. A shared role never falls back to some other event.

The bot posts a card with request metadata. It records the thread timestamp
only after a valid Slack receipt. On an uncertain result, the next command
[looks for the card](../core/services/slack_delivery.py) in the original
destination. It doesn't post a second card. A missing or ambiguous match
requires [operator review](SELF_HOSTING.md#check-a-missing-card).

For teams tracking solutions, [intake](../bolt/handlers/resolution_intake.py)
keeps short-lived drafts in the cache. The form does not carry the full
source conversation in Slack metadata.

## 3. The team works in its thread

The [thread handler](../bolt/handlers/mirror.py) selects an open or
answered request. The [message pipeline](../core/services/mirror_pipeline.py) and
[file transfer](../core/services/mirror_files.py) track delivery separately.
Replies in the source thread can be copied to the team. When the destination
is the same thread, the bot skips that copy. Sending a solution in the
other direction is an explicit action.

In [answer mode](USER_GUIDE.md#respond-as-the-assignee), the [answer
handler](../bolt/handlers/answer.py) sends replies, records answers and
reopens closed requests. In solution mode, the [workflow](../core/services/resolution.py)
checks ownership and transitions under a database lock. The [delivery handler](../bolt/handlers/resolution_delivery.py)
calls Slack and records the outcome. A network timeout can occur after Slack
accepts a post. [Check the pending delivery](SELF_HOSTING.md#check-a-missing-reply)
before retrying. Database updates and Slack messages cannot share one
transaction.

## 4. Time passes

[Celery beat](../core/celery.py) schedules [tasks](../core/tasks.py) for
deadlines, inactivity, roster synchronization, delivery recovery and
retention. Redis is the broker and cache. PostgreSQL stores the duty
schedule and request history, including separate work periods after reopening.

[Deadline notifications](../core/services/sla_notifications.py) have a
receipt per work period and recipient. Each scan resumes from a saved
position so an early batch of blocked deliveries can't starve the rest of
the queue. [Automatic closing](USER_GUIDE.md#automatic-closing) runs on a
separate schedule and counts elapsed time.

## Where to make a change

| Change | Start here |
| --- | --- |
| Slack messages and buttons | [Block builders](../bolt/blocks/) and [handlers](../bolt/handlers/) |
| Team setup and permissions | [Team management](../core/team_management.py) and [admin](../core/admin.py) |
| Routing preview | [Dashboards](../core/dashboards.py) and [request choices](../core/services/intake_choices.py) |
| Scheduling and deadlines | [Duty services](../core/services/duty/), [effective settings](../core/services/settings_resolver.py) and [working hours](../core/services/working_hours.py) |
| Deadline preview in the admin | [Team form](../core/team_management.py) and [team page](../core/templates/admin/teams/teams.html) |
| Event correlation | [Slack diagnostics](../core/slack_diagnostics.py) |
| Configuration transfer | [Exported fields](../core/services/config_export.py) and [validation and import](../core/services/config_import.py) |
| Cleanup and its preview | [Retention rules](../core/services/retention.py) |
| Database schema | [Models](../core/models.py) and [migrations](../core/migrations/) |

[Run the tests](CONTRIBUTING.md) · [Operate Portal](SELF_HOSTING.md) · [Back to Portal](../README.md)

