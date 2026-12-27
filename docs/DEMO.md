# Three channels, one help desk

[Set up the demo](QUICKSTART.md#start-locally) · [Try several channels](QUICKSTART.md#route-several-channels-to-one-team) · [Read the steps](#what-happens)

![A 30-second replay. Maya gets an answer in her original thread. Two other channels send separate requests to the same team.](media/thread.gif)

## What happens

The team uses [After a confirmed solution](USER_GUIDE.md#choose-when-the-clock-stops)
and a private support channel. In the default answer mode, the team uses
**Send answer** and the author won't see **Return to work**.

| Time | In the project thread | In the private help desk |
| --- | --- | --- |
| 10:14 | Maya asks `!helpdesk Can I get edit access to the Launch folder?` | Nothing arrives until Maya submits the form. |
| 10:14 | Maya checks who will see the question and clicks **Send to team**. The thread now shows who is on duty. | The team gets request #1 with a link to the question. |
| 10:15 | Maya sees no new message. | Sam replies in the team thread, “Keep the budget folder read-only.” |
| 10:16 | Maya sees Leo's answer once and can **Return to work** if access still fails. | Leo uses **Send solution**. The request card changes to **Resolved**. |

At 0:24, you can see the whole queue. People in `#design` and `#onboarding` use
the same `!helpdesk` command as Maya in `#project-launch`. All three
requests reach `#help-desk` in separate threads. Leo's answer goes back
only to the Launch thread.

This replay uses fictional data and a simplified layout. The messages and
actions come from a run of Portal's handlers with a simulated Slack client.
Leo grants access separately. Portal handles the conversation.

[Configure three routes](ROUTING_DEMO.md) · [Back to Portal](../README.md) · [Who can read what](USER_GUIDE.md#who-can-read-what)

