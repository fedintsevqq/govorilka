"""Файлы сборки GitHub Actions: YAML обязан разбираться, иначе весь релиз падает до первого шага.

Один раз настоящий перевод строки внутри printf в workflow-файле уронил сборку на main: GitHub отвечал
«This run likely failed because of a workflow file issue», а не показывал, где ошибка.
"""

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")  # в CI есть pyyaml; без него проверку не выдумываем

WORKFLOWS = sorted((Path(__file__).resolve().parent.parent / ".github" / "workflows").glob("*.yml"))


def test_all_workflows_parse():
    assert WORKFLOWS, "нет файлов workflow"
    for path in WORKFLOWS:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(data, dict) and "jobs" in data, path.name
        for name, job in data["jobs"].items():
            for step in job.get("steps", []):
                if "run" in step:
                    assert isinstance(step["run"], str) and step["run"].strip(), f"{path.name}: {name}"


def test_linux_release_builds_appimage_and_deb():
    # пункт плана: рядом с tar.gz в релизе лежат .deb и AppImage
    release = yaml.safe_load((Path(__file__).resolve().parent.parent / ".github" / "workflows" / "release.yml")
                             .read_text(encoding="utf-8"))
    runs = " ".join(step.get("run", "") for step in release["jobs"]["linux"]["steps"])
    assert "tools/make_deb.sh" in runs
    assert "tools/make_appimage.sh" in runs
    upload = [step for step in release["jobs"]["linux"]["steps"] if str(step.get("uses", "")).startswith("actions/upload-artifact")][0]
    assert "linux-x64.AppImage" in upload["with"]["path"]
