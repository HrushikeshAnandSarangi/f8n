"""Cross-platform AST mutation testing runner for core backend modules.

Generates single-site AST mutations (comparison boundaries, arithmetic signs,
boolean inversions, logical operators) in a temporary copy of target modules and
runs pytest to verify unit tests catch each mutant.
"""

from __future__ import annotations

import argparse
import ast
import copy
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TARGETS = [
    "app/execution/portfolio.py",
    "app/blocks/safety.py",
    "app/blocks/logic.py",
    "app/blocks/indicators.py",
    "app/backtest/metrics.py",
    "app/agents/tools.py",
]
TARGET_TESTS = {
    "app/execution/portfolio.py": ["tests/test_backtest_runner.py"],
    "app/blocks/safety.py": ["tests/test_safety_blocks.py"],
    "app/blocks/logic.py": ["tests/test_blocks.py", "tests/test_graph_engine.py"],
    "app/blocks/indicators.py": ["tests/test_blocks.py"],
    "app/backtest/metrics.py": ["tests/test_backtest_metrics_and_tz.py"],
    "app/agents/tools.py": ["tests/test_agent_tools.py"],
}

CMP_FLIP = {
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
}
BINOP_FLIP = {
    ast.Add: ast.Sub,
    ast.Sub: ast.Add,
    ast.Mult: ast.Div,
}
BOOLOP_FLIP = {
    ast.And: ast.Or,
    ast.Or: ast.And,
}


class _Locator(ast.NodeVisitor):
    def __init__(self):
        self.positions: list[tuple[int, int, str]] = []

    def visit_Compare(self, node: ast.Compare):
        for idx, op in enumerate(node.ops):
            if type(op) in CMP_FLIP:
                self.positions.append((node.lineno, idx, f"cmp:{type(op).__name__}"))
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp):
        if type(node.op) in BINOP_FLIP:
            self.positions.append((node.lineno, node.col_offset, f"binop:{type(node.op).__name__}"))
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp):
        if type(node.op) in BOOLOP_FLIP:
            self.positions.append((node.lineno, node.col_offset, f"boolop:{type(node.op).__name__}"))
        self.generic_visit(node)


class _SingleSiteMutator(ast.NodeTransformer):
    def __init__(self, target_line: int, target_idx: int, label: str):
        self.target_line = target_line
        self.target_idx = target_idx
        self.label = label
        self.applied = False

    def visit_Compare(self, node: ast.Compare):
        if not self.applied and node.lineno == self.target_line and self.label.startswith("cmp:"):
            if self.target_idx < len(node.ops) and type(node.ops[self.target_idx]) in CMP_FLIP:
                node.ops[self.target_idx] = CMP_FLIP[type(node.ops[self.target_idx])]()
                self.applied = True
        return self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp):
        if (
            not self.applied
            and node.lineno == self.target_line
            and node.col_offset == self.target_idx
            and self.label.startswith("binop:")
        ):
            node.op = BINOP_FLIP[type(node.op)]()
            self.applied = True
        return self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp):
        if (
            not self.applied
            and node.lineno == self.target_line
            and node.col_offset == self.target_idx
            and self.label.startswith("boolop:")
        ):
            node.op = BOOLOP_FLIP[type(node.op)]()
            self.applied = True
        return self.generic_visit(node)


def _collect_mutations(tree: ast.AST) -> list[tuple[str, ast.AST]]:
    """Return (description, mutated_ast) pairs for a parsed module."""
    loc = _Locator()
    loc.visit(tree)

    mutations: list[tuple[str, ast.AST]] = []
    for target_line, target_idx, label in loc.positions:
        mutated = copy.deepcopy(tree)
        mutator = _SingleSiteMutator(target_line, target_idx, label)
        mutator.visit(mutated)
        ast.fix_missing_locations(mutated)
        if mutator.applied:
            mutations.append((f"L{target_line}:{label}", mutated))
    return mutations


def run_mutation_suite(targets: list[str], min_kill_pct: float, max_mutants_per_file: int) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(ROOT / "app", work / "app")
        shutil.copytree(ROOT / "tests", work / "tests")
        shutil.copy2(ROOT / "pyproject.toml", work / "pyproject.toml")

        killed = 0
        survived: list[str] = []

        for rel in targets:
            src_path = work / rel
            source = src_path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            mutations = _collect_mutations(tree)[:max_mutants_per_file]
            test_args = TARGET_TESTS.get(rel, ["-k", "not benchmark"])
            file_killed = 0
            for desc, mutated_tree in mutations:
                src_path.write_text(ast.unparse(mutated_tree), encoding="utf-8")
                try:
                    proc = subprocess.run(
                        [sys.executable, "-m", "pytest", "-x", "-q", "--no-header", "-o", "addopts=", *test_args],
                        cwd=work,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=30,
                    )
                    is_killed = proc.returncode != 0
                except subprocess.TimeoutExpired:
                    is_killed = True

                if is_killed:
                    killed += 1
                    file_killed += 1
                else:
                    survived.append(f"{rel}:{desc}")
            src_path.write_text(source, encoding="utf-8")
            print(f"[mutated] {rel}: {file_killed}/{len(mutations)} killed", flush=True)

        total = killed + len(survived)
        kill_pct = (killed / total * 100.0) if total else 100.0
        print(f"Mutation summary: {killed}/{total} killed ({kill_pct:.1f}%), threshold={min_kill_pct:.1f}%")
        if survived:
            print("Surviving mutants (sample):")
            for item in survived[:15]:
                print(f"  - {item}")
        return 0 if kill_pct >= min_kill_pct else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--min-kill-pct", type=float, default=75.0)
    parser.add_argument("--max-per-file", type=int, default=12)
    parser.add_argument("--targets", nargs="*", default=DEFAULT_TARGETS)
    args = parser.parse_args()
    raise SystemExit(run_mutation_suite(args.targets, args.min_kill_pct, args.max_per_file))


if __name__ == "__main__":
    main()
