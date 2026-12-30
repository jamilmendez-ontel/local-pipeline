"""data_raw.raw_timer_activities is retired (migration 307): no pipeline code may use it again."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OLD_TABLE = re.compile(r"raw_timer_activities(?![_a-z])")


def test_no_code_or_workflow_names_the_retired_table():
    files = [p for folder, pattern in (("swift_api_pipeline", "*.py"), ("scripts-reference", "*.py"),
                                       ("scripts", "*.gs"), (".github/workflows", "*.yml"))
             for p in (ROOT / folder).rglob(pattern)
             if "venv" not in p.parts and p != Path(__file__).resolve()]
    assert len(files) > 50
    assert [p.name for p in files if OLD_TABLE.search(p.read_text(encoding="utf-8", errors="replace"))] == []


def test_main_no_longer_offers_the_v1_timer_pipeline():
    run = subprocess.run([sys.executable, "main.py", "--pipeline", "timer"], cwd=ROOT / "swift_api_pipeline",
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 2 and "invalid choice: 'timer'" in run.stderr
