"""tools/render_config.py and tools/deploy_esp32.sh, the board is a directory behind a fake mpremote."""

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
SPEC = importlib.util.spec_from_file_location("render_config", ROOT / "tools" / "render_config.py")
render_config = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(render_config)

TEMPLATE = '{"wifi": {"ssid": "net", "passphrase": "{{WIFI_PASSWORD}}"}, "sensorId": "unit"}\n'
SECRET = 'pa"ss\\w$rd#1'

MPREMOTE = f"""#!{sys.executable}
import io, os, shutil, sys
board = os.environ["FAKE_BOARD"]
args = sys.argv[3:]  # connect <dev>
if args[0] == "cp":
    recursive = "-r" in args
    *src, dst = [a for a in args[1:] if a != "-r"]
    real = lambda p: os.path.join(board, p[1:]) if p.startswith(":") else p
    for s in src:
        d = real(dst)
        if os.path.isdir(d):
            d = os.path.join(d, os.path.basename(real(s)))
        shutil.copytree(real(s), d, dirs_exist_ok=True) if recursive else shutil.copyfile(real(s), d)
elif args[0] == "exec" and "sensorId" in args[1]:
    os.chdir(board)
    exec(args[1])
"""


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A small copy of the repo with a private template, and an empty board."""
    root = tmp_path / "repo"
    (root / "ph4_sense").mkdir(parents=True)
    (root / "ph4_sense" / "sense.py").write_text("new\n")
    shutil.copytree(ROOT / "tools", root / "tools", ignore=shutil.ignore_patterns("__pycache__"))
    (root / "isense_x").mkdir()
    for name in ("main.py", "boot.py", "extra.py"):
        (root / "isense_x" / name).write_text("new\n")
    (root / "private" / "isense_x").mkdir(parents=True)
    (root / "private" / "isense_x" / "config.json").write_text(TEMPLATE)
    (root / ".env").write_text(f"# comment\nOTHER=1\nWIFI_PASSWORD='{SECRET}'\n")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "mpremote").write_text(MPREMOTE)
    (tmp_path / "bin" / "mpremote").chmod(0o755)
    (tmp_path / "board").mkdir()
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_BOARD", str(tmp_path / "board"))
    monkeypatch.delenv("WIFI_PASSWORD", raising=False)
    monkeypatch.delenv("PH4_PRIVATE_DIR", raising=False)
    return root


def run(repo, tool, *args):
    return subprocess.run([str(repo / "tools" / tool), *args], capture_output=True, text=True)


def fill_board(repo, sensor_id):
    board = repo.parent / "board"
    (board / "ph4_sense").mkdir()
    (board / "ph4_sense" / "sense.py").write_text("old\n")
    (board / "main.py").write_text("old\n")
    (board / "boot.py").write_text("old\n")
    (board / "config.json").write_text(json.dumps({"sensorId": sensor_id, "old": True}))
    return board


def password_on(board):
    return json.loads((board / "config.json").read_text())["wifi"]["passphrase"]


def test_render_writes_a_private_file(repo):
    res = run(repo, "render_config.py", "isense_x")
    out = repo / "isense_x" / "config.json"
    assert res.returncode == 0, res.stderr
    assert json.loads(out.read_text())["wifi"]["passphrase"] == SECRET
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert SECRET not in res.stdout + res.stderr
    assert run(repo, "render_config.py", "--all", "--check").returncode == 0


def test_render_missing_password(repo):
    (repo / ".env").write_text("")
    res = run(repo, "render_config.py", "isense_x")
    assert res.returncode == 1 and "WIFI_PASSWORD" in res.stderr
    assert not (repo / "isense_x" / "config.json").exists()


def test_render_yaml_escaping_and_quotes():
    yaml = pytest.importorskip("yaml")
    text = render_config.render('wifi:\n  password: "{{P}}"  # {{ not_a_name }}\n', {"P": SECRET}, "config.yml")
    assert yaml.safe_load(text)["wifi"]["password"] == SECRET
    with pytest.raises(ValueError, match="double quotes"):
        render_config.render("password: {{P}}\n", {"P": "x"}, "config.yml")


def test_update_keeps_the_config_of_the_board(repo):
    board = fill_board(repo, "unit")
    (repo / ".env").unlink()  # an update needs no password
    res = run(repo, "deploy_esp32.sh", "isense_x")
    assert res.returncode == 0, res.stdout + res.stderr
    assert json.loads((board / "config.json").read_text())["old"]
    assert (board / "ph4_sense" / "sense.py").read_text() == (board / "extra.py").read_text() == "new\n"
    assert next((repo / "isense_x" / "build").glob("*/backup/main.py")).read_text() == "old\n"


@pytest.mark.parametrize("mode", ["--config", "--install"])
def test_config_goes_to_the_board_and_not_to_the_disk(repo, mode):
    board = fill_board(repo, "unit") if mode == "--config" else repo.parent / "board"
    res = run(repo, "deploy_esp32.sh", "isense_x", mode)
    assert res.returncode == 0, res.stdout + res.stderr
    assert password_on(board) == SECRET
    assert SECRET not in res.stdout + res.stderr
    left = [p for p in repo.rglob("config.json") if "private" not in p.parts and "backup" not in p.parts]
    assert left == []


@pytest.mark.parametrize("args, board_id", [([], "other"), (["--config"], "other"), (["--install"], "unit")])
def test_wrong_board_is_not_touched(repo, args, board_id):
    board = fill_board(repo, board_id)
    assert run(repo, "deploy_esp32.sh", "isense_x", *args).returncode == 1
    assert (board / "main.py").read_text() == "old\n" and json.loads((board / "config.json").read_text())["old"]


def test_new_board_needs_install(repo):
    assert run(repo, "deploy_esp32.sh", "isense_x").returncode == 1
    assert list((repo.parent / "board").iterdir()) == []


def test_missing_password_stops_before_the_board(repo):
    (repo / ".env").unlink()
    board = fill_board(repo, "unit")
    assert run(repo, "deploy_esp32.sh", "isense_x", "--config").returncode == 1
    assert (board / "main.py").read_text() == "old\n"


def test_without_a_private_repo_the_local_config_is_used(repo):
    shutil.rmtree(repo / "private")
    (repo / "isense_x" / "config.json").write_text(json.dumps({"wifi": {"passphrase": "own"}, "sensorId": "unit"}))
    assert run(repo, "deploy_esp32.sh", "isense_x", "--install").returncode == 0
    assert password_on(repo.parent / "board") == "own"
