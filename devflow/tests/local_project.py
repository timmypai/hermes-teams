"""Install the canonical gates in a temporary project with a real pytest test module."""
from pathlib import Path
import shutil


def install_project_checks(repo: Path, test_source: str) -> None:
    src = Path(__file__).resolve().parents[1] / "templates" / "repo" / ".devflow"
    dest = repo / ".devflow"
    for filename in ("check.py", "check.sh", "quality.sh", "test.sh"):
        shutil.copy2(src / filename, dest / filename)
    shutil.copytree(src / "rules", dest / "rules")
    with (dest / "config.env").open("a", encoding="utf-8") as cfg:
        cfg.write("DEVFLOW_LINT_CMD='git diff --cached --check -- app test_product.py && python3 -m compileall -q app test_product.py'\n"
                  "DEVFLOW_TEST_CMD='python3 -m pytest -q test_product.py --junitxml=\"$DEVFLOW_JUNIT\"'\n")
    (repo / "test_product.py").write_text(test_source, encoding="utf-8")
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n", encoding="utf-8")
