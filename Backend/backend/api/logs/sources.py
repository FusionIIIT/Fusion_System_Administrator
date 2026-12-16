"""Where log lines come from. Each source reads from a saved position and
returns the lines plus the new position, so a restart neither loses nor
repeats lines. Docker sources for the AWS move plug in here.

    class Source:
        name: str          # CollectorState key
        kind: str          # "journal" (dict entries) or "nginx" (text lines)
        def read(self, position: dict) -> (list, dict)
"""
import json
import os
import subprocess

READ_TIMEOUT = 30  # seconds; journalctl normally answers in well under one


class SourceError(Exception):
    """A source could not be read this round; the collector retries later."""


def run_journalctl(argv, limit):
    """Run journalctl and return at most ``limit`` output lines (oldest first).

    ``-n`` would keep the newest lines and silently skip the middle of a
    backlog, so the output is cut here instead."""
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        raise SourceError(f"cannot run journalctl: {exc}") from exc
    lines = []
    try:
        for raw in proc.stdout:
            lines.append(raw.decode("utf-8", errors="replace"))
            if len(lines) >= limit:
                break
    finally:
        if len(lines) >= limit:
            proc.kill()
        try:
            _, err = proc.communicate(timeout=READ_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise SourceError("journalctl did not finish in time")
    if proc.returncode not in (0, None) and len(lines) < limit and not lines:
        message = (err or b"").decode("utf-8", errors="replace").strip()
        if message:  # exit 1 with no output and no message just means "no entries"
            raise SourceError(f"journalctl exited {proc.returncode}: {message[:300]}")
    return lines


class JournalSource:
    kind = "journal"

    def __init__(self, units, runner=run_journalctl, limit=5000, name="journal"):
        self.units = list(units)
        self.runner = runner
        self.limit = limit
        self.name = name

    def read(self, position):
        # --all: without it, JSON output turns every field over 4096 bytes into null,
        # and an app line carrying a traceback is usually larger than that.
        argv = ["journalctl", "-o", "json", "--all", "--no-pager"]
        for unit in self.units:
            argv += ["-u", unit]
        cursor = (position or {}).get("cursor")
        # First start: only the last few minutes, not months of journal.
        try:
            output = self.runner(argv + [f"--after-cursor={cursor}" if cursor else "--since=-10min"], self.limit)
        except SourceError as exc:
            if not cursor or "cursor" not in str(exc).lower():
                raise
            # The journal was vacuumed past our cursor: start again from recent lines.
            output = self.runner(argv + ["--since=-10min"], self.limit)
        entries = []
        for line in output:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("__CURSOR"):
                entries.append(entry)
        if not entries:
            return [], dict(position or {})
        return entries, {"cursor": entries[-1]["__CURSOR"]}


class NginxFileSource:
    kind = "nginx"
    MAX_BYTES = 8 * 1024 * 1024  # per read, so a big backlog drains over a few polls

    def __init__(self, path, name="nginx"):
        self.path = path
        self.name = name

    def _read_from(self, path, offset):
        """Complete lines from ``offset``; a trailing partial line waits for the next read.
        Returns (lines, new offset, more): ``more`` is True when the read stopped at MAX_BYTES."""
        with open(path, "rb") as handle:
            handle.seek(offset)
            data = handle.read(self.MAX_BYTES)
            more = len(data) == self.MAX_BYTES and bool(handle.read(1))
        end = data.rfind(b"\n")
        if end < 0:
            return [], offset, more
        chunk = data[: end + 1].decode("utf-8", errors="replace")
        return [ln.strip() for ln in chunk.splitlines() if ln.strip()], offset + end + 1, more

    def _drain_old(self, position):
        """Read the rotated file (logrotate's .1) from where we stopped. Returns (lines, done)."""
        old = self.path + ".1"
        try:
            if os.stat(old).st_ino != position["old_inode"]:
                return [], True  # rotated again since; that file is gone from our reach
            lines, offset, more = self._read_from(old, position.get("old_offset", 0))
        except FileNotFoundError:
            return [], True
        position["old_offset"] = offset
        return lines, not more

    def read(self, position):
        position = dict(position or {})
        try:
            stat = os.stat(self.path)
        except FileNotFoundError:
            return [], position
        inode, offset = position.get("inode"), position.get("offset", 0)
        if inode is not None and inode != stat.st_ino:
            # Rotated: remember where the old file stopped and finish it first,
            # over as many polls as a large backlog needs.
            position = {"inode": stat.st_ino, "offset": 0, "old_inode": inode, "old_offset": offset}
        elif stat.st_size < offset:
            position["offset"] = 0  # truncated in place
        lines = []
        if "old_inode" in position:
            lines, done = self._drain_old(position)
            if not done:
                return lines, position
            position.pop("old_inode")
            position.pop("old_offset", None)
        new_lines, new_offset, _more = self._read_from(self.path, position.get("offset", 0))
        position.update(inode=stat.st_ino, offset=new_offset)
        return lines + new_lines, position
