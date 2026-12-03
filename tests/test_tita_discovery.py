"""A Codex skills-directory install exposes both commands and starts the Tita runner."""
import json
from pathlib import Path
import shutil
import subprocess
import sys


def test_sibling_install_discovers_both_skills_and_loads_engine(tmp_path):
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / ".codex-plugin/plugin.json").read_text())
    install = tmp_path / "installed skills"
    shutil.copytree(root / manifest["skills"], install)
    discovered = {p.parent.name: p.read_text() for p in install.glob("*/SKILL.md")}
    assert set(discovered) >= {"tita", "last30days"}
    assert "name: tita\n" in discovered["tita"] and "scripts/tita.py" in discovered["tita"]
    assert "LAST30DAYS_HOST=grok-bot" in discovered["tita"]
    assert "unset LAST30DAYS_X_HOST_LANE" in discovered["tita"]
    assert "name: last30days\n" in discovered["last30days"]
    proc = subprocess.run([sys.executable, "-I", str(install / "tita/scripts/tita.py"), "--help"],
                          cwd=tmp_path, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert "--save-dir" in proc.stdout
    review = subprocess.run([sys.executable, "-I", str(install / "tita/scripts/tita_review.py"), "--help"],
                            cwd=tmp_path, capture_output=True, text=True)
    assert review.returncode == 0, review.stderr
    assert "--discard" in review.stdout
