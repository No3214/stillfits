"""Find previously valid MCP calls rejected by a proposed tool catalog."""

import argparse
import json
import math
import re
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable

MAX_BYTES = 4 * 1024 * 1024
DIALECT = "https://json-schema.org/draft/2020-12/schema"
LABEL = re.compile(r"[A-Za-z0-9_.-]{1,128}")


class InputError(ValueError):
    """Messages contain only fixed diagnostics, never file contents."""


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError("duplicate JSON key")
        result[key] = value
    return result


def finite_number(text):
    number = float(text)
    if not math.isfinite(number):
        raise InputError("non-finite JSON number")
    return number


def read(path):
    if not path.is_file():
        raise InputError("expected a regular file")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise InputError("input exceeds 4 MiB")
    return json.loads(
        data.decode("utf-8"),
        object_pairs_hook=unique_object,
        parse_float=finite_number,
        parse_constant=finite_number,
    )


def label(value):
    if not isinstance(value, str) or not LABEL.fullmatch(value):
        raise InputError("invalid tool name or case ID")
    return value


def check_references(node):
    # Only accept self-contained snapshots. The empty registry below independently
    # prevents network and filesystem retrieval during validation.
    if isinstance(node, list):
        for item in node:
            check_references(item)
    elif isinstance(node, dict):
        if "$schema" in node and node["$schema"] not in (DIALECT, DIALECT + "#"):
            raise InputError("expected JSON Schema 2020-12")
        for key in ("$ref", "$dynamicRef", "$recursiveRef"):
            if key in node and not (
                isinstance(node[key], str) and node[key].startswith("#")
            ):
                raise InputError("only local fragment references are allowed")
        for item in node.values():
            check_references(item)


def catalog(document):
    if not isinstance(document, dict) or "error" in document:
        raise InputError("expected a tools/list result")
    if "result" in document:
        if (
            document.get("jsonrpc") != "2.0"
            or "tools" in document
            or "id" not in document
        ):
            raise InputError("invalid JSON-RPC envelope")
        document = document["result"]
    if not isinstance(document, dict) or not isinstance(document.get("tools"), list):
        raise InputError("expected a tools array")
    if document.get("nextCursor") is not None:
        raise InputError("combine all pages before comparing")
    validators = {}
    for tool in document["tools"]:
        if not isinstance(tool, dict):
            raise InputError("invalid tool definition")
        name = label(tool.get("name"))
        if name in validators:
            raise InputError("duplicate tool name")
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise InputError("expected an object inputSchema")
        check_references(schema)
        Draft202012Validator.check_schema(schema)
        validators[name] = Draft202012Validator(schema, registry=Registry())
    return validators


def compare(before, after, calls):
    if not isinstance(calls, list) or not 1 <= len(calls) <= 10000:
        raise InputError("supply 1 to 10000 calls")
    seen = set()
    regressions = []
    for index, call in enumerate(calls, 1):
        if not isinstance(call, dict) or set(call) != {"id", "name", "arguments"}:
            raise InputError("each case needs exactly id, name and arguments")
        case_id = label(call["id"])
        name = label(call["name"])
        arguments = call["arguments"]
        if case_id in seen or not isinstance(arguments, dict):
            raise InputError("use unique case IDs and object arguments")
        seen.add(case_id)
        if name not in before or not before[name].is_valid(arguments):
            raise InputError(f"case {index} is invalid in the baseline")
        if name not in after:
            reason = "tool_removed"
        else:
            error = next(after[name].iter_errors(arguments), None)
            if error is None:
                continue
            reason = error.validator or "rejected"
        regressions.append({"id": case_id, "tool": name, "reason": reason})
    return {"checked": len(calls), "regressions": regressions}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("before", type=Path, help="complete baseline tools/list JSON")
    parser.add_argument("after", type=Path, help="complete candidate tools/list JSON")
    parser.add_argument(
        "calls", type=Path, help="reviewed JSON array of {id, name, arguments}"
    )
    args = parser.parse_args(argv)
    stage = "baseline"
    try:
        before = catalog(read(args.before))
        stage = "candidate"
        after = catalog(read(args.after))
        stage = "calls"
        calls = read(args.calls)
        stage = "comparison"
        report = compare(before, after, calls)
        stage = "output"
        print(json.dumps(report, indent=2, allow_nan=False), flush=True)
    except InputError as exc:
        print(f"{stage}: {exc}", file=sys.stderr)
        return 2
    except (
        OSError,
        ValueError,
        TypeError,
        ArithmeticError,
        RecursionError,
        re.error,
        SchemaError,
        Unresolvable,
    ) as exc:
        # Schema and reference exceptions can include arguments, patterns and paths.
        print(f"{stage}: cannot complete check ({type(exc).__name__})", file=sys.stderr)
        return 2
    return 1 if report["regressions"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
