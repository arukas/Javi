"""Fast offline checks, including documentation-only PRs. Run from any directory."""
import ast
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = '225185d4b0a1a662b36badc2d458cf29bfe4429e'


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).splitlines()


def literal(tree, name):
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if isinstance(target, ast.Name) and target.id == name:
                return ast.literal_eval(node.value)
    raise ValueError(f'No literal for {name}')


def check_history(audit, fixes):
    rows = re.findall(r'^\| ([0-9a-f]{7}(?:、[0-9a-f]{7})*) \| [^|]+ \| (.+) \|$', audit, re.M)
    indexed = []
    for ids, links in rows:
        indexed.extend(ids.split('、'))
        paths = re.findall(r'\]\(\.\./((?:tests|probe)/[^)]+)\)', links)
        if not paths or any(not (ROOT / path).is_file() for path in paths):
            raise ValueError(f'{ids} 的回归入口缺失')
    if sorted(indexed) != sorted(fixes):
        raise ValueError(f'修复索引缺失、重复或过期 {sorted(set(fixes) ^ set(indexed))}')
    return len(indexed)


def check_docs(text, styles, judge, cases, release):
    tones = len(literal(styles, 'BUILTIN'))
    low, high, default = (literal(styles, key + '_PER_TONE') for key in ('MIN', 'MAX', 'DEFAULT'))
    labels = set(literal(judge, 'INTENTS'))
    if {label for _, label in cases} != labels:
        raise ValueError('意图回归的类别与判断层不一致')
    for value in (f'内置 {tones} 种话术', f'候选数 {low}—{high} 条可配置，默认 {default} 条',
                  f'{len(labels)} 类意图', f'{len(cases)} 条回归'):
        if value not in text:
            raise ValueError(f'README 与实现不一致，请核实 {value}')
    stable = re.search(r'^STABLE="\$OUT/([^"]+)"', release, re.M)
    if not stable or f'/releases/latest/download/{stable[1]})' not in text:
        raise ValueError('README 稳定包下载路径与发布产物不一致')


def check_calls(path, tree):
    # The AX adapter can type Unicode only in its verified editor fallback.
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, 'attr', getattr(node.func, 'id', ''))
        if name == 'CGWindowListCreateImage':
            raise ValueError(f'{path}:{node.lineno} 进程内抓图无法超时取消')
        if name in ('CGEventPostToPid', 'CGEventCreateMouseEvent'):
            raise ValueError(f'{path}:{node.lineno} 禁止模拟点击或向指定进程发事件')
        if name in ('CGEventPost', 'CGEventCreateKeyboardEvent'):
            if path != 'src/apps/ax_app.py' or not any(
                    isinstance(fn, ast.FunctionDef) and fn.name == '_type_text' and node in ast.walk(fn)
                    for fn in tree.body):
                raise ValueError(f'{path}:{node.lineno} 未经核验的合成输入')


def main():
    read = lambda name: (ROOT / name).read_text()
    trees = {str(p.relative_to(ROOT)): ast.parse(p.read_text(), filename=str(p))
             for p in (ROOT / 'src').rglob('*.py')}
    for path, tree in trees.items():
        check_calls(path, tree)
    check_docs(read('README.md'), trees['src/styles.py'], trees['src/judge.py'],
               literal(trees['src/judge_zh_test.py'], 'CASES'), read('packaging/release.sh'))
    misplaced = [f for f in git('ls-files', '*.png') if not f.startswith('docs/')]
    if misplaced:
        raise ValueError(f'PNG 位置错误 {misplaced}')
    fixes = [line[:7] for line in git('log', '--no-merges', '--format=%H %s', BASE)
             if line.partition(' ')[2].startswith('fix')]
    count = check_history(read('docs/regression-audit.md'), fixes)
    print(f'已核对 {count} 个修复提交的回归入口、发布文档和输入调用位置')


if __name__ == '__main__':
    main()
