"""The issue codes the source can produce (ROADMAP rule 6: a check that has never failed is
not trusted).

The codes are read from the syntax tree of ``src/factmodel``: string constants passed as the
code to ``LoadIssue``, to ``issue`` calls, to ``self.add`` and to ``_issue``, and the keys of
every ``HINTS`` map. A code passed as a variable is resolved where the source keeps it: the
privacy patterns, the scope rejection reasons and the codes of the unclear names of a layer. Any
other variable call site fails this test until it is resolved here. Whether a test produces each
code is checked by ``tests/codes_plugin.py`` on a full run with ``FACT_ALL_CODES=1``: a code is
counted when a test makes an issue with it, not when its name appears in a test.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "factmodel"
TESTS = Path(__file__).resolve().parent
# (callee, position of the code argument)
CALLS = {"LoadIssue": 1, ".issue": 1, "issue": 0, "self.add": 0, "_issue": 1}
# variable codes whose values this test reads from the source, by file and expression
RESOLVED = {
    ("gate/stages/privacy.py", "code"),  # the keys of PATTERNS
    ("gate/stages/scope.py", "rejection.reason"),  # the reasons of core/scope.py
    ("gate/stages/layers.py", "code"),  # the codes ``unclear`` of core/roles.py yields
}


def _callee(node: ast.Call) -> str | None:
    f = node.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        if f.attr == "add" and isinstance(f.value, ast.Name) and f.value.id == "self":
            return "self.add"
        if f.attr == "issue":
            return ".issue"
    return None


def _forwards(tree: ast.AST, call: ast.Call, arg: ast.expr) -> bool:
    """The code is the ``code`` parameter of the function the call is in: a forwarder."""
    if not (isinstance(arg, ast.Name) and arg.id == "code"):
        return False
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and any(
            n is call for n in ast.walk(fn)
        ):
            params = [a.arg for a in fn.args.args + fn.args.kwonlyargs]
            if "code" in params and fn.lineno <= call.lineno:
                inner = [
                    g
                    for g in ast.walk(fn)
                    if isinstance(g, ast.FunctionDef)
                    and g is not fn
                    and any(n is call for n in ast.walk(g))
                ]
                if not inner:
                    return True
    return False


def _strings(node: ast.AST) -> set[str]:
    return {
        n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }


def _keys(node: ast.Dict) -> set[str]:
    return {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}


def source_codes() -> tuple[set[str], list[str]]:
    """Every code the source can produce, and the variable call sites it cannot resolve."""
    codes: set[str] = set()
    unresolved: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if any(name.endswith("HINTS") for name in names):
                    codes |= _keys(node.value)
                if rel == "gate/stages/privacy.py" and "PATTERNS" in names:
                    codes |= _keys(node.value)
            if rel == "core/scope.py":
                if isinstance(node, ast.Call) and _callee(node) == "Rejection":
                    codes |= _strings(node.args[1])
                if isinstance(node, ast.FunctionDef) and node.name == "_rejection":
                    for ret in ast.walk(node):
                        if isinstance(ret, ast.Return) and ret.value is not None:
                            codes |= _strings(ret.value)
            if rel == "core/roles.py" and isinstance(node, ast.Yield):
                assert isinstance(node.value, ast.Tuple)
                codes |= _strings(node.value.elts[0])
            if not isinstance(node, ast.Call):
                continue
            position = CALLS.get(_callee(node) or "")
            if position is None or len(node.args) <= position:
                continue
            arg = node.args[position]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                codes.add(arg.value)
            elif (rel, ast.unparse(arg)) not in RESOLVED and not _forwards(tree, node, arg):
                unresolved.append(f"{rel}:{node.lineno}: {ast.unparse(arg)}")
    return codes, unresolved


def test_every_variable_code_is_resolved() -> None:
    assert source_codes()[1] == []


def test_the_walk_finds_the_codes() -> None:
    codes, _ = source_codes()
    assert len(codes) > 50
    assert {"stale_accepted", "no_fingerprint", "missing", "target_set"} <= codes
