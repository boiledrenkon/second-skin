import fcntl
import json
import os
import re
from hashlib import sha256
from secrets import token_hex
from typing import Any, Collection, Iterator, Optional

from src.core.stone import FORMATS, carve, form
from src.util import BASE_DIR, gend

# kind -> (filename suffix, extension); each kind gets its own scrolls/ folder.
MODES = {
    "summaries": ("", "json"),
    "logs": ("-{spec}", "json"),
    "publish": ("-full", "txt"),
}


def _folder(kind) -> str:
    nj = os.path.join(BASE_DIR, "scrolls", kind)
    os.makedirs(nj, exist_ok=True)
    return nj


def _name(kind, spec="") -> str:
    suffix, extension = MODES[kind]
    # Not random(): discord.py-self reseeds it with a constant, so names repeat.
    return f"{gend()}{suffix.format(spec=spec)}-{token_hex(8)}.{extension}"


def writer(tons, kind) -> str:
    path = os.path.join(_folder(kind), _name(kind))
    with open(path, "a") as f:
        f.write(tons)
    return path


def _safe(name: Any) -> str:
    """A server or channel name as a single folder name."""
    name = re.sub(r'[\x00-\x1f/\\:]', "_", str(name))
    # Folder names max out at 255 bytes, which 100 emoji exceed.
    return name.encode()[:200].decode(errors="ignore").strip(". ") or "_"


def shelf(account: str, channel: Any, whole_server: bool = False) -> str:
    """Folder in scrolls/logs for a channel's exports."""
    guild = getattr(channel, "guild", None)
    if guild is None:
        # str() of a DM is "Direct Message with name#0"; group DMs have no recipient.
        name = getattr(channel, "recipient", None)
        parts = [account, "DMs", name.name if name else channel]
    elif whole_server:
        parts = [account, guild.name]
    else:
        parts = [account, guild.name, channel]
    return os.path.join(*map(_safe, parts))


class Ledger:
    """Saves a collection page by page, so the same command can resume it.

    Progress lives in scrolls/partial, one JSON line per page after a header that
    names the exports. Each line holds both the messages and the position after
    them, so the two can't disagree; a line cut short by a crash is dropped.

    Use as a context manager. Leaving it writes the exports to scrolls/logs. The
    progress file is removed only if the collection finished.
    """

    def __init__(self, formats: Collection[str], run: list[Any], folder: str) -> None:
        """Exports one file per format, from FORMATS.

        run identifies the collection: equal runs resume each other.

        folder is where in scrolls/logs a new run exports to, from shelf().
        """
        # In a fixed order, so that naming them in another one still resumes.
        specs = [spec for spec in FORMATS if spec in formats]
        self._full = any(spec.startswith("full") for spec in specs)
        self.count = 0
        self.cursors: dict[int, int] = {}  # channel id -> last message read

        digest = sha256(json.dumps([specs, *run]).encode()).hexdigest()[:16]
        self._folder = folder
        self._path = os.path.join(_folder("partial"), f"{digest}.jsonl")
        self._file = open(self._path, "a+b")
        try:
            self._load(specs)
        except BaseException:
            self._file.close()
            raise

    def _load(self, specs: list[str]) -> None:
        try:
            fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("This collection is already running") from None
        end = 0
        self._names: Optional[dict[str, str]] = None
        for size, entry in self._entries():
            end += size
            if self._names is None:
                self._names = entry
            else:
                self.count += entry["count"]
                self.cursors[entry["channel"]] = entry["cursor"]
        self._file.truncate(end)
        if self._names is None:
            self._names = {
                spec: os.path.join(self._folder, _name("logs", spec)) for spec in specs
            }
            self._append(self._names)
        if self.cursors:
            print(f"Resuming: {self.count} messages already saved")

    def _entries(self) -> Iterator[tuple[int, dict]]:
        self._file.seek(0)
        for line in self._file:
            if not line.endswith(b"\n"):
                return
            try:
                entry = json.loads(line)
            except ValueError:
                return
            yield len(line), entry

    def _append(self, entry: dict) -> None:
        self._file.write(json.dumps(entry, default=str).encode() + b"\n")
        self._file.flush()
        os.fsync(self._file.fileno())

    def add(self, channel: int, cursor: int, whisps: list[Any]) -> None:
        self._append(
            {
                "channel": channel,
                "cursor": cursor,
                "count": len(whisps),
                "whisps": [carve(whisp, self._full) for whisp in whisps],
            }
        )
        self.count += len(whisps)
        self.cursors[channel] = cursor

    def _export(self) -> list[str]:
        """Write everything saved so far, oldest first; return the paths."""
        # A resumed server run revisits channels; keep each one together.
        channels: dict[int, list] = {}
        entries = self._entries()
        next(entries)  # header
        for _, page in entries:
            channels.setdefault(page["channel"], []).extend(page["whisps"])
        tons = [
            whisp
            for whisps in channels.values()
            for whisp in sorted(whisps, key=lambda whisp: whisp["message_id"])
        ]
        paths = []
        for spec, name in self._names.items():
            path = os.path.join(_folder("logs"), name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            # An earlier export of this run stays intact until this one is whole.
            with open(f"{path}.tmp", "w") as f:
                json.dump(form(spec, tons), f, indent=2, sort_keys=True)
            os.replace(f"{path}.tmp", path)
            paths.append(path)
        return paths

    def __enter__(self) -> "Ledger":
        return self

    def __exit__(self, error: Any, *_: Any) -> None:
        with self._file:
            if self.count:
                for path in self._export():
                    print(path)
            elif error is None:
                print("No messages found")
            if error is None or not self.cursors:
                os.remove(self._path)
            else:
                print("Not finished. Run the same command again to continue.")
