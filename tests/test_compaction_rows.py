"""A compaction is shown as a divider in Chat history, and a slash command as what was typed."""
import json
import unittest

import transcript_reader as reader


def newest_first(records):
    return [json.dumps(record) for record in reversed(records)]


def claude_user(uuid, text):
    return {"type": "user", "uuid": uuid, "timestamp": "2026-12-11T12:16:0%s.000Z" % uuid[-1],
            "message": {"role": "user", "content": text}}


class ClaudeRows(unittest.TestCase):
    def read(self, records):
        return reader.parse_claude(newest_first(records), 50)["messages"]

    def test_boundary_becomes_a_divider_with_the_saving(self):
        rows = self.read([
            claude_user("u1", "first question"),
            {"type": "system", "subtype": "compact_boundary", "uuid": "b1", "timestamp": "2026-12-11T12:16:02.000Z",
             "compactMetadata": {"trigger": "manual", "preTokens": 46486, "postTokens": 11240}},
            {"type": "user", "uuid": "s1", "isCompactSummary": True, "message": {"role": "user", "content": "summary"}},
            claude_user("u3", "<command-name>/compact</command-name>\n   <command-message>compact</command-message>\n"
                              "   <command-args></command-args>"),
            claude_user("u4", "<local-command-stdout>Compacted</local-command-stdout>"),
            claude_user("u5", "next question"),
        ])
        self.assertEqual([(row["role"], row["text"]) for row in rows],
                         [("user", "first question"), ("status", "上下文已压缩 · 46k → 11k tokens"),
                          ("user", "/compact"), ("user", "next question")])
        self.assertEqual(rows[1]["kind"], "compaction")

    def test_automatic_compaction_says_so_and_omits_unknown_sizes(self):
        rows = self.read([{"type": "system", "subtype": "compact_boundary", "uuid": "b1", "timestamp": "t",
                           "compactMetadata": {"trigger": "auto"}}])
        self.assertEqual(rows[0]["text"], "上下文已自动压缩")

    def test_command_arguments_are_kept(self):
        rows = self.read([claude_user("u1", "<command-name>/model</command-name>\n<command-message>model</command-message>\n"
                                            "<command-args>opus</command-args>")])
        self.assertEqual(rows[0]["text"], "/model opus")

    def test_the_same_boundary_is_listed_once(self):
        boundary = {"type": "system", "subtype": "compact_boundary", "uuid": "b1", "timestamp": "t"}
        self.assertEqual(len(self.read([boundary, boundary])), 1)


def kimi_user(time, text):
    return {"type": "context.append_message", "time": time,
            "message": {"role": "user", "id": "m%d" % time, "content": [{"type": "text", "text": text}],
                        "origin": {"kind": "user"}}}


class KimiRows(unittest.TestCase):
    def read(self, records):
        return [(row["role"], row["text"]) for row in reader.parse_kimi(newest_first(records), 50)["messages"]]

    def test_finished_compaction_sits_between_the_turns(self):
        self.assertEqual(self.read([
            kimi_user(1000, "before"),
            {"type": "full_compaction.begin", "source": "manual", "time": 2000},
            {"type": "context.apply_compaction", "summary": "kept out of chat", "time": 2500},
            {"type": "full_compaction.complete", "time": 3000},
            kimi_user(4000, "after"),
        ]), [("user", "before"), ("status", "上下文已压缩"), ("user", "after")])

    def test_running_compaction_is_reported_only_while_it_is_last(self):
        begin = {"type": "full_compaction.begin", "source": "auto", "time": 2000}
        self.assertEqual(self.read([kimi_user(1000, "before"), begin]),
                         [("user", "before"), ("status", "正在压缩上下文…")])
        self.assertEqual(self.read([kimi_user(1000, "before"), begin, kimi_user(4000, "after")]),
                         [("user", "before"), ("user", "after")])

    def test_automatic_compaction_is_named(self):
        self.assertEqual(self.read([{"type": "full_compaction.begin", "source": "auto", "time": 2000},
                                    {"type": "full_compaction.complete", "time": 3000}]),
                         [("status", "上下文已自动压缩")])


if __name__ == "__main__":
    unittest.main()
