"""What an install gets: the wheel pipx or uv builds from the repo must hold the whole app."""

from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from huntdesk.ai import client

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "huntdesk"


@pytest.fixture(scope="module")
def wheel(tmp_path_factory: pytest.TempPathFactory) -> zipfile.ZipFile:
    # Build from a clean copy, so leftovers from an earlier build can't sneak into this one.
    source = tmp_path_factory.mktemp("source")
    shutil.copytree(PACKAGE, source / "huntdesk", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copy(ROOT / name, source / name)
    out = tmp_path_factory.mktemp("wheel")
    # The same build pip or uv runs, called directly: offline, and no pip needed.
    build = "import sys; from setuptools import build_meta; build_meta.build_wheel(sys.argv[1])"
    subprocess.run(
        [sys.executable, "-c", build, str(out)],
        check=True,
        cwd=source,
        capture_output=True,
    )
    (built,) = out.glob("huntdesk-*.whl")
    return zipfile.ZipFile(built)


def test_every_file_of_the_app_is_in_the_wheel(wheel: zipfile.ZipFile) -> None:
    names = set(wheel.namelist())
    missing = [
        path.relative_to(ROOT).as_posix()
        for path in PACKAGE.rglob("*")
        if path.is_file()
        and "__pycache__" not in path.parts
        and path.relative_to(ROOT).as_posix() not in names
    ]
    assert missing == []


def test_the_prompts_are_in_the_wheel(wheel: zipfile.ZipFile) -> None:
    names = set(wheel.namelist())
    for name in ("triage.md", "lead.md", "extend.md", "detection.md", "sigma_fix.md"):
        assert f"huntdesk/prompts/{name}" in names
    assert "huntdesk/prompts/examples/sigma_example.yml" in names


def test_the_app_reads_prompts_from_inside_the_package() -> None:
    assert client.PROMPTS.is_relative_to(PACKAGE)
    assert (client.PROMPTS / "lead.md").is_file()


def test_the_wheel_gives_a_huntdesk_command(wheel: zipfile.ZipFile) -> None:
    (entry_points,) = [n for n in wheel.namelist() if n.endswith(".dist-info/entry_points.txt")]
    text = wheel.read(entry_points).decode()
    assert "[console_scripts]" in text
    assert "huntdesk = huntdesk.__main__:main" in text


def test_starting_hunt_desk_prints_no_warnings() -> None:
    """The first thing a new user sees is the terminal: it shouldn't open with a scary warning."""
    started = subprocess.run(
        [sys.executable, "-c", "import huntdesk.__main__"],
        capture_output=True,
        text=True,
        check=True,
        cwd=ROOT,
    )
    assert started.stderr == ""


def test_the_wheel_carries_the_mit_licence(wheel: zipfile.ZipFile) -> None:
    names = wheel.namelist()
    (metadata,) = [n for n in names if n.endswith(".dist-info/METADATA")]
    assert "License-Expression: MIT" in wheel.read(metadata).decode()
    assert any(n.endswith(".dist-info/licenses/LICENSE") for n in names)
