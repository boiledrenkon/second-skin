<h1 align="center"><img src="assets/logo.svg" width="260" alt="Second Skin"></h1>

<p align="center"><b>Second Skin</b> is a personal Discord <b>self-bot</b> for archiving and deleting your own message history.</p>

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
- An AI agent opened in this folder runs `./cli` for you (see [Agents](#agents)).

`<username>` is a key under `[tokens]` in `src/tokens.toml`.

- **Collection (`note`)** — scrape messages and write them to disk as JSON.
- **Deletion (`delete`)** — scrape your matching messages and delete them one by
  one.
- **Search (`search`)** — find messages by their words, to read, save or delete.

The code is in `src/core`. Dependencies are in `pyproject.toml`, with exact versions
in `uv.lock`.

AI summaries, voice replies and other unfinished features are on the `experimental`
branch, which is not currently maintained.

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

## Which messages

`note` and `delete` take the same `<who>` and `<how>` in the terminal and in Discord.
`search`, in the terminal only, takes them too.

First **whose**, `<who>`:

| Who | Messages from |
| --- | --- |
| `me` | you |
| `users` | the `[users]` in `config.toml` |
| `everyone` | everyone |

Then **how far**, `<how>`:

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
in the CLI, or just `list full-map` in Discord.

| Format | Output |
| --- | --- |
| `list` (default) | each message's text, author, dates, reactions and id |
| `full-list` | every field, such as attachments, replies and the channel |
| `map`, `full-map` | the same, with each message under a `date###user###id` key |

## CLI

All commands start with `./cli <username>`.

| Command | Description |
| --- | --- |
| `servers` | List your servers, with ids. |
| `channels <server>` | List a server's text channels, with ids. |
| `dms` | List your DMs and group DMs, with ids. |
| `note <who> <how> <where> [--newest] [--format ...]` | Save messages. On a channel, also saves its threads. |
| `note-links <link...> [--format ...]` | Save exactly these messages, by their Discord message links. |
| `search <text> <who> <how> <where> [--oldest]` | Print messages containing these words, newest first, with links. Saves nothing. Uses Discord's search, which can miss some. |
| `delete <who> <how> <where> [--oldest] [-y]` | Delete your own messages (`<who>` is always `me`). Asks first; `-y` skips that. On a channel, leaves its threads alone. |
| `delete-links <link...> [-y]` | Delete exactly these messages of yours, by their links (`jump_url` in the `full` formats). Asks first; `-y` skips that. |
| `sendto <where> <text...>` | Send a message, without asking first. Prints its link. |

See [Which messages](#which-messages) for `<who>` and `<how>`, and [Formats](#formats)
for `--format`. `<where>` is one of:

| Where | Meaning |
| --- | --- |
| `-s <server>` | the server's `gen` channel in `config.toml` |
| `-c <id>` | a channel, thread or DM |
| `-g <server>` | a whole server, by its name in `config.toml` or its id, including its threads and forum posts (not for `sendto`) |

Ids work without an entry in `config.toml`. `servers`, `channels` and `dms` list them.

`delete` and `search` start from the newest message and `note` from the oldest; `--oldest` and
`--newest` change that. Exports are in date order either way.

`delete` skips messages Discord won't delete, such as those in archived threads.

`note` saves as it goes. If it stops early, run the same command again to
continue; to start over instead, delete `scrolls/partial/` first.

## Discord Message Interface

With `./run <username>` open, type these in any Discord channel. All commands are
prefixed with `¡`.

| Command | Description |
| --- | --- |
| `¡set_server [where]` | Connect to a server: its name, its name in `config.toml`, or its id. On its own, the one you're in. |
| `¡set_channel [where]` | Pick a channel or thread: its name, a `#mention` or its id. On its own, the one you're in. |
| `¡which_connection` | Show current connection. |
| `¡list [servers\|channels] [here]` | List your servers, or the connected server's channels and active threads. Prints in the terminal; `here` replies in Discord instead, where others may see it. |
| `¡reset_connection` | Disconnect. |
| `¡sendto <text...>` | Send a message to the connected channel. |
| `¡reset_cfg` | Reload `config.toml`. |
| `¡note <who> <how> [newest\|oldest] [format ...]` | Scrape & archive messages, threads included. |
| `¡delete <who> <how> [newest\|oldest] [-y]` | Scrape & delete matching messages. Asks first in the channel you type in; anything but `yes` within a minute cancels. `-y` skips that. |

See [Which messages](#which-messages) for `<who>` and `<how>`, and [Formats](#formats)
for `format`. `¡delete me now -y` needs a date.

## Agents

Open any agent that can run commands (Claude Code, Codex, Cursor...) in this folder and ask:

- "Save my DMs with pal from last year."
- "What did we decide about the trip in myserver?"
- "Collect what people said about the trip in myserver and save it."
- "Find everything I wrote about my old job and delete it."

[`AGENTS.md`](AGENTS.md) tells it how. It asks before deleting or sending only if your
request leaves something open. That is an instruction, not a lock: to approve every command
yourself, keep your agent's own command approval on.

> ⚠️ Messages the agent reads, including other people's, are sent to its AI provider.

## Examples

In the terminal:

| Command | What it does |
| --- | --- |
| `./cli myaccount note everyone date 01212024 -s myserver` | Save one day of a server's `gen` channel. |
| `./cli myaccount note users now 01212024 -g myserver` | Save the listed users' messages since 21 Jan 2024, whole server. |
| `./cli myaccount note everyone num 50 --newest -s myserver` | Save the latest 50 messages. |
| `./cli myaccount search "old job" me now -g myserver` | Find your messages with both words, whole server. |
| `./cli myaccount delete me num 1 -c 1234567890` | Delete your latest message in one channel. |
| `./cli myaccount delete me date 01212024 01252024 -s myserver` | Delete your messages from 21 to 25 Jan 2024. |
| `./cli myaccount sendto -s myserver hello there` | Send "hello there". |

In Discord:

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

After `./install`, this runs against a fake local Discord:

```sh
.venv/bin/python -m unittest
```
