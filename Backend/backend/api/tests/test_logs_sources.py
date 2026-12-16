"""Sources resume where they stopped; the nginx tail survives rotation and truncation."""
import json
import os
import tempfile

from django.test import SimpleTestCase

from api.logs.sources import JournalSource, NginxFileSource, SourceError


class FakeJournal:
    """Stands in for journalctl: records argv and returns prepared lines."""

    def __init__(self, batches):
        self.batches = list(batches)
        self.calls = []

    def __call__(self, argv, limit):
        self.calls.append(argv)
        batch = self.batches.pop(0) if self.batches else []
        if isinstance(batch, Exception):
            raise batch
        return [json.dumps(e) for e in batch][:limit]


class JournalSourceTests(SimpleTestCase):
    def test_journal_source_uses_cursor(self):
        runner = FakeJournal([[{"__CURSOR": "a", "MESSAGE": "x"}, {"__CURSOR": "b", "MESSAGE": "y"}],
                              [{"__CURSOR": "c", "MESSAGE": "z"}], []])
        source = JournalSource(["one.service", "two.service"], runner=runner)
        entries, pos = source.read({})
        self.assertEqual([e["__CURSOR"] for e in entries], ["a", "b"])
        self.assertEqual(pos, {"cursor": "b"})
        self.assertIn("--since=-10min", runner.calls[0])
        self.assertEqual(runner.calls[0][:5], ["journalctl", "-o", "json", "--all", "--no-pager"])
        self.assertEqual(runner.calls[0].count("-u"), 2)
        entries, pos = source.read(pos)
        self.assertIn("--after-cursor=b", runner.calls[1])
        self.assertEqual(pos, {"cursor": "c"})
        entries, pos = source.read(pos)
        self.assertEqual((entries, pos), ([], {"cursor": "c"}))

    def test_bad_json_lines_are_skipped(self):
        runner = lambda argv, limit: ["not json", json.dumps({"__CURSOR": "k"})]  # noqa: E731
        entries, pos = JournalSource(["u"], runner=runner).read({})
        self.assertEqual(len(entries), 1)
        self.assertEqual(pos, {"cursor": "k"})

    def test_vanished_cursor_starts_over(self):
        runner = FakeJournal([SourceError("journalctl exited 1: Failed to seek to cursor: Invalid argument"),
                              [{"__CURSOR": "n1"}]])
        entries, pos = JournalSource(["u"], runner=runner).read({"cursor": "gone"})
        self.assertEqual(pos, {"cursor": "n1"})
        self.assertIn("--since=-10min", runner.calls[1])

    def test_runner_failure_raises_source_error(self):
        source = JournalSource(["u"], runner=FakeJournal([SourceError("journalctl exited 1")]))
        with self.assertRaises(SourceError):
            source.read({})


class NginxFileSourceTests(SimpleTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "access.json.log")
        self.source = NginxFileSource(self.path)

    def tearDown(self):
        self.dir.cleanup()

    def write(self, text, path=None, mode="a"):
        with open(path or self.path, mode) as f:
            f.write(text)

    def test_missing_file_reads_nothing(self):
        self.assertEqual(self.source.read({}), ([], {}))

    def test_partial_line_waits_for_newline(self):
        self.write("a\nb")
        lines, pos = self.source.read({})
        self.assertEqual(lines, ["a"])
        self.write("\n")
        lines, pos = self.source.read(pos)
        self.assertEqual(lines, ["b"])
        self.assertEqual(self.source.read(pos)[0], [])

    def test_rotation_reads_old_file_to_end_then_new(self):
        self.write("1\n2\n")
        lines, pos = self.source.read({})
        self.assertEqual(lines, ["1", "2"])
        self.write("3\n")
        os.rename(self.path, self.path + ".1")
        self.write("4\n", mode="w")
        lines, pos = self.source.read(pos)
        self.assertEqual(lines, ["3", "4"])
        self.assertEqual(pos["inode"], os.stat(self.path).st_ino)
        self.assertEqual(self.source.read(pos)[0], [])

    def test_rotation_without_old_file_starts_new_from_top(self):
        self.write("1\n")
        _, pos = self.source.read({})
        os.remove(self.path)
        self.write("x\n", mode="w")
        self.write("pad-to-change-inode\n", path=self.path + ".tmp")
        lines, pos = self.source.read(dict(pos, inode=-1))
        self.assertEqual(lines, ["x"])

    def test_truncation_restarts(self):
        self.write("long line one\nlong line two\n")
        _, pos = self.source.read({})
        self.write("new\n", mode="w")  # same inode, shorter than our offset
        lines, _ = self.source.read(pos)
        self.assertEqual(lines, ["new"])

    def test_blank_lines_dropped(self):
        self.write("a\n\n  \nb\n")
        self.assertEqual(self.source.read({})[0], ["a", "b"])


class JournalFieldSizeTests(SimpleTestCase):
    def test_journal_argv_asks_for_full_fields(self):
        # Without --all, journalctl's JSON output turns any field over 4096 bytes into null,
        # and a line carrying a traceback is usually larger than that.
        runner = FakeJournal([[]])
        JournalSource(["u"], runner=runner).read({})
        self.assertIn("--all", runner.calls[0])


class NginxRotationBacklogTests(SimpleTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "access.json.log")
        self.source = NginxFileSource(self.path)
        self.source.MAX_BYTES = 16  # a backlog much larger than one read

    def tearDown(self):
        self.dir.cleanup()

    def test_rotation_with_backlog_larger_than_one_read_loses_nothing(self):
        with open(self.path, "w") as f:
            f.write("old0\n")
        lines, pos = self.source.read({})
        with open(self.path, "a") as f:
            f.write("".join(f"old{i}\n" for i in range(1, 40)))
        os.rename(self.path, self.path + ".1")
        with open(self.path, "w") as f:
            f.write("".join(f"new{i}\n" for i in range(10)))
        seen = list(lines)
        for _ in range(200):
            lines, pos = self.source.read(pos)
            if not lines:
                break
            seen += lines
        expected = [f"old{i}" for i in range(40)] + [f"new{i}" for i in range(10)]
        self.assertEqual(seen, expected)
