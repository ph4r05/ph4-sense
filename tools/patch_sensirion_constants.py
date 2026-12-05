#!/usr/bin/env python3
"""Reapply the MicroPython const compatibility patch after a Sensirion update.

Fold numeric arithmetic inside const(...) and unwrap negative float constants,
preserving the computed values. This is a development tool, not ESP32 code.
"""

import argparse
import ast
import operator
from pathlib import Path

_OPERATORS = {ast.Mult: operator.mul, ast.Add: operator.add, ast.Sub: operator.sub, ast.Div: operator.truediv}


def numeric_value(node):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        return _OPERATORS[type(node.op)](numeric_value(node.left), numeric_value(node.right))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -numeric_value(node.operand)
    raise ValueError("const expression is not literal numeric arithmetic")


def patch(source):
    replacements = []
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "const"
            and len(node.args) == 1
            and isinstance(node.args[0], (ast.BinOp, ast.UnaryOp))
        ):
            arg = node.args[0]
            value = numeric_value(arg)
            # mpy-cross v1.24 rejects const(-float), even after arithmetic folding.
            if isinstance(value, float) and value < 0:
                arg = node
            start = offsets[arg.lineno - 1] + arg.col_offset
            end = offsets[arg.end_lineno - 1] + arg.end_col_offset
            replacements.append((start, end, repr(value)))
    for start, end, value in sorted(replacements, reverse=True):
        source = source[:start] + value + source[end:]
    return source, len(replacements)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "path", nargs="?", type=Path, default=Path(__file__).resolve().parents[1] / "ph4_sense" / "sensirion.py"
    )
    args = parser.parse_args()
    original = args.path.read_text()
    patched, count = patch(original)
    if count:
        args.path.write_text(patched)
    print("Folded {} const expressions in {}".format(count, args.path))


if __name__ == "__main__":
    main()
