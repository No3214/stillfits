import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
SCHEMA = {"type": "object", "properties": {"q": {"type": "string"}}}
CALLS = [{"id": "case-1", "name": "search", "arguments": {"q": "PRIVATE-MARKER"}}]


def snapshot(schema):
    return {"tools": [{"name": "search", "inputSchema": schema}]}


class Comparison(unittest.TestCase):
    def run_cli(self, before, after, calls=CALLS, expected=0):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i, data in enumerate((before, after, calls)):
                path = Path(tmp) / f"private-file-{i}.json"
                path.write_text(
                    data if isinstance(data, str) else json.dumps(data),
                    encoding="utf-8",
                )
                paths.append(path)
            run = subprocess.run(
                [sys.executable, "-I", "-m", "stillfits", *paths],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        self.assertEqual(run.returncode, expected, run.stdout + run.stderr)
        self.assertNotIn("PRIVATE-MARKER", run.stdout + run.stderr)
        self.assertNotIn("private-file", run.stdout + run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        if expected == 2:
            self.assertFalse(run.stdout)
            self.assertTrue(run.stderr)
            return None
        self.assertFalse(run.stderr)
        return json.loads(run.stdout)

    def test_published_example(self):
        files = [
            (EXAMPLES / f"{name}.json").read_text()
            for name in ("before", "after", "calls")
        ]
        result = self.run_cli(*files, expected=1)
        self.assertEqual(result, json.loads((EXAMPLES / "report.json").read_text()))

    def test_wrapped_list_and_local_reference(self):
        schema = {
            "type": "object",
            "$defs": {"term": {"type": "string"}},
            "properties": {"q": {"$ref": "#/$defs/term"}},
        }
        result = self.run_cli(
            {"jsonrpc": "2.0", "id": 1, "result": snapshot(SCHEMA)}, snapshot(schema)
        )
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["regressions"], [])

    def test_removed_tool(self):
        result = self.run_cli(snapshot(SCHEMA), {"tools": []}, expected=1)
        self.assertEqual(result["regressions"][0]["reason"], "tool_removed")

    def test_new_required_field(self):
        result = self.run_cli(
            snapshot(SCHEMA), snapshot({**SCHEMA, "required": ["region"]}), expected=1
        )
        self.assertEqual(result["regressions"][0]["reason"], "required")

    def test_bad_baseline_never_counts_as_a_regression(self):
        self.run_cli(
            snapshot({**SCHEMA, "required": ["region"]}), snapshot(SCHEMA), expected=2
        )
        self.run_cli({"tools": []}, snapshot(SCHEMA), expected=2)

    def test_ambiguous_or_incomplete_input(self):
        tool = snapshot(SCHEMA)["tools"][0]
        for bad in (
            {"tools": [tool, tool]},
            {"tools": [], "nextCursor": "more"},
            {"tools": [{"name": "search"}]},
            snapshot({"type": "bogus"}),
            '{"tools":[],"tools":[]}',
            '{"tools":[],"x":NaN}',
            {"jsonrpc": "2.0", "id": 1, "error": {}, "result": {"tools": []}},
        ):
            with self.subTest(bad=bad):
                self.run_cli(snapshot(SCHEMA), bad, expected=2)

    def test_invalid_cases(self):
        for bad in (
            [],
            CALLS * 2,
            [{**CALLS[0], "arguments": []}],
            [{**CALLS[0], "id": "line\nbreak"}],
            [{**CALLS[0], "argments": {}}],
        ):
            self.run_cli(snapshot(SCHEMA), snapshot(SCHEMA), bad, expected=2)

    def test_remote_and_missing_references_are_input_errors(self):
        for ref in (
            "https://example.invalid/PRIVATE-MARKER",
            "file:///PRIVATE-MARKER",
            "#/$defs/absent",
        ):
            self.run_cli(
                snapshot(SCHEMA),
                snapshot({**SCHEMA, "properties": {"q": {"$ref": ref}}}),
                expected=2,
            )

    def test_old_dialect_is_rejected(self):
        self.run_cli(
            snapshot(SCHEMA),
            snapshot({**SCHEMA, "$schema": "http://json-schema.org/draft-07/schema#"}),
            expected=2,
        )

    def test_false_schema_does_not_echo_arguments(self):
        result = self.run_cli(
            snapshot(SCHEMA),
            snapshot({"type": "object", "properties": {"q": False}}),
            expected=1,
        )
        self.assertEqual(result["regressions"][0]["reason"], "rejected")

    def test_late_invalid_case_suppresses_partial_report(self):
        invalid = {"id": "missing", "name": "absent", "arguments": {}}
        self.run_cli(snapshot(SCHEMA), {"tools": []}, CALLS + [invalid], expected=2)

    def test_nested_array_and_order(self):
        schema = {
            "type": "object",
            "properties": {"items": {"type": "array", "items": {"type": "integer"}}},
        }
        calls = [
            {"id": name, "name": "search", "arguments": {"items": [True]}}
            for name in ("z", "a")
        ]
        report = self.run_cli(snapshot(SCHEMA), snapshot(schema), calls, expected=1)
        self.assertEqual([r["id"] for r in report["regressions"]], ["z", "a"])
        self.assertEqual(report["regressions"][0]["reason"], "type")

    def test_duplicate_key_inside_argument_is_rejected(self):
        self.run_cli(
            snapshot(SCHEMA),
            snapshot(SCHEMA),
            '[{"id":"x","name":"search","arguments":{"q":"a","q":"b"}}]',
            expected=2,
        )

    def test_overflowing_number_is_rejected(self):
        self.run_cli(
            snapshot(SCHEMA),
            snapshot(SCHEMA),
            '[{"id":"x","name":"search","arguments":{"n":1e999}}]',
            expected=2,
        )

    def test_unreadable_input_does_not_disclose_path(self):
        result = subprocess.run(
            [sys.executable, "-I", "-m", "stillfits", "PRIVATE-MARKER", "a", "b"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("PRIVATE-MARKER", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_reference_to_text_is_invalid_input_even_when_the_call_would_match(self):
        bad = {
            "type": "object",
            "title": "PRIVATE-MARKER",
            "properties": {"q": {"$ref": "#/title"}},
        }
        self.run_cli(snapshot(SCHEMA), snapshot(bad), expected=2)
        self.run_cli(snapshot(bad), snapshot(SCHEMA), expected=2)

    def test_ambiguous_regex_does_not_print_the_pattern(self):
        schema = {
            "type": "object",
            "properties": {"q": {"pattern": "[a&&b]PRIVATE-MARKER"}},
        }
        self.run_cli(snapshot(SCHEMA), snapshot(schema), expected=2)

    def test_boolean_reference_remains_valid(self):
        schema = {
            "type": "object",
            "$defs": {"allow": True},
            "properties": {"q": {"$ref": "#/$defs/allow"}},
        }
        self.run_cli(snapshot(SCHEMA), snapshot(schema))

    def test_example_data_can_contain_literal_reference_keys(self):
        schema = {**SCHEMA, "examples": [{"$ref": "text", "$id": "literal"}]}
        self.run_cli(snapshot(SCHEMA), snapshot(schema))
