"""Admin routes pick partial vs full page through ``is_htmx`` only (#970).

``is_htmx`` (src/api/admin/deps.py) is where a request's HTMX headers are read:
``HX-Request`` alone isn't enough to answer with a fragment — a boosted
navigation (``HX-Boosted``) and a history-cache-miss restore
(``HX-History-Restore-Request``) both carry it and both swap into ``<body>``.
A route that reads ``HX-Request`` itself skips those guards, so this sweep
fails on any read of the header outside ``ALLOWED``.
"""

import ast
from pathlib import Path

_ADMIN = Path("src/api/admin")

# path → why reading HX-Request directly is right there.
ALLOWED = {
    "src/api/admin/deps.py": "is_htmx itself",
    "src/api/admin/dup_badges.py": (
        "badge endpoints answer only htmx-fetched badges (400 otherwise); never a"
        " pushed URL, so never a history restore or a boosted navigation"
    ),
}


def _is_hx_request(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.lower() == "hx-request"
    )


def _reads(tree: ast.AST) -> list[int]:
    """Line numbers that read the HX-Request header: .get(…), [...] or `in`."""
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "get" and node.args and _is_hx_request(node.args[0]):
                lines.append(node.lineno)
        elif isinstance(node, ast.Subscript) and _is_hx_request(node.slice):
            lines.append(node.lineno)
        elif isinstance(node, ast.Compare) and _is_hx_request(node.left):
            if any(isinstance(op, ast.In | ast.NotIn) for op in node.ops):
                lines.append(node.lineno)
    return sorted(lines)


def _offenders() -> list[str]:
    found = []
    for path in sorted(_ADMIN.rglob("*.py")):
        if path.as_posix() in ALLOWED:
            continue
        for line in _reads(ast.parse(path.read_text())):
            found.append(f"{path.as_posix()}:{line}")
    return found


def test_no_admin_route_reads_hx_request_outside_is_htmx():
    assert _offenders() == [], "read HX-Request through is_htmx(request) instead"


def test_the_sweep_sees_each_spelling():
    """Guard the guard: the three ways a route could read the header."""
    src = (
        'a = request.headers.get("HX-Request")\n'
        'b = request.headers["hx-request"]\n'
        'c = "HX-Request" in request.headers\n'
        'd = request.headers.get("HX-Boosted")\n'
    )
    assert _reads(ast.parse(src)) == [1, 2, 3]


def test_allowed_paths_exist():
    for path in ALLOWED:
        assert Path(path).is_file(), path
