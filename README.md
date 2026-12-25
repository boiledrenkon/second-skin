# Second Skin

A personal Discord **self-bot** for archiving and deleting your own message
history. It logs into your account (not a bot account), saves channel history as JSON
and can bulk-delete your messages.

> ⚠️ **Self-bots violate the [Discord Terms of Service](https://discord.com/terms)
> and can get your account banned.** This is a personal research tool. Use it on
> your own account, at your own risk.

## Install

macOS or Linux (on Windows, use WSL):

```sh
git clone https://github.com/boiledrenkon/second-skin.git
cd second-skin
./install
```

Everything stays inside this folder, including Python 3.10 (`.runtime/`) and the
packages (`.venv/`). Run `./install` again after pulling changes or moving the
folder. To uninstall, delete the folder.

Then fill in `src/tokens.toml` and `src/config.toml` (see
[Configuration](#configuration)).

## How it works

- `./run <username>` stays online and answers commands you type in any Discord
  channel, prefixed with `¡` (inverted exclamation mark).
- `./cli <username> <command>` runs one command from the terminal, with Discord
  closed.

`<username>` is a key under `[tokens]` in `src/tokens.toml`.

- **Collection (`note`)** — scrape messages and write them to disk as JSON.
- **Deletion (`delete`)** — scrape your matching messages and delete them one by
  one.

The code is in `src/core`. Dependencies are in `pyproject.toml`, with exact versions
in `uv.lock`.

## Configuration

Config files live in `src/` as TOML and are **git-ignored** where they hold
secrets or ids.

`src/tokens.toml` — your account token(s) (never commit):

```toml
[tokens]
myaccount = "your-discord-account-token"
```

`src/config.toml` — your servers, users and timezone:

```toml
timezone = "Europe/Paris"      # for the dates you type

[servers.myserver]
id  = 123456789012345678   # guild (server) id
gen = 123456789012345678   # channel id to connect to

[users]                    # whose messages "users" collects
pal = 123456789012345678
```

## CLI

```sh
./cli myaccount servers                                    # all your servers, with ids
./cli myaccount channels myserver                          # channel ids in a server
./cli myaccount note everyone date 01212024 -s myserver    # one day of a server's gen channel
./cli myaccount note users now 01212024 -g myserver        # listed users, whole server
./cli myaccount note everyone num 50 --newest -s myserver  # the latest 50 messages
./cli myaccount delete me num 1 -c 1234567890              # your latest message in one channel
./cli myaccount delete me date 01212024 01252024 -s myserver  # yours from those five days
./cli myaccount sendto -s myserver hello there
```

Where: `-s` a server's `gen` channel, `-c` a channel, thread or DM id, `-g` a whole
server (name or id) including its threads and forum posts. `note` on a channel also
saves its threads; `delete` on a channel leaves them alone. `delete` only takes your
own messages (`me`) and asks first; `-y` skips that. It skips messages Discord won't
delete, such as those in archived threads.

`delete` starts from your newest message and `note` from the oldest; `--oldest` and
`--newest` change that. Exports are in date order either way.

`note` saves as it goes. If it stops early, run the same command again to
continue; to start over instead, delete `scrolls/partial/` first.

## Bot commands

All commands are prefixed with `¡`.

| Command | Description |
| --- | --- |
| `¡set_server [where]` | Connect to a server: its name, its name in `config.toml`, or its id. On its own, the one you're in. |
| `¡set_channel [where]` | Pick a channel or thread: its name, a `#mention` or its id. On its own, the one you're in. |
| `¡which_connection` | Show current connection. |
| `¡list [servers\|channels] [here]` | List your servers, or the connected server's channels and active threads. Prints in the terminal; `here` replies in Discord instead, where others may see it. |
| `¡reset_connection` | Disconnect. |
| `¡sendto <text...>` | Send a message to the connected channel. |
| `¡reset_cfg` | Reload `config.toml`. |
| `¡note <who> <how> [newest\|oldest] [format ...]` | Scrape & archive messages, threads included (see below). |
| `¡delete <who> <how> [newest\|oldest]` | Scrape & delete matching messages, **without asking first**. |

`<who>` and `<how>` are the same as in the CLI, but `¡delete me now` needs a date.

## Which messages

First **whose**:

| Who | Messages from |
| --- | --- |
| `me` | you |
| `users` | the `[users]` in `config.toml` |
| `everyone` | everyone |

Then **how far**:

| How | Meaning |
| --- | --- |
| `num <count> [from [to]]` | this many messages |
| `now [from]` | everything up to now |
| `date <day>` | that day |
| `date <from> <to>` | that range, including the last day |

Dates are `MMDDYYYY`, or `MMDDYYYY-HHMM` with a time. A range that ends with a time
stops there.

## Formats

`note` writes one file per format. Name as many as you want: `--format list full-map`
in the CLI, or just `list full-map` in the bot.

| Format | Output |
| --- | --- |
| `list` (default) | each message's text, author, dates, reactions and id |
| `full-list` | every field, such as attachments, replies and the channel |
| `map`, `full-map` | the same, with each message under a `date###user###id` key |

## Examples

```text
¡delete me now 01212024
```
Delete all *my* messages from 21 Jan 2024 up to now.

```text
¡note everyone date 01212024 01252024
```
Archive *all* users' messages from 21 to 25 Jan 2024 as a simple list.

## Output locations

- Scraped messages → `scrolls/logs/<username>/<server>/<channel>/`, or
  `<username>/<server>/` for a whole server and `<username>/DMs/<name>/` for DMs
- Unfinished collections → `scrolls/partial/`
- Secrets → `src/tokens.toml` (git-ignored)

## Tests

After `./install --experimental`, this runs against a fake local Discord:

```sh
.venv/bin/python -m unittest
```

## Experimental

> ⚠️ Not currently maintained. These features are unfinished and may not work.

AI summaries, voice replies and a few other commands live in `src/experimental`. To
turn them on:

```sh
./install --experimental
./run <username> --experimental
```

They need API keys in `src/tokens.toml`:

```toml
[keys]
opa = "your-openai-api-key"      # summaries and reply text
eln = "your-elevenlabs-api-key"  # voice replies
```

Models are set in `src/experimental/models.toml`.

| Command | Description |
| --- | --- |
| `¡set_user <user_id>` | Set the target user to stalk/summarize. |
| `¡which_user` | Show the current target. |
| `¡reset_user` | Clear the target. |
| `¡repeat <text>` | Spam a message in a loop. |
| `¡reset_repeat` | Stop it. |
| `¡where`, `¡diagnostic <text>` | Print debug output in the terminal. |
| 👴 reaction | Answer the message with an AI voice reply. |

Summaries are saved in `scrolls/` and `newsdumps/`, voice replies in `outputs/`.
