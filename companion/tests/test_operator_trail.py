# -*- coding: utf-8 -*-
"""逐步留证（12-22）：只在开关打开时装；每步先记打算、做完记读到什么并存图；不改录单结果；停下时最后几步已在盘上；不记账号密码。"""
from __future__ import annotations

import json

from _fake_express import FakeBook, FakeExpress, samples

from companion.express_operator import recipe as R
from companion.express_operator import trail as T
from companion.express_operator.engine import Engine
from companion.express_operator.evidence import Evidence, prune

RECIPE = R.load()


def _run(tmp_path, draft, **fake):
    sim = FakeExpress(RECIPE.data, **fake)
    sim.screenshot = lambda size: sim.do({"do": "screenshot"})
    evidence = Evidence(tmp_path / "evidence", "b1", now=lambda: 0.0)
    trail = T.Trail(evidence)
    engine = Engine(T.TrailDesk(sim, trail), RECIPE, FakeBook(sim), evidence=evidence.save, sleep=lambda _s: None)
    engine.trail = trail
    trail.engine = engine
    rec = engine.run(draft)
    lines = [json.loads(line) for line in (evidence.dir / "trail.jsonl").read_text(encoding="utf-8").splitlines()]
    return rec, lines, evidence


def test_the_switch_is_a_file_on_this_computer(tmp_path):
    assert not T.enabled(tmp_path)
    (tmp_path / T.SWITCH).write_text("")
    assert T.enabled(tmp_path)


def test_every_step_is_written_with_what_was_planned_read_and_a_picture(tmp_path):
    rec, lines, evidence = _run(tmp_path, samples()[2])
    assert rec["outcome"] == "saved" and rec["readback"]["ok"]
    plans, done = ([line for line in lines if line["kind"] == kind] for kind in ("next", "done"))
    assert len(plans) == len(done) and [p["n"] for p in plans] == [d["n"] for d in done]
    assert all((evidence.dir / d["shot"]).is_file() for d in done)
    typed = next(p for p in plans if p["at"] == "line1.qty" and any(a["do"] == "type" for a in p["plan"]))
    assert {"do": "type", "text": "3"} in typed["plan"]
    assert any(line["kind"] == "read" and line["at"] == "line1.qty" and line["focus"]["seen"] == "3" for line in lines)
    assert any(line["kind"] == "event" and line["event"] == "saved" for line in lines)


def test_a_stopped_document_has_its_last_steps_on_disk_and_everything_expires_together(tmp_path):
    draft = samples()[2]
    draft.lines[0].loc = "99"
    rec, lines, evidence = _run(tmp_path, draft)
    assert rec["reason"] == "warehouse_missing"
    assert any(line["at"] == "line1.loc" and line.get("boxes") for line in lines if line["kind"] == "done")
    assert prune(tmp_path / "evidence", now=lambda: 40 * 86400.0) == ["b1"]
    assert [p.name for p in evidence.dir.iterdir()] == ["_batch.json"]


def test_the_oldest_pictures_go_first_and_passwords_are_never_written(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "SHOTS_MAX", 5)
    _rec, lines, evidence = _run(tmp_path, samples()[2])
    assert len(list(evidence.dir.glob("trail-*.png"))) == 5
    assert T._brief({"do": "login_fill", "user": "BIT9", "password": "secret"}) == {"do": "login_fill", "user": "***", "password": "***"}
