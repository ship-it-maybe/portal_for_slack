# Set up your first team

Start with a draft. You can see where a request goes and who will receive
it before connecting Slack.

## Start locally

Install Docker with Compose v2 and Python 3. Run these commands from the
folder containing `docker-compose.yml`. Use `python3` if your system calls
it that.

```sh
python examples/init_env.py
docker compose up --build -d --wait admin
```

The first command creates `.env` with three random secrets. It leaves an
existing file alone. Compose starts PostgreSQL and Redis, runs migrations
and serves the admin on your machine.

Open [Create the first admin account](http://127.0.0.1:8080/admin/first-run/).
Use your email and a new password. Anyone who can reach this page before
setup can claim the first account. Keep it private. Once a superuser exists,
sign in at [the admin](http://127.0.0.1:8080/admin/).

## Preview a request

### 1. Create a draft

Choose **Create a team**. Enter `helpdesk` for **Team command word**, leave
**Command prefix** empty and set **Duty time zone** to `UTC`. Enter
`C0123ABCDEF` as the **Team channel Slack ID** and click **Save draft**.
This example ID lets you try the form locally.

<details>
<summary>See the completed team form</summary>

![The draft uses helpdesk, the default prefix !, a sample channel ID and UTC.](media/team-form.png)

</details>

In **Deadlines and working hours**, set **When does the deadline stop?**
to **After a confirmed solution**. Set **Normal requests, working hours**
to `4`. Click **Save team settings**. These settings match the [demo](DEMO.md).

### 2. Choose the destination

Open **Request routing** for `helpdesk`. Fill in the first request type.

| Field | Value |
| --- | --- |
| Name | Folder access |
| After choosing this request type | Perform an action immediately |
| Bot action | Create a request |
| Duty role | `default` |

Click **Create first request type**. You can add topics later if people
need a second choice.

### 3. Assign a person

In **Duty schedule**, click **Add first duty officer**. Use `Leo` and sample
member ID `U0TESTUSER1`, then click **Add**. Under **Who is on duty today**,
select Leo for `default` and click **Assign for today**. The shift applies to
the date in the team's time zone.

### 4. Check the result

Go to **Request routing → Preview in Slack**. Look under **Where this
request will go**. You should see the sample channel and Leo. This preview
runs locally. It sends no messages and creates no requests.

![Folder access routes to team channel C0123ABCDEF. Leo is on duty. The team is still a draft.](media/route-preview.png)

To handle other questions with the same command, [add a saved reply and a
call to the person on duty](ROUTING_DEMO.md). Both work in the preview.

Run `docker compose down` to stop the services.
The database volume keeps your team for next time.

## Connect Slack

Use a test workspace where you can install apps and invite a bot.
Create a channel for the question and a separate private team channel.
Use fictional messages for your first test.

1. In [Your Apps](https://api.slack.com/apps), choose **Create New App →
   From a manifest**. Select the workspace and paste the [JSON manifest](../examples/slack-app-manifest.json).
   Review the permissions below before installing.
2. Install the app in that workspace. Copy the **Bot User OAuth Token**
   from **OAuth & Permissions** into `SLACK_OAUTH_TOKEN` in `.env`.
   Its prefix is `xoxb-`.
3. Under **Basic Information → App-Level Tokens**, create a token with
   `connections:write`. Set `SLACK_APP_TOKEN` to that `xapp-` token.
   [Socket Mode](https://docs.slack.dev/apis/events-api/using-socket-mode/)
   uses an outbound connection. The admin can stay on localhost.
4. Invite the app to both channels. In **Teams**, replace the sample channel
   ID with the private channel ID from Slack's channel details. Save.
   In **Duty schedule**, add a real tester using **Copy member ID** from
   their Slack profile. Assign that person to `default` with **Replace for
   today** or **Assign for today**. Verify both replacements in the preview.

Run one listener for this Slack app. Stop any other instance using these
tokens before starting the Slack profile.

```sh
docker compose --profile slack up -d
docker compose --profile slack ps
```

In **Teams**, run **Check connection**. Once the channel and app membership
are correct, open **Request reception**, check **Accept requests** and
click **Save team settings**.

## Send a test question

1. Post `!helpdesk Can I get edit access to the Launch folder?` in the
   question channel, during the team's working hours.
2. Choose **Continue with this question**. If you added more options, pick
   **Folder access**. Review what the team will see and click **Send to team**.
3. As the assigned tester, leave a note in the private request thread.
   Confirm it stays private. Use **Send solution** to send the answer.
4. In the original thread, check that the answer appears once, the status
   changes to **Resolved** and the author can **Return to work**.

If something is missing, [check the service and delivery logs](SELF_HOSTING.md#troubleshooting).

## Route several channels to one team

Keep the same `helpdesk` team and its private destination. Invite the app
to a second test channel. Try `!helpdesk` in both channels, with a different
question in each. If you added more routes, select **Folder access** in
both forms. Submit both requests.

You should see two separate threads in the team channel. Send a solution
for the first request. Check that only the first source thread gets that
answer and the second request stays open. [Watch the example](DEMO.md).

Run `docker compose --profile slack down` to stop all services.

<details>
<summary>Review the Slack permissions and events</summary>

The app reads messages and files in channels it joins, posts replies and
reactions, and uses profile details to identify people. The manifest
includes email lookup for duty assignments and customized sender details
for relayed messages. Reinstall the app after changing its scopes.

**Bot scopes**

<!-- BOT_SCOPES:START -->
   ```
   app_mentions:read
   channels:history
   channels:read
   chat:write
   chat:write.customize
   files:read
   files:write
   groups:history
   groups:read
   reactions:write
   users.profile:read
   users:read
   users:read.email
   ```
   <!-- BOT_SCOPES:END -->

**Subscribed bot events**

<!-- BOT_EVENTS:START -->
   ```
   app_mention
   message.channels
   message.groups
   ```
   <!-- BOT_EVENTS:END -->

[Slack's manifest guide](https://docs.slack.dev/app-manifests/configuring-apps-with-app-manifests/)

</details>
