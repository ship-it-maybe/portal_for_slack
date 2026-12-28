# Working a request

[Ask for help](#ask-for-help) · [Reply to a request](#respond-as-the-assignee) · [Set up duty coverage](#assign-the-person-on-duty) · [Set deadlines](#set-deadlines-and-working-hours)

## Who can read what?

| Where you write | Who can see it |
| --- | --- |
| Original Slack thread | Everyone with access to that thread. In the [two-channel demo](DEMO.md), the team also gets the submitted question and new replies and files while the request is open. |
| Separate team thread | Members of that channel. An ordinary note stays there. |
| **Ask the author**, **Send answer** or **Send solution** | Portal posts the text and selected attachments in the original thread. Everyone there can read them. |
| One shared thread | Everyone in the thread. There is no private space for team notes. |

Make the team channel private in Slack and check its membership before
routing questions there. Portal also stores request data for authorized
administrators. See [data and retention](SELF_HOSTING.md#data-and-retention).

## Ask for help

Post the team's command and your question together, for example
`!helpdesk Can I edit the Launch folder?`. Follow the prompt in the thread.

- **Create request** opens the default flow. Choose a route, add the details
  the team needs and select **Send** to submit a request.
- **Continue with this question** opens the [demo flow](DEMO.md). Review
  the question, who will see it and any files you plan to share. In a
  separate channel, choose **Send to team**. In the team's own channel,
  choose **Create request**.
- **Write a question** appears when Portal cannot prefill the question,
  for example from another private channel. Enter only what you intend
  to share. Read the audience notice before **Publish and notify**.

Some [routes](ROUTING_DEMO.md#check-the-choices) show instructions, link
to a channel or call someone into the thread. These finish without opening
a tracked request.

Keep follow-ups in the original thread. Only one team can have an open
or answered request there. Start a new thread to ask a different team
or raise a new question. If a submission seems to be missing, repeat the
command in the **same** thread. Portal checks for the original card. If it
can't confirm delivery, [ask an operator to check](SELF_HOSTING.md#check-a-missing-card)
before submitting again.

- If the card says **Resolved**, the author can choose **Return to work**
  if the solution didn't help. If you submitted for someone else, check
  who the form named as author.
- If the card says **Answered**, new replies still reach the team until
  the request closes. After closure, a team member can choose **Reopen**
  on the closure notice when someone replies.

Reopening starts a new work period with a new deadline. If another request
is already active in that thread, start a new thread instead.

## Respond as the assignee

The buttons depend on the [team's workflow](#choose-when-the-clock-stops)
when the request was created.

| What you see | Separate team channel | One shared thread |
| --- | --- | --- |
| Answer mode (default) | Choose **Send answer** to post back to the author. | Reply in the thread, then choose **Answered**. |
| Solution mode ([demo](DEMO.md)) | Choose **Send solution**. If you already replied in the original thread, open **… → Link a reply already sent** and paste the link to your reply. | Reply in the thread, choose **Resolved** and select the reply that solves the problem. |

Link a reply from the current work period in the original thread. This
records the solution without posting a second copy. For missing details,
use **Ask the author** in a separate channel or write directly in a shared
thread. If you're unsure a post arrived, [check delivery](SELF_HOSTING.md#check-a-missing-reply)
before trying again.

In solution mode, the current assignee records the solution. Use **… → Hand
over** to propose a replacement. You remain responsible until they choose
**Accept handover**. The deadline stays the same. For an unassigned request,
a team administrator or active duty officer can choose **Take ownership**.
Use **… → Cancel request** to record a duplicate or withdrawal separately
from a solution.

## Use one channel

In **Teams**, open the team and set **Team channel Slack ID** to the ID of
the channel where people will ask for help. Save the settings and invite
the app to that channel. With [Slack connected](QUICKSTART.md#connect-slack)
and **Accept requests** on, try the command there. The request stays in the
original thread. Portal doesn't copy each reply back into it.

To keep notes private, use a [separate team channel](QUICKSTART.md#route-several-channels-to-one-team)
and start the request outside it.

## Assign the person on duty

1. Under **Request routing**, check the **Duty role** for the route, for
   example `default`. Use this same role when assigning shifts.
2. Open **Duty schedule** and select the team. Under **Duty officers**,
   choose **Add duty officer**, enter the display name and **Slack ID**,
   then click **Add**.
3. Under **Who is on duty today**, select the person for that role and
   click **Assign for today** or **Replace for today**. Check the date
   and time zone above the assignment.
4. Open **Request routing → Preview in Slack**. For a tracked request,
   check the channel and the name under **Where this request will go**.

Today's assignment covers one date. For the next shift, open **Duty
schedule → Schedule**, find the date and role, choose **Assign duty
officer**, select the person and click **Assign**. For several dates,
[import a roster](SELF_HOSTING.md#import-a-duty-roster). A shift doesn't
give the person [admin access](SELF_HOSTING.md#admin-access).
For several people on one role, [set up overlapping shifts](#cover-overlapping-shifts).

## Cover overlapping shifts

Use a [shared Google Calendar role](SELF_HOSTING.md#connect-google-calendar)
when several people cover one queue or hand off during the day.

1. In **Request routing**, copy the route's **Duty role**. Use `default`
   if it's blank. In the calendar settings, put this key in **Shared role**.
2. Create one event per person. Put their Slack member ID or email in the
   description. Portal reads the event times, including the end time.
   All-day events run from midnight to midnight in the team's time zone.
3. [Preview and apply the schedule](SELF_HOSTING.md#check-and-apply-a-schedule).
   In **Who is on duty today**, the first person listed owns new requests.
   Verify the same route under **Preview in Slack**.

For example, Alex works 08:00–17:00 and Sam works 12:00–20:00.

| A request arrives at | Portal mentions | Owner |
| --- | --- | --- |
| 10:00 | Alex | Alex |
| 13:00 | Alex and Sam | Alex |
| 17:00 | Sam | Sam |

The earliest start wins. Ties go by Slack member ID. Portal mentions each
person once, even with duplicate events. Existing requests keep their owner.
If nobody is on shift, Portal leaves the request unassigned.

**Replace for today** overrides the entire group for that date and role.
Choose **Restore calendar shifts** to undo a manual replacement. A daily
assignment from [Google Sheets](SELF_HOSTING.md#connect-google-sheets)
also takes precedence over the group.

## Set deadlines and working hours

Open **Teams**, select the team and click **Open team**. Check **Team and
Slack → Duty time zone**, then expand **Deadlines and working hours**.

1. Under **When does the deadline stop?**, choose [an answer or a confirmed solution](#choose-when-the-clock-stops).
2. Set **Normal requests, working hours** and **Urgent requests, working hours**
   to positive whole numbers. Leave a field blank to inherit its value.
3. Check **Work day start** and **Work day end**, including any inherited
   times. Use one interval within the day, such as `10:00` to `19:00`.
   Set **Skip weekends** to **Yes** to count Monday through Friday.
4. Enter **Example request time in the team time zone** and choose
   **Example request urgency**. Click **Calculate example without saving**.
   Recalculate after each change. When the result looks right, click
   **Save team settings**.

**Try it.** Set the time zone to `UTC`, the hours to `10:00`–`19:00` and
**Skip weekends** to **Yes**. Enter Friday at 18:00 as the request time.

| Urgency | Working hours | Expected deadline |
| --- | --- | --- |
| Normal | 4 | Monday at 13:00. One hour on Friday, three on Monday. |
| Urgent | 1 | Friday at 19:00. The last hour of the day is enough. |

The deadline can fall at closing time. Portal checks for overdue requests
every ten minutes during working hours. For the urgent example, the first
chance to notify the team is Monday at 10:00 if the request is still open.

### Choose when the clock stops

In **Teams → Deadlines and working hours**, use **When does the deadline stop?**
for new requests. Existing requests keep their workflow. [Set the hours and test a deadline](#set-deadlines-and-working-hours).

- **After an answer** (default) tracks time to the recorded answer.
- **After a confirmed solution** tracks time until the assignee records the
  solution. An acknowledgement, a request for details or a handover leaves
  the clock running. After five quiet days, Portal sends a reminder.

### Automatic closing

Open **Teams → Automatic closing**. These limits count elapsed hours,
including nights and weekends. Portal checks them every 15 minutes when
the scheduler and worker are running. A value of `0` makes the request
eligible at the next check.

| Request state | When automatic closing applies |
| --- | --- |
| Answer mode, no answer yet | New teams keep these requests open. Turn on **Close unanswered requests automatically** to apply **Hours before archiving** from the last activity. Teams upgraded from v0.1.0 keep this option on. |
| Answer mode, waiting for clarification | **Hours to wait for clarification in answer mode** runs from the last activity, even with automatic closing of unanswered requests off. |
| Answer mode, answered | **Hours before archiving** runs from the last activity. |
| Solution mode | Open requests stay open. **Hours before archiving** starts at resolution. The author can return an archived request to work until [cleanup removes the author ID](SELF_HOSTING.md#data-and-retention). |

**Check the weekend.** With a 48-hour limit and automatic closing of
unanswered requests enabled, a Friday 18:00 request can close on Sunday
at 18:00 without an answer. The deadline may still be days away. Use the
[deadline example](#set-deadlines-and-working-hours) to compare the two.

[Set up a team](QUICKSTART.md) · [Operate Portal](SELF_HOSTING.md) · [Back to Portal](../README.md)
