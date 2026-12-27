"""Deck's folders are layers: a module imports from its own layer and the ones below it, never above, and never in a circle."""
import ast
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = {".".join(p.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__"): p
         for p in sorted((ROOT / "deck").rglob("*.py"))}


def package(name: str) -> list[str]:
    return name.split(".") if FILES[name].name == "__init__.py" else name.split(".")[:-1]


def absolute(name: str, target: str) -> str:
    level = len(target) - len(target.lstrip("."))
    if not level:
        return target
    base = package(name)
    return ".".join([*base[:len(base) - level + 1], *filter(None, [target[level:]])])


def named(name: str) -> Iterator[str]:
    """Every module or module attribute this file imports, including import_module("...") inside functions."""
    for node in ast.walk(ast.parse(FILES[name].read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            source = absolute(name, "." * node.level + (node.module or ""))
            yield from (f"{source}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Call) and ast.unparse(node.func).endswith("import_module") \
                and isinstance(node.args[0], ast.Constant):
            yield absolute(name, str(node.args[0].value))


def imports(name: str) -> set[str]:
    found = {t if t in FILES else t.rpartition(".")[0] for t in named(name)}
    return {t for t in found if t in FILES and t != name}


# From the bottom up. deck/bridge holds the chat side of each agent, so it belongs with agents.
LAYERS = [{"core"}, {"agents", "bridge"}, {"hosts"}, {"features"}, {"api"}]
# Programs that start on their own. They may use any layer, and nothing imports them.
PROGRAMS = {"server", "auth", "cli", "chat_bridge", "deck_mcp", "computer_mcp", "subagent_context"}


def layer(name: str) -> int:
    folder = name.split(".")[1]
    if folder in PROGRAMS:
        return len(LAYERS)
    return next(i for i, folders in enumerate(LAYERS) if folder in folders)


GRAPH = {name: imports(name) for name in FILES}


def test_no_module_imports_itself_through_others():
    done: set[str] = set()

    def visit(name: str, path: tuple[str, ...]) -> None:
        assert name not in path, "circular imports: " + " -> ".join([*path[path.index(name):], name])
        if name not in done:
            for other in sorted(GRAPH[name]):
                visit(other, (*path, name))
            done.add(name)

    for name in GRAPH:
        visit(name, ())


def test_every_module_is_in_a_layer():
    folders = {name.split(".")[1] for name in FILES if name != "deck"}
    assert folders == set().union(PROGRAMS, *LAYERS), "put the module in one of Deck's folders (see docs/backend.md)"


def test_no_module_imports_a_higher_layer():
    wrong = [f"{name} imports {other}" for name, found in GRAPH.items() if name != "deck"
             for other in sorted(found - {"deck"}) if layer(other) > layer(name)]
    assert not wrong, "\n".join(wrong)
