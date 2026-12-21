"""Проверки классов ошибок, которые глазами не видны: их ловит разбор кода.

Каждая такая ошибка уже случалась в этом проекте или в похожих: повтор ключа в словаре тихо
перекрывает первый, «изменяемое» значение по умолчанию живёт между вызовами, голый except
прячет настоящую причину сбоя, а сравнение с None через == ломается на объектах с __eq__.
"""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "govorilka"


def python_files() -> list[Path]:
    return sorted(PACKAGE.rglob("*.py"))


def parse(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"), str(path))


def test_package_has_files():
    assert len(python_files()) > 20  # проверка не должна проходить «вхолостую»


def test_no_duplicate_keys_in_dicts():
    problems = []
    for path in python_files():
        for node in ast.walk(parse(path)):
            if not isinstance(node, ast.Dict):
                continue
            seen = {}
            for key in node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, (str, int)):
                    if key.value in seen:
                        problems.append(f"{path.name}:{key.lineno}: «{key.value}» повторяется "
                                        f"(первый раз в строке {seen[key.value]}) — первый ключ молча пропадёт")
                    seen[key.value] = key.lineno
    assert problems == []


def test_no_duplicate_keyword_arguments():
    # def f(x, **kw) и вызов f(x=1, x=2) — SyntaxError у интерпретатора, но **{...} и явный ключ
    # рядом в вызове дают тихую подмену значения
    problems = []
    for path in python_files():
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.Call):
                seen = set()
                for keyword in node.keywords:
                    if keyword.arg is None:
                        continue
                    if keyword.arg in seen:
                        problems.append(f"{path.name}:{keyword.lineno}: аргумент «{keyword.arg}» передан дважды")
                    seen.add(keyword.arg)
    assert problems == []


def test_no_mutable_default_arguments():
    problems = []
    for path in python_files():
        for node in ast.walk(parse(path)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            defaults = list(node.args.defaults) + [d for d in node.args.kw_defaults if d is not None]
            for default in defaults:
                if isinstance(default, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)):
                    problems.append(f"{path.name}:{node.lineno}: у «{node.name}» изменяемое значение по умолчанию — "
                                    "оно общее для всех вызовов")
    assert problems == []


def test_no_bare_except():
    problems = []
    for path in python_files():
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                problems.append(f"{path.name}:{node.lineno}: голый except — прячет и опечатку, и Ctrl+C")
    assert problems == []


def test_nothing_is_compared_with_none_by_equality():
    # == None вызывает __eq__ объекта: у numpy-массива это массив, и «if x == None» падает
    problems = []
    for path in python_files():
        for node in ast.walk(parse(path)):
            if not isinstance(node, ast.Compare):
                continue
            for operation, comparator in zip(node.ops, node.comparators):
                if isinstance(operation, (ast.Eq, ast.NotEq)) and isinstance(comparator, ast.Constant) \
                        and comparator.value is None:
                    problems.append(f"{path.name}:{node.lineno}: сравнение с None через ==/!= — нужно is/is not")
    assert problems == []


@pytest.mark.parametrize("path", python_files(), ids=lambda p: p.name)
def test_every_module_compiles(path):
    # файл с синтаксической ошибкой не заметен, пока до него не дойдёт запуск
    compile(path.read_text(encoding="utf-8"), str(path), "exec")


# --- Ворота качества не должны слабеть молча ---------------------------------------------------
# ruff и mypy запускаются в CI отдельными шагами, но конфиг может «потерять» правило во время
# правки, и тогда ошибки снова начнут копиться до следующего аудита. Эти проверки читают сами
# конфиги: набор правил обязан остаться прежним, а шаги проверки — на месте.

ROOT = Path(__file__).resolve().parent.parent


def lint_config() -> dict:
    import tomllib

    with (ROOT / "ruff.toml").open("rb") as file:
        return tomllib.load(file)["lint"]


def test_ruff_keeps_bug_prone_rules():
    lint = lint_config()
    for rule in ("E4", "E7", "E9", "F", "B", "PLW", "S"):
        assert rule in lint["select"], f"правило {rule} пропало из select — ошибки этого класса снова не ловятся"


def test_ruff_does_not_ignore_bug_prone_rules():
    # игнорировать можно только то, что проверено вручную при аудите; F/B/E9 глушить нельзя —
    # это как раз неопределённые имена, битые вызовы и синтаксис
    for rule in ("E4", "E7", "E9", "F", "B"):
        assert rule not in lint_config()["ignore"], f"правило {rule} заглушено — эти ошибки обязаны валить проверку"


def test_mypy_gate_is_strict_and_has_files():
    config = (ROOT / "mypy.ini").read_text(encoding="utf-8")
    assert "strict = True" in config, "строгая проверка типов выключена"
    checked = config.split("files =", 1)[1].split("show_error_codes", 1)[0]
    modules = [line.strip().rstrip(",") for line in checked.splitlines() if line.strip().startswith("govorilka/")]
    assert len(modules) >= 5, "список проверяемых модулей сузился почти до нуля"
    for module in modules:
        assert (ROOT / module).is_file(), f"в mypy.ini указан несуществующий файл: {module}"


def test_ci_runs_the_quality_gates():
    workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "ruff check" in workflow, "ruff не запускается в CI"
    assert "python -m mypy" in workflow, "mypy не запускается в CI"


def test_quality_tools_are_pinned():
    dev = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
    for tool in ("ruff", "mypy"):
        pinned = [line for line in dev.splitlines() if line.startswith(tool + "==")]
        assert pinned, f"{tool} не закреплён в requirements-dev.txt: новая версия правил внезапно уронит CI"


def test_mypy_covers_the_audio_layer_and_voice_memory():
    """Запись звука и память голосов — тоже ядро: ошибка типа там теряет звук или подпись, а не косметику."""
    config = (ROOT / "mypy.ini").read_text(encoding="utf-8")
    for module in ("govorilka/audio_linux.py", "govorilka/audio_base.py", "govorilka/voices.py"):
        assert module in config, f"{module} выпал из строгой проверки типов"
