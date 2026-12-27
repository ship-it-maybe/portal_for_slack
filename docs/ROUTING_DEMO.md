# One command, three ways to help

[Start locally](QUICKSTART.md#start-locally) · [Read the steps](#add-two-options)

![A 45-second walkthrough of the routing editor and its local preview. The steps and outcomes are listed below.](media/routing.gif)

## Add two options

First [create the sample team and its Folder access route](QUICKSTART.md#preview-a-request).
Check that Leo is on duty for `default`. You can build and preview these
routes in the local admin with Slack disconnected.

In **Request routing → Edit routing**, click **Add request type**. Give
the option a name and choose **Perform an action immediately**. Under
**Bot action**, choose what the person asking for help needs.

| Time | Name | Bot action | What to enter |
| --- | --- | --- | --- |
| 0:04 | Guest Wi-Fi | Show a saved reply | Under **…or create a new template**, enter “Choose Guest Wi-Fi, open your browser and enter the code at reception.” |
| 0:13 | Locked out | Notify the duty officer | Set **Duty role** to `default`. The person on duty can change without an edit to this route. |

Click **Add request type** to save each option. For **Locked out**, leave
the reply template blank or write your own. Use `{duty_mention}` where you
want the name. If you omit it, Portal still mentions the person on duty
once. Use a role with a shift today.

## Check the choices

At 0:24, open **Preview in Slack**. Select a request type, click **Next**,
then **Start over** to try another.

- **Folder access** opens the request form. Check the destination and the person on duty.
- **Guest Wi-Fi** shows the instructions. The team gets no request.
- **Locked out** shows the message for the person on duty and the confirmation the requester will see. In Slack, the bot posts one mention in the original thread. Without a shift, it tells the requester how to reach the team. If Slack doesn't confirm the post, check the thread before trying again.

Portal also offers **Not sure who to ask** in this menu. It opens a request
for the team to classify. In this example, you'll see Leo and the same
channel as for **Folder access**.

The walkthrough uses the local admin with sample IDs. The preview creates
no requests and sends no messages. Replace the sample IDs before you
[connect Slack](QUICKSTART.md#connect-slack).

## Link to another channel

For a question handled elsewhere, add a request type and choose **Show
a channel link**. In **Slack channel ID for the link**, enter the ID from
Slack's channel details, such as `C0TESTINT01`. Leave the reply template
blank or include `{channel_link}`, for example `Ask in {channel_link}.`
Verify the destination in the preview. Portal links to the channel without
posting there or creating a request.

To share a web URL, choose **Show a saved reply** and paste the URL
into the reply text.

For a spreadsheet import, put the channel ID in `role_or_channel` on
a `stub_link` row. Existing imports can contain channel names. Use IDs
for new routes so the link still works if a channel is renamed.

[Watch a request cross channels](DEMO.md) · [Back to Portal](../README.md)

