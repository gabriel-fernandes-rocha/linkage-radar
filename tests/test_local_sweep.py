"""Varredura do LinkedIn no computador: 1x por dia e publicação sem conflito."""
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
pytest.importorskip("playwright")

import linkedin_local as L  # noqa: E402
from sources import network  # noqa: E402


def _prepare(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(L, "STAMP", tmp_path / "s" / "stamp.txt")
    monkeypatch.setattr(L, "LOG", tmp_path / "l.log")
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setattr(L, "publicar", lambda *a: None)
    monkeypatch.setattr(sys, "argv", ["linkedin_local.py"])

    def boom(*a, **k):
        calls.append(1)
        raise RuntimeError("quebrou no meio")

    monkeypatch.setattr(L, "navegador", boom)
    return calls


def test_runs_once_a_day_even_if_it_crashes(monkeypatch, tmp_path):
    calls = _prepare(monkeypatch, tmp_path)
    with pytest.raises(RuntimeError):
        L.main()
    assert L.STAMP.read_text() == date.today().isoformat()
    assert L.main() == 0 and L.main() == 0  # religou o PC duas vezes
    assert len(calls) == 1


def test_runs_again_next_day(monkeypatch, tmp_path):
    calls = _prepare(monkeypatch, tmp_path)
    L.STAMP.parent.mkdir()
    L.STAMP.write_text("2020-01-01")
    with pytest.raises(RuntimeError):
        L.main()
    assert len(calls) == 1


def test_conflict_markers_are_recovered(tmp_path):
    p = tmp_path / "c.json"
    p.write_text('[\n<<<<<<< Updated upstream\n {"nome": "A", "url": "a"},\n=======\n {"nome": "B", "url": "b"},\n'
                 '>>>>>>> Stashed changes\n {"nome": "C", "url": "c"}\n]', "utf-8")
    assert {x["nome"] for x in network.load(p)} == {"A", "B", "C"}


def test_publish_merges_with_what_the_cloud_published(monkeypatch, tmp_path):
    run = lambda cwd, *a: subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True)
    remote, pc, cloud = tmp_path / "r.git", tmp_path / "pc", tmp_path / "cloud"
    run(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    run(tmp_path, "clone", "-q", str(remote), str(pc))
    for k, v in (("user.name", "t"), ("user.email", "t@t")):
        run(pc, "config", k, v)
    (pc / "data/brasil").mkdir(parents=True)
    (pc / "data/logs").mkdir()
    base = [{"nome": "Base", "titulo": "Base", "url": "https://x/base", "desde": "2026-01-01"}]
    for f in ("people", "companies"):
        (pc / f"data/brasil/{f}.json").write_text(json.dumps(base, indent=1), "utf-8")
    (pc / "data/logs/l.log").write_text("x\n", "utf-8")
    run(pc, "add", "-A"), run(pc, "commit", "-qm", "base"), run(pc, "push", "-q", "-u", "origin", "HEAD:main")
    run(tmp_path, "clone", "-q", str(remote), str(cloud))
    for k, v in (("user.name", "c"), ("user.email", "c@c")):
        run(cloud, "config", k, v)
    (cloud / "data/brasil/companies.json").write_text(json.dumps(
        [{"nome": "Nuvem", "titulo": "Nuvem", "url": "https://x/nuvem", "desde": "2026-01-02"}] + base, indent=1), "utf-8")
    run(cloud, "commit", "-qam", "coleta"), run(cloud, "push", "-q")

    monkeypatch.setattr(L, "ROOT", pc)
    monkeypatch.setattr(L, "LOG", pc / "data/logs/l.log")
    monkeypatch.setattr(L, "OUT", pc / "data/brasil/linkedin_local.json")
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    L.publicar([], [{"nome": "Local", "titulo": "Local", "url": "https://x/local"}], [])
    run(cloud, "pull", "-q")
    got = {x["nome"] for x in json.loads((cloud / "data/brasil/companies.json").read_text("utf-8"))}
    assert got == {"Base", "Nuvem", "Local"}
