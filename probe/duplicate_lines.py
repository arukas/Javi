"""Count source lines in repeated runs of three consecutive Python statements."""
import argparse
import ast
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def sources(revision):
    if revision is None:
        for path in sorted((ROOT / "src").rglob("*.py")):
            yield str(path.relative_to(ROOT)), path.read_text()
    else:
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=ROOT, text=True)

        for name in sorted(git("ls-tree", "-r", "--name-only", revision, "src").splitlines()):
            if name.endswith(".py"):
                yield name, git("show", f"{revision}:{name}")


def duplicate_lines(files):
    seen = set()
    repeated = set()
    for name, source in files:
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.Module, ast.ClassDef)):
                continue
            for _, block in ast.iter_fields(node):
                if not isinstance(block, list) or not all(isinstance(s, ast.stmt) for s in block):
                    continue
                for group in zip(block, block[1:], block[2:]):
                    signature = tuple(ast.dump(stmt) for stmt in group)
                    if signature in seen:
                        for stmt in group:
                            repeated.update((name, n) for n in range(stmt.lineno, stmt.end_lineno + 1))
                    seen.add(signature)
    return len(repeated)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", nargs="?", help="git revision (default: working tree)")
    args = parser.parse_args()
    block = "def f():\n    one()\n    two()\n    three()\n    four()\n"
    assert duplicate_lines([("a.py", block), ("b.py", block)]) == 4
    print(duplicate_lines(sources(args.revision)))
