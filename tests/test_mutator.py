from pathlib import Path

from src.mutator import ALL_KINDS, BUG_KINDS, apply_mutation, find_mutations

SRC = '''
LIMIT = 5


def check(a, b, item=None):
    if item is None:
        return -1
    if a >= LIMIT and b < 10:
        return a + b
    if a == 3 or b != 4:
        return 7
    return 0
'''


def by_kind(kind):
    return [m for m in find_mutations(SRC) if m.kind == kind]


def test_each_kind_is_found_with_exact_replacements():
    assert {m.replacement for m in by_kind("flipped-comparison")} == {"<", ">=", "!=", "=="}
    assert {(m.original, m.replacement) for m in by_kind("off-by-one") if m.original == ">="} == {(">=", ">")}
    assert {m.replacement for m in by_kind("swapped-bool-op")} == {"or", "and"}
    assert [(m.original, m.replacement) for m in by_kind("removed-none-check")] == [("item is None", "False")]
    assert {m.function for m in by_kind("wrong-constant")} == {"check", "<module>"}
    assert {m.replacement for m in by_kind("arithmetic-swap")} == {"-"}


def test_mutations_apply_to_exactly_one_site_and_compile():
    for m in find_mutations(SRC):
        mutated = apply_mutation(SRC, m)
        compile(mutated, "<m>", "exec")
        assert mutated != SRC and len(mutated.splitlines()) == len(SRC.splitlines())


def test_none_check_removal_changes_behaviour():
    m = by_kind("removed-none-check")[0]
    ns = {}
    exec(apply_mutation(SRC, m), ns)
    assert ns["check"](1, 1, None) != -1


def test_finding_is_deterministic_and_filterable():
    assert find_mutations(SRC) == find_mutations(SRC)
    assert {m.kind for m in find_mutations(SRC, kinds=["swapped-bool-op"])} == {"swapped-bool-op"}
    assert set(BUG_KINDS) < set(ALL_KINDS)


def test_real_repo_has_sites_of_every_bug_kind():
    repo = Path(__file__).resolve().parents[1] / "repos" / "sample-shop-api" / "shop"
    kinds = set()
    for file in repo.glob("*.py"):
        kinds |= {m.kind for m in find_mutations(file.read_text(), file.name)}
    assert set(ALL_KINDS) <= kinds


def test_multiline_and_parenthesised_comparisons():
    src = "def f(a, b):\n    if (a\n            >= b):\n        return 1\n    return 2\n"
    m = [m for m in find_mutations(src) if m.kind == "flipped-comparison"][0]
    assert ">=" in src[m.start:m.end] and "<" in apply_mutation(src, m)
