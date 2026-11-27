import shutil
from pathlib import Path

import pytest

from src.analyzer import analyze_repo
from src.sandbox import Sandbox

REPO = Path(__file__).resolve().parents[1] / "repos" / "sample-shop-api"
BOX = Sandbox(mode="local")


@pytest.fixture(scope="module")
def index():
    return analyze_repo(REPO, BOX)


def test_index_finds_modules_functions_and_classes(index):
    paths = {m.path for m in index.modules}
    assert {"shop/cart.py", "shop/pricing.py", "shop/orders.py", "shop/users.py", "shop/inventory.py"} <= paths
    pricing = next(m for m in index.modules if m.path == "shop/pricing.py")
    tax = next(f for f in pricing.functions if f.name == "calculate_tax")
    assert tax.signature == "(amount_cents: int, rate_percent: int=TAX_RATE_PERCENT) -> int"
    assert tax.docstring == "Tax in cents, rounded half up." and "shop.models" in pricing.imports
    cart = next(m for m in index.modules if m.path == "shop/cart.py")
    assert "Cart.add" in [m.qualname for c in cart.classes for m in c.methods]


def test_tests_and_conftest_are_not_indexed(index):
    assert not any("test_" in m.path or "conftest" in m.path for m in index.modules)


def test_baseline_passes_and_nothing_is_excluded(index):
    assert index.baseline.ok and index.baseline.passed == 36 and index.baseline.excluded_modules == []
    assert len(index.usable_modules()) >= 6


def test_failing_module_is_excluded(tmp_path):
    broken = tmp_path / "repo"
    shutil.copytree(REPO, broken, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    (broken / "tests" / "test_cart.py").write_text("def test_always_fails():\n    assert False\n")
    index = analyze_repo(broken, BOX)
    assert index.baseline.excluded_modules == ["shop/cart.py"] and not index.baseline.ok
    assert "shop/cart.py" not in [m.path for m in index.usable_modules()]
    assert "shop/pricing.py" in [m.path for m in index.usable_modules()]


def test_summary_lists_signatures(index):
    text = index.summary()
    assert "def calculate_tax(" in text and "class Cart:" in text
