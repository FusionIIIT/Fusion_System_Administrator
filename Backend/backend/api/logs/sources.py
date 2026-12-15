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
        argv = ["journalctl", "-o", "json", "--no-pager"]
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
        """Complete lines from ``offset``; a trailing partial line waits for the next read."""
        with open(path, "rb") as handle:
            handle.seek(offset)
            data = handle.read(self.MAX_BYTES)
        end = data.rfind(b"\n")
        if end < 0:
            return [], offset
        chunk = data[: end + 1].decode("utf-8", errors="replace")
        return [ln.strip() for ln in chunk.splitlines() if ln.strip()], offset + end + 1

    def read(self, position):
        position = dict(position or {})
        try:
            stat = os.stat(self.path)
        except FileNotFoundError:
            return [], position
        lines = []
        inode, offset = position.get("inode"), position.get("offset", 0)
        if inode is not None and inode != stat.st_ino:
            # Rotated: finish the old file (logrotate's .1) before starting the new one.
            old = self.path + ".1"
            try:
                if os.stat(old).st_ino == inode:
                    lines, _ = self._read_from(old, offset)
            except FileNotFoundError:
                pass
            offset = 0
        elif stat.st_size < offset:
            offset = 0  # truncated in place
        new_lines, offset = self._read_from(self.path, offset)
        return lines + new_lines, {"inode": stat.st_ino, "offset": offset}
