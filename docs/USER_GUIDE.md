# Working a request

The [demo](DEMO.md) uses **After a confirmed solution**. A team can also
track time to an answer. Check **Teams → Deadlines and working hours**
before deciding which actions to expect.

## Who can read what?

| Where you write | Who can see it |
| --- | --- |
| Original Slack thread | Everyone with access to that thread. In the demo, the receiving team also gets the submitted question and new replies and files while the request is open. |
| Private team thread | Members of that channel. An ordinary comment stays in the team thread. |
| **Ask the author** or **Send solution** | Portal posts the text and selected attachments to the original thread. Everyone there can read them. |
| A request handled in the same channel | Everyone in that thread. There is no separate private discussion or second copy of each reply. |

A team channel is only private if you make it private in Slack. Review its
membership before routing questions there. Portal also stores request data
for authorized administrators. See [retention](SELF_HOSTING.md#data-and-retention).

## Ask for help

Start with the team's command and the question in the same message.
For example, `!helpdesk Can I edit the Launch folder?`

Choose **Continue with this question** and review the destination. If the
form asks for the question, type what the team needs. Portal avoids
prefilling another channel's private conversation. A request submitted on
someone else's behalf can name the original author.

Check the action before submitting. A route may show a saved reply, point
to another channel or notify the person on duty. Those actions finish
without creating a tracked request.

For a tracked request, keep replies in the original thread. Once the
question is resolved, use **Return to work** if the solution failed.
Only the author can reopen it. A new work period gets its own deadline.

## Respond as the assignee

- **Ask the author** sends a question back to the original thread. In a
  shared thread, reply directly.
- **Hand over** proposes a replacement. You own the request until the
  replacement accepts. The deadline stays the same.
- **Send solution** publishes the answer. If you already replied in the
  original thread, use **Link a reply already sent** to avoid sending it twice.
  In a shared thread, reply there and mark the request **Resolved**.
- **Cancel request** records a duplicate or a withdrawal separately from
  successful solutions.

If delivery is uncertain, check the original thread and the delivery log
before trying again. An interrupted connection can hide a successful post.

## Choose when the clock stops

| Team setting | What happens |
| --- | --- |
| **After an answer** (default) | Portal measures reply time. Inactivity after an answer and after a clarification use separate closing intervals. |
| **After a confirmed solution** | Progress updates, ordinary replies and requests for details leave the clock running. The assignee records a solution. After five quiet days on an open request, Portal reminds the assignee. |

Both normal and urgent deadlines count working hours in the team's time
zone. Changing the workflow applies to new requests. Existing ones keep
their original rules.

[Set up a team](QUICKSTART.md) · [Manage access](SELF_HOSTING.md#admin-access) · [Back to Portal](../README.md)

