# One command, three ways to help

[Try it on your machine](QUICKSTART.md#preview-a-request) · [Read the steps](#add-two-options)

![A 45-second walkthrough of the routing editor and its local preview. The steps and outcomes are listed below.](media/routing.gif)

## Add two options

Start with the draft `helpdesk` team from the [quickstart](QUICKSTART.md#preview-a-request).
It already sends **Folder access** requests to the team.

In **Request routing → Edit routing**, click **Add request type**. Give
the option a name and choose **Perform an action immediately**. Under
**Bot action**, choose what the person asking for help needs.

| Time | Name | Bot action | What to enter |
| --- | --- | --- | --- |
| 0:04 | Guest Wi-Fi | Show a saved reply | Under **…or create a new template**, enter “Choose Guest Wi-Fi, open your browser and enter the code at reception.” |
| 0:13 | Locked out | Notify the duty officer | Set **Duty role** to `default`. The person on duty can change without an edit to this route. |

Click **Add request type** to save each option.

## Check the choices

At 0:24, open **Preview in Slack**. Select a request type, click **Next**,
then **Start over** to try another.

- **Folder access** opens the request form. Check the destination and the person on duty.
- **Guest Wi-Fi** shows the instructions. The team gets no request.
- **Locked out** shows the message for the person on duty and the confirmation the requester will see. In Slack, the bot notifies the person on duty in the original thread.

The walkthrough uses the local admin with sample IDs. The preview creates
no requests and sends no messages. Replace the sample IDs before you
[connect Slack](QUICKSTART.md#connect-slack).

[Watch a request cross channels](DEMO.md) · [Back to Portal](../README.md)

