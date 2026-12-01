"""Result files written before the receipt-based asset fields existed still work with decide, summaries and recover."""
import hashlib
import json
import sys
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "svg_template_eval"))

import decide as decide_mod  # noqa: E402
import request_builder  # noqa: E402
import run_eval  # noqa: E402

NEW_FIELDS = {"vector_slots_offered": 4, "vector_slots_used": 3, "drawn_pictures_offered": 2,
              "drawn_pictures_required": 2, "drawn_pictures_placed": 1, "picture_jobs_requested": 2,
              "picture_jobs_accepted": 2, "picture_jobs_rejected": 0}


def _run(cell, number, extra=None):
    identity = {key: hashlib.sha256(f"{cell}:{key}".encode()).hexdigest() for key in decide_mod.CONDITION_KEYS}
    record = {"run": number, "completed": True, "cell": cell, "pages": 10, "seconds": 90 + number,
              "fallback_pages": 2, "first_try_ok": 8, "icons": 5, "condition_identity": identity,
              "evaluation_identity": {"code_revision": "runtime-source", "policy_revision": 5,
                                      "policy_sha256": "policy-digest",
                                      "generation_config_sha256": identity["generation_config_sha256"]}}
    record.update(extra or {})
    return record


def _result(label, runs):
    return {"schema_version": 2, "label": label, "runs": runs, "requested_runs": len(runs),
            "completed_runs": len(runs), "cells": sorted({run["cell"] for run in runs})}


def _write(path, result):
    path.write_text(json.dumps(result), encoding="utf-8")
    return str(path)


def _arms():
    old = _result("old", [_run("x", 1), _run("x", 2), _run("y", 1)])
    mixed = _result("new", [_run("x", 1, NEW_FIELDS), _run("x", 2), _run("y", 1, NEW_FIELDS)])
    return old, mixed


def test_decide_accepts_old_old_and_old_new_mixes(tmp_path, capsys):
    old, mixed = _arms()
    for left, right in ((old, old), (old, mixed), (mixed, old), (mixed, mixed)):
        report = decide_mod.decide(left, right)
        assert "icons" in report and "fallback_rate" in report
        assert ("drawn_pictures_placed" in report) == (left is mixed or right is mixed)
        decide_mod.format_table(report, left["label"], right["label"])
    run_eval.decide_command(Namespace(a=_write(tmp_path / "a.json", old), b=_write(tmp_path / "b.json", mixed),
                                      json_out=str(tmp_path / "out.json")))
    assert "old" in capsys.readouterr().out
    assert json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))


def test_summaries_cover_only_the_runs_that_carry_a_field():
    old, mixed = _arms()
    assert "drawn_pictures_placed" not in run_eval.summarize(old["runs"])
    summary = run_eval.summarize(mixed["runs"])
    assert summary["drawn_pictures_placed"]["n"] == 2 and summary["icons"]["n"] == 3
    assert run_eval.attempt_accounting(old["runs"], 3)["completion_rate"] == 1.0


def _args(tmp_path, label):
    return Namespace(label=label, out=str(tmp_path), runs=2, judge_references=None, judge_anchor_high=None,
                     judge_anchor_low=None, inputs="x", templates=["t"], after=None, after_dsn=None,
                     app_dir=None, dsn="unused")


def test_write_result_summarises_old_and_mixed_runs(tmp_path):
    _, mixed = _arms()
    result = run_eval._write_result(_args(tmp_path, "m"), None, mixed["runs"], 3, quiet=True, cells=["x", "y"])
    assert result["completed_runs"] == 3 and "icons" in result["summary"]
    assert json.loads((tmp_path / "m.json").read_text(encoding="utf-8"))["label"] == "m"


def test_recover_keeps_old_records_and_resummarises_them(tmp_path, monkeypatch, capsys):
    old, _ = _arms()
    _write(tmp_path / "r.json", {**old, "label": "r"})

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, *args):
            pass

        def fetchall(self):
            return []

    class Conn:
        cursor = staticmethod(lambda: Cursor())

    spec = {"id": "t", "pin": {}}
    monkeypatch.setattr(run_eval, "_db", lambda dsn: Conn())
    monkeypatch.setattr(request_builder, "load_template_spec", lambda path: spec)
    monkeypatch.setattr(request_builder, "list_inputs", lambda: ["x"])
    monkeypatch.setattr(request_builder, "build_cells", lambda names, specs: [
        {"cell": "x__t", "input": "x", "template": "t", "payload": {}, "spec": spec}])
    monkeypatch.setattr(request_builder, "judge_selection", lambda *a: None)
    run_eval.recover(_args(tmp_path, "r"))
    saved = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert len(saved["runs"]) == 3 and "no generation dispatched" in capsys.readouterr().out
    assert saved["summary"]["icons"]["n"] == 3
