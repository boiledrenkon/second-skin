# Second Skin

A personal Discord **self-bot** for archiving, summarizing, and deleting your own
message history. It logs into your account (not a bot account), scrapes channel
history into JSON/text exports and can bulk-delete your messages from a given
date. AI summaries and other unfinished features are opt-in.

> ⚠️ **Self-bots violate the [Discord Terms of Service](https://discord.com/terms)
> and can get your account banned.** This is a personal research tool. Use it on
> your own account, at your own risk.

## Install

macOS or Linux (on Windows, use WSL):

```sh
git clone https://github.com/boiledrenkon/second-skin.git
cd second-skin
./install                  # or ./install --experimental
```

Everything stays inside this folder, including Python 3.10 (`.runtime/`) and the
packages (`.venv/`). Run `./install` again after pulling changes or moving the
folder. To uninstall, delete the folder.

Then fill in `src/tokens.toml` and `src/servers.toml` (see
[Configuration](#configuration)).

## How it works

- `./run <username>` stays online and answers commands you type in any Discord
  channel, prefixed with `¡` (inverted exclamation mark).
- `./cli <username> <command>` runs one command from the terminal, with Discord
  closed.

`<username>` is a key under `[tokens]` in `src/tokens.toml`.

- **Collection (`note`)** — scrape messages from a start date forward and write
  them to disk as JSON.
- **Deletion (`delete`)** — scrape your matching messages and delete them one by
  one.

Collecting and deleting live in `src/core`, everything unfinished in
`src/experimental`. Dependencies are in `pyproject.toml`, with exact versions in
`uv.lock`.

## Configuration

Config files live in `src/` as TOML and are **git-ignored** where they hold
secrets or ids.

`src/tokens.toml` — your account token(s) and API keys (never commit):

```toml
[tokens]
me = "your-discord-account-token"

[keys]
opa = "your-openai-api-key"      # experimental: summaries and reply text
eln = "your-elevenlabs-api-key"  # experimental: voice replies
```

`src/servers.toml` — the channels/servers you operate in:

```toml
timezone = "Europe/Paris"      # for the dates you type

[servers.myserver]
id  = 123456789012345678   # guild (server) id
gen = 123456789012345678   # channel id to connect to

[users]                    # whose messages the g flag collects
pal = 123456789012345678
```

## CLI

```sh
./cli me servers                              # all your servers, with ids
./cli me channels myserver                    # channel ids in a server
./cli me note ad 01212024 -s myserver         # one day of a server's gen channel
./cli me note gn 01212024 -g myserver --key 5 # listed users, whole server
./cli me note ak 50 --newest -s myserver      # the latest 50 messages
./cli me delete mk 1 -c 1234567890            # your latest message in one channel
./cli me delete mn 01212024-1430 -s myserver  # yours since 2:30 PM that day
./cli me sendto -s myserver hello there
```

Where: `-s` a server's `gen` channel, `-c` a channel, thread or DM id, `-g` a whole
server (name or id) including its threads and forum posts. `note` on a channel also
saves its threads; `delete` on a channel leaves them alone. `delete` only takes your
own messages (`m`) and asks first; `-y` skips that. It skips messages Discord won't
delete, such as those in archived threads.

The date is optional, except for `d`, and can include a time: `MMDDYYYY` or
`MMDDYYYY-HHMM`. `delete` starts from your newest message and `note` from the oldest;
`--oldest` and `--newest` change that. Either way nothing before the date is touched,
and exports are in date order.

`note` saves as it goes. If it stops early, run the same command again to
continue; to start over instead, delete `scrolls/partial/` first.

## Bot commands

All commands are prefixed with `¡`.

| Command | Description |
| --- | --- |
| `¡set_server [where]` | Connect to a server: its name, its name in `servers.toml`, or its id. On its own, the one you're in. |
| `¡set_channel [where]` | Pick a channel or thread: its name, a `#mention` or its id. On its own, the one you're in. |
| `¡which_connection` | Show current connection. |
| `¡list [servers\|channels] [here]` | List your servers, or the connected server's channels and active threads. Prints in the terminal; `here` replies in Discord instead, where others may see it. |
| `¡reset_connection` | Disconnect. |
| `¡sendto <text...>` | Send a message to the connected channel. |
| `¡reset_cfg` | Reload `servers.toml`. |
| `¡note <flags> [date] [n] [key] [newest\|oldest]` | Scrape & archive messages, threads included (see flags). |
| `¡delete <flags> [date] [n] [newest\|oldest]` | Scrape & delete matching messages, **without asking first**. |

Dates and directions work as in the CLI, but `¡delete` needs a date with `n`. To give a
key without a count, use 0 for the count: `¡note an 01212024 0 4`.

### Experimental

`./run <username> --experimental` adds these:

| Command | Description |
| --- | --- |
| `¡set_user <user_id>` | Set the target user to stalk/summarize. |
| `¡which_user` | Show the current target. |
| `¡reset_user` | Clear the target. |
| `¡repeat <text>` | Spam a message in a loop. |
| `¡reset_repeat` | Stop it. |
| `¡where`, `¡diagnostic <text>` | Print debug output in the terminal. |
| 👴 reaction | Answer the message with an AI voice reply. |

Models are set in `src/experimental/models.toml`.

### Collection flags (`<scope><reap>`)

Two letters select **whose** messages and
**how far** to collect, from an optional start date.

**Scope** (whose messages):

| Flag | Meaning |
| --- | --- |
| `m` | your messages only |
| `g` | the `[users]` in `servers.toml` |
| `a` | all users |

**Reap** (when to stop):

| Flag | Meaning |
| --- | --- |
| `k` | until cache reaches the target count |
| `n` | up to now |
| `d` | a single day |

### Form / editor keys

Collection output can be serialized in several shapes. Keys are additive bit
flags (1/2/4/8) — sum them to emit multiple formats at once.

| Key | Output |
| --- | --- |
| `1` | `[msg]` — simple array of messages |
| `2` | `[full_msg_obj]` — full message objects |
| `4` | `{date/user/msg_id: msg}` |
| `8` | `{date/user/msg_id: full_msg_obj}` |

## Examples

```text
¡delete mn 01212024
```
Delete all *my* messages from 21 Jan 2024 up to today.

```text
¡note ad 01212024
```
Archive *all* users' messages from 21 Jan 2024 as a simple list.

## Output locations

- Scraped messages → `scrolls/logs/<username>/<server>/<channel>/`, or
  `<username>/<server>/` for a whole server and `<username>/DMs/<name>/` for DMs
- Summaries → `scrolls/` (and `newsdumps/`, git-ignored)
- Unfinished collections → `scrolls/partial/`
- Voice replies → `outputs/`
- Secrets → `src/tokens.toml` (git-ignored)

## Tests

After `./install --experimental`, this runs against a fake local Discord:

```sh
.venv/bin/python -m unittest
```
