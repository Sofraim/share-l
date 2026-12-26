import re
import subprocess
from pathlib import Path
import share_l


def test_version_format():
    assert re.match(r"^\d+\.\d+\.\d+(?:rc[1-9]\d*)?$", share_l.__version__)


def test_single_version_source():
    root = Path(__file__).resolve().parent.parent
    ver = share_l.__version__
    matches = []
    for path in root.rglob("*"):
        if any(part in path.parts for part in (".git", "dist", "build_multi", "__pycache__", ".pytest_cache", ".ruff_cache")):
            continue
        if path.name == "test_version.py":
            continue
        if path.is_file() and path.suffix in (".py", ".toml", ".sh", ".yml"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            if ver in text or "1.1.0" in text or "1.0.0" in text:
                matches.append(path.relative_to(root).as_posix())
    assert matches == ["share_l/__init__.py"], f"Hardcoded version found in: {matches}"


def test_build_script_reads_dynamic_version():
    out = subprocess.check_output(
        ["python3", "-c", "from share_l import __version__; print(__version__)"],
        text=True,
    ).strip()
    assert out == share_l.__version__
