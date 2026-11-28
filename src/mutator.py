"""AST-guided source mutator.

Sites are found with `ast` (so only real code is touched) and applied as exact text replacements,
which keeps the diff of an injected bug down to one or two lines.
Kinds: off-by-one, flipped-comparison, swapped-bool-op, removed-none-check, wrong-constant, arithmetic-swap.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

BUG_KINDS = ("off-by-one", "flipped-comparison", "swapped-bool-op", "removed-none-check", "wrong-constant")
ALL_KINDS = BUG_KINDS + ("arithmetic-swap",)

OP_TEXT = {ast.Gt: ">", ast.GtE: ">=", ast.Lt: "<", ast.LtE: "<=", ast.Eq: "==", ast.NotEq: "!="}
OP_REGEX = {">": r"(?<![<>=!-])>(?!=)", ">=": r">=", "<": r"(?<![<>=!])<(?![=>])", "<=": r"<=", "==": r"==", "!=": r"!="}
FLIPPED = {">": "<=", ">=": "<", "<": ">=", "<=": ">", "==": "!=", "!=": "=="}     # logical negation
BOUNDARY = {">=": ">", ">": ">=", "<=": "<", "<": "<="}                           # inclusive <-> exclusive
ARITH = {ast.Add: ("+", "-"), ast.Sub: ("-", "+"), ast.Mult: ("*", "//"), ast.FloorDiv: ("//", "*")}


@dataclass(frozen=True)
class Mutation:
    kind: str
    path: str
    function: str        # qualified name of the enclosing function, or "<module>"
    lineno: int
    start: int           # character offsets in the source
    end: int
    original: str
    replacement: str

    def describe(self) -> str:
        return f"{self.kind} in {self.function} (line {self.lineno}): `{self.original}` -> `{self.replacement}`"


class _Offsets:
    def __init__(self, source: str) -> None:
        self.lines = source.splitlines(keepends=True)
        self.starts = [0]
        for line in self.lines:
            self.starts.append(self.starts[-1] + len(line))

    def at(self, lineno: int, col: int) -> int:
        line = self.lines[lineno - 1]
        return self.starts[lineno - 1] + len(line.encode()[:col].decode(errors="ignore"))

    def start(self, node: ast.AST) -> int:
        return self.at(node.lineno, node.col_offset)

    def end(self, node: ast.AST) -> int:
        return self.at(node.end_lineno, node.end_col_offset)


def _function_ranges(tree: ast.AST) -> List[Tuple[int, int, str]]:
    ranges: List[Tuple[int, int, str]] = []

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                ranges.append((child.lineno, child.end_lineno or child.lineno, f"{prefix}{child.name}"))
                walk(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")
            else:
                walk(child, prefix)

    walk(tree, "")
    return ranges


def find_mutations(source: str, path: str = "<src>", kinds: Optional[Sequence[str]] = None) -> List[Mutation]:
    """All valid single-site mutations of `source`, in source order."""
    kinds = set(kinds or ALL_KINDS)
    tree = ast.parse(source)
    off = _Offsets(source)
    ranges = _function_ranges(tree)
    found: List[Mutation] = []

    def func_at(lineno: int) -> str:
        inside = [r for r in ranges if r[0] <= lineno <= r[1]]
        return min(inside, key=lambda r: r[1] - r[0])[2] if inside else "<module>"

    def add(kind: str, node_line: int, start: int, end: int, replacement: str) -> None:
        if kind in kinds and source[start:end] != replacement:
            found.append(Mutation(kind, path, func_at(node_line), node_line, start, end, source[start:end], replacement))

    compare_constants: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            for i, op in enumerate(node.ops):
                left, right = operands[i], operands[i + 1]
                if isinstance(op, (ast.Is, ast.IsNot)) and isinstance(right, ast.Constant) and right.value is None:
                    add("removed-none-check", node.lineno, off.start(node), off.end(node), "False" if isinstance(op, ast.Is) else "True")
                    continue
                text = OP_TEXT.get(type(op))
                if text:
                    seg_start, seg_end = off.end(left), off.start(right)
                    match = re.search(OP_REGEX[text], source[seg_start:seg_end])
                    if match:
                        a, b = seg_start + match.start(), seg_start + match.end()
                        add("flipped-comparison", node.lineno, a, b, FLIPPED[text])
                        if text in BOUNDARY:
                            add("off-by-one", node.lineno, a, b, BOUNDARY[text])
                for side in (left, right):
                    if isinstance(side, ast.Constant) and type(side.value) is int:
                        compare_constants.add(id(side))
                        add("off-by-one", node.lineno, off.start(side), off.end(side), str(side.value + 1))
        elif isinstance(node, ast.BoolOp):
            word = "and" if isinstance(node.op, ast.And) else "or"
            swap = "or" if word == "and" else "and"
            for left, right in zip(node.values, node.values[1:]):
                seg_start, seg_end = off.end(left), off.start(right)
                match = re.search(rf"\b{word}\b", source[seg_start:seg_end])
                if match:
                    add("swapped-bool-op", node.lineno, seg_start + match.start(), seg_start + match.end(), swap)
        elif isinstance(node, ast.BinOp) and type(node.op) in ARITH:
            seg_start, seg_end = off.end(node.left), off.start(node.right)
            old, new = ARITH[type(node.op)]
            index = source[seg_start:seg_end].find(old)
            if index != -1:
                add("arithmetic-swap", node.lineno, seg_start + index, seg_start + index + len(old), new)
        elif isinstance(node, ast.AugAssign) and type(node.op) in (ast.Add, ast.Sub):
            seg_start, seg_end = off.end(node.target), off.start(node.value)
            old, new = ("+=", "-=") if isinstance(node.op, ast.Add) else ("-=", "+=")
            index = source[seg_start:seg_end].find(old)
            if index != -1:
                add("arithmetic-swap", node.lineno, seg_start + index, seg_start + index + 2, new)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and type(node.value) is int and id(node) not in compare_constants:
            add("wrong-constant", node.lineno, off.start(node), off.end(node), str(node.value + 1))

    unique: Dict[Tuple[str, int, int, str], Mutation] = {}
    for m in found:
        if _compiles(apply_mutation(source, m)):
            unique.setdefault((m.kind, m.start, m.end, m.replacement), m)
    return sorted(unique.values(), key=lambda m: (m.start, m.kind, m.replacement))


def apply_mutation(source: str, mutation: Mutation) -> str:
    assert source[mutation.start:mutation.end] == mutation.original, "mutation does not match the source"
    return source[:mutation.start] + mutation.replacement + source[mutation.end:]


def _compiles(source: str) -> bool:
    try:
        compile(source, "<mutant>", "exec")
        return True
    except SyntaxError:
        return False
