# HOM

The Helpful Old Man!

A discord bot used in the Wise Old Man Discord server for facilitating support tickets.

## Contributing

Commands shown here are unix compatible and may need to be altered for Windows users.

Create a new virtual environment and activate it

```bash
$ python -m venv .venv
$ source ./.venv/bin/activate
```

Install dependencies

```bash
$ pip install -r requirements.dev.txt
```

Copy the example `.env` file

```bash
$ cp .example.env .env
```

Update the values in `.env` for your development bot

Ensure the bot has the required permissions. In the Discord Developer Portal, enable Server Members Intent and Message Content Intent. Leave Presence Intent disabled.

Run the bot

```bash
$ python -m hom
```

Once the bot is running, make sure to run the `!sync` command in your dev server.
This syncs the bots application commands with Discord.

## Group actions

The moderator-only **Verify Group** and **Reset Group Code** buttons always open
a private confirmation showing the ticket type, group name, and group ID.
The ticket type is read from the channel topic. If the action matches the
ticket type, the prompt asks a simple confirmation question. If it differs,
the question starts with ❓ and asks whether the moderator meant to take that
action. Missing or unrecognized topics also show this warning.

Only the moderator who opened the prompt can confirm or cancel it, and it
expires after 60 seconds. Moderator permissions are checked again on
confirmation. New codes are sent by DM to the ticket owner, and successful
resets are announced in the ticket.

## GitHub Issue Command

The bot can expose a moderator-only slash command for creating issues:

```text
/github create repository:<repo> title:<title> body:<body> image:<optional attachment>
```

It also adds a message-only right-click action:

```text
Apps > Create GitHub Issue
```

That context-menu flow opens a modal with a prefilled title of
`UserDisplayName - Suggestion` and a body that starts with the Discord message
link, followed by the message content so a moderator can edit it before
submitting. The modal starts with a required repository dropdown and also
includes an optional attachment upload field.

To enable it, set these optional values in `.env`:

```bash
HOM_GITHUB_REPOSITORIES=wise-old-man/wise-old-man,wise-old-man/wiseoldman-discord-bot,wise-old-man/wiseoldman-runelite-plugin,wise-old-man/helpful-old-man
HOM_GITHUB_APP_ID=1234567
HOM_GITHUB_PRIVATE_KEY_PATH=.secrets/hom-github-app.pem
```

If `HOM_GITHUB_REPOSITORIES` is blank, the GitHub issue commands stay disabled and
the bot will prompt you to configure it instead of falling back to defaults.

Create a private GitHub App for the repos listed in `HOM_GITHUB_REPOSITORIES`,
disable webhooks, grant repository `Issues: Read and write`, generate a private
key, and install the app on the target repos. The bot resolves the installation
automatically per repository, so you do not need to store an installation ID in
`.env`. Keep the PEM file out of git and mount it into Docker at runtime instead
of copying it into the image.

If an image attachment is supplied, the bot adds the Discord attachment URL to the
issue body and renders it inline when GitHub can display it.

## Contributing with Docker

You can also run the bot inside docker with hot reloading. It is still
recommended to have have python and the bot's dependencies installed for
compatibility with your linter.

Still make sure to copy the `.env` file and that your discord bot application
has proper perms in the developer dashboard.

If `HOM_BASE_API_URL` is set to `http://localhost:5000`, the bot will
automatically use `host.docker.internal` when it is running inside Docker so it
can still reach an API running on your host machine.

For the GitHub App private key, keep the file in `.secrets/` locally and mount
that directory into the container. In production, mount the PEM from the host or
your secret manager to the same in-container path referenced by
`HOM_GITHUB_PRIVATE_KEY_PATH`.

```sh
$ docker compose up
```

Every time you save a python file in the `hom` directory, the bot will restart.

## License

Helpful Old Man is licensed under the [MIT License]
(https://github.com/wise-old-man/helpful-old-man/blob/main/LICENSE).

## Self-service API keys

Choose **Developer API Key** in the configured support channel. The private
menu shows your active keys first, then revoked keys. Each entry shows the
project, creation date and last four characters. Full keys are delivered
only by DM and cannot be retrieved from the list.

- **Create Key** is available whenever you have no active keys, including
  after a moderator revokes your last key. Enter a project name (25 characters)
  and description (100 characters). HOM keeps a draft in memory for 15 minutes
  after submission and clears it on successful delivery. The description goes
  to the moderator log. WOM stores the project name.
- **Create Another** opens a moderator ticket when you already have an active
  key. **Get Help** is available for delivery issues and other questions.
- **Revoke** and **Regenerate** require confirmation within 60 seconds.
  Regeneration revokes the selected key before requesting a new one for the
  same project. If creation fails, the old key stays revoked. Check the menu
  before retrying an unconfirmed request. Master keys and duplicate active
  suffixes require moderator help.

HOM checks DM availability and refreshes the member's keys before making
changes. It prevents overlapping self-service requests per member within
one bot process. WOM does not enforce a one-key limit across processes.
Successful delivery grants the API Consumer role. Revoking a key leaves the
role in place. Leaving the server triggers the normal departure checks.

This menu uses the configured WOM API. To test without issuing real keys,
run `python -m unittest discover -s tests` with the usual HOM environment
variables set. The tests mock Discord and WOM network requests.

## Create an API key

Moderators can run `/create-api-key project:<name> requester:<member>`. HOM checks
that it can DM the member before creating a key. Only the developer receives the
key. The moderator log records the project, developer and delivery status.

Deploy [WOM #2088](https://github.com/wise-old-man/wise-old-man/pull/2088)
before switching commands. HOM uses `POST /developers/:discordId/api-keys`
with the selected member's username and the shared admin password. Set
`HOM_API_CONSUMER_ROLE` in `.env` to your server’s API Consumer role ID.
HOM requires this value at startup. Give HOM Manage Roles and place its
role above API Consumer. Run `!sync` after deployment.

## List API keys

Moderators can run `/list-api-keys discord_id:<user ID>`. The reply is public
and lists active keys by project, suffix and creation date, along with all
usernames recorded for that ID. Set `show_inactive:True` to include revoked
keys in a separate section.

## Revoke API keys

Moderators can run `/revoke-api-key discord_id:<user ID>` even if the developer has left
the server. Add `suffix:abcd` to target one key by its last four characters
(case-sensitive). If no active key matches or multiple keys match, nothing
is revoked. Omitting the suffix targets **all active keys** for that user.
Check the private prompt and confirm within 60 seconds. HOM revokes each listed active
key, posts the confirmed count in the channel and lists the revoked projects
in the moderator log.
Keys created after the lookup and the API Consumer role are left alone.

## Automatic API key revocation

When a member leaves the server with the configured moderator role, HOM looks up
their keys by Discord ID even if the member was uncached or lacked the API Consumer
role. Once Discord confirms the member is absent, HOM automatically revokes all
linked active keys, including master keys. This also applies to kicks and bans.

When a known API Consumer leaves, HOM posts a departure notice in the moderator
log. If the lookup confirms there are no active keys, the notice says so.
Any revocation attempt gets a separate report using the same format as
`/revoke-api-key`, with the bot listed as moderator. This report follows the
departure notice for API Consumers and appears alone for everyone else.
Open tickets still receive a departure notice and stay open.
