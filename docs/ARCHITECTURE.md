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
and the channel and thread identifiers needed to update it.

For teams tracking solutions, [intake](../bolt/handlers/resolution_intake.py)
keeps short-lived drafts in the cache. The form does not carry the full
source conversation in Slack metadata.

## 3. The team works in its thread

The [message pipeline](../core/services/mirror_pipeline.py) and
[file transfer](../core/services/mirror_files.py) track delivery separately.
Replies in the source thread can be copied to the team. When the destination
is the same thread, the bot skips that copy. Sending a solution in the
other direction is an explicit action.

The [workflow](../core/services/resolution.py) checks ownership and
transitions under a database lock. The [delivery handler](../bolt/handlers/resolution_delivery.py)
calls Slack and records the outcome. A network timeout can occur after Slack
accepts a post. Inspect pending delivery before retrying. Database updates
and Slack messages cannot share one transaction.

## 4. Time passes

[Celery beat](../core/celery.py) schedules [tasks](../core/tasks.py) for
deadlines, inactivity, roster synchronization, delivery recovery and
retention. Redis is the broker and cache. PostgreSQL stores the duty
schedule and request history, including separate work periods after reopening.

## Where to make a change

| Change | Start here |
| --- | --- |
| Slack messages and buttons | [Block builders](../bolt/blocks/) and [handlers](../bolt/handlers/) |
| Team setup and permissions | [Team management](../core/team_management.py) and [admin](../core/admin.py) |
| Routing preview | [Dashboards](../core/dashboards.py) and [request choices](../core/services/intake_choices.py) |
| Scheduling and deadlines | [Duty services](../core/services/duty/) and [working hours](../core/services/working_hours.py) |
| Event correlation | [Slack diagnostics](../core/slack_diagnostics.py) |
| Database schema | [Models](../core/models.py) and [migrations](../core/migrations/) |

[Run the tests](CONTRIBUTING.md) · [Operate Portal](SELF_HOSTING.md) · [Back to Portal](../README.md)

