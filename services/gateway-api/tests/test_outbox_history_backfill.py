from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path

import httpx
import pytest
from test_outbox_history_delete import load_script, make_batch


@pytest.fixture
def setup(tmp_path, monkeypatch):
    database, deleter, batch, _manifest_path, manifest, snapshot, receipt, ids = (
        make_batch(
            tmp_path=tmp_path,
            monkeypatch=monkeypatch,
            count=2,
        )
    )
    runner = load_script(
        "backfill_runner",
        Path(__file__).resolve().parents[3] / "scripts/run_outbox_history_backfill.py",
    )
    monkeypatch.setattr(runner, "deletion", deleter)
    calls = []

    class Ops:
        args = argparse.Namespace(
            batch_size=2,
            before=manifest["selection"]["before"],
            expected_gateway_revision="a" * 40,
        )

        def health(self):
            calls.append("health")

        def capacity(self, directory):
            calls.append("capacity")

        def absent(self, batch_id):
            calls.append("absent")

        def upload(self, manifest_path, batch_path):
            calls.append("upload")
            return receipt

        def binding_for(self, value):
            assert value == manifest
            calls.append("binding")
            return receipt

        def readback(self, value):
            assert value == snapshot
            calls.append("readback")

        def offload(self, manifest, snapshot, receipt, evidence, execute):
            calls.append("delete" if execute else "dry-run")
            return deleter.validate_and_offload(
                manifest=manifest,
                snapshot=snapshot,
                receipt=receipt,
                expected_gateway_revision="a" * 40,
                actor_subject="test:operator",
                execute=execute,
                evidence_output=evidence if execute else None,
            )

    return argparse.Namespace(
        runner=runner,
        ops=Ops(),
        directory=batch.parent,
        batch=batch,
        manifest=manifest,
        snapshot=snapshot,
        receipt=receipt,
        calls=calls,
        state={"batch_id": manifest["batch_id"], "stage": "exported", "after": None},
        database=database,
        deleter=deleter,
        ids=ids,
    )


def test_default_only_prepares_local_batch(setup):
    s = setup
    result = s.runner.run_batch(s.directory, s.state, s.ops, execute=False)
    assert result["stage"] == "exported"
    assert s.calls == ["health", "capacity"]
    assert s.batch.exists()


def test_complete_sequence_preserves_proofs_and_cleans_only_plaintext(setup):
    s = setup
    result = s.runner.run_batch(s.directory, s.state, s.ops, execute=True)
    assert result["stage"] == "verified"
    assert s.calls == [
        "health",
        "capacity",
        "absent",
        "upload",
        "binding",
        "binding",
        "readback",
        "dry-run",
        "health",
        "capacity",
        "delete",
        "dry-run",
        "readback",
        "health",
    ]
    assert not s.batch.exists()
    assert s.batch.with_suffix(".manifest.json").exists()
    assert s.batch.with_suffix(".receipt.json").stat().st_mode & 0o777 == 0o600
    assert s.batch.with_suffix(".offload.json").exists()
    with s.database.SessionLocal() as db:
        assert db.query(s.deleter.OutboxEvent).count() == 0
        assert db.query(s.deleter.AuditEvent).count() == 3
    # A crash between cleanup and advancing the campaign cursor is resumable.
    assert (
        s.runner.run_batch(s.directory, result, s.ops, execute=True)["stage"]
        == "verified"
    )


@pytest.mark.parametrize("stage", ["exporting", "uploading", "deleting"])
def test_ambiguous_journal_never_blindly_retries(setup, stage):
    s = setup
    s.state["stage"] = stage
    with pytest.raises(ValueError, match="ambiguous"):
        s.runner.run_batch(s.directory, s.state, s.ops, execute=True)
    assert not s.calls
    assert s.batch.exists()


def test_upload_failure_retains_journal_and_plaintext(setup, monkeypatch):
    s = setup

    def fail(*args):
        raise TimeoutError("lost acknowledgement")

    monkeypatch.setattr(s.ops, "upload", fail)
    with pytest.raises(TimeoutError):
        s.runner.run_batch(s.directory, s.state, s.ops, execute=True)
    assert (
        json.loads((s.directory / "pending.json").read_text())["stage"] == "uploading"
    )
    assert "delete" not in s.calls
    assert s.batch.exists()


def test_delete_ack_loss_reconciles_without_second_delete(setup, monkeypatch):
    s = setup
    offload = s.ops.offload

    def lost_ack(*args):
        result = offload(*args)
        if args[-1]:
            raise TimeoutError("lost commit acknowledgement")
        return result

    monkeypatch.setattr(s.ops, "offload", lost_ack)
    with pytest.raises(TimeoutError):
        s.runner.run_batch(s.directory, s.state, s.ops, execute=True)
    state = s.runner.reconcile(s.directory, s.ops)
    assert state["stage"] == "deleted"
    assert s.calls.count("delete") == 1
    assert (
        s.runner.run_batch(s.directory, state, s.ops, execute=True)["stage"]
        == "verified"
    )
    assert s.calls.count("delete") == 1


def test_post_delete_read_failure_keeps_plaintext_and_can_resume(setup, monkeypatch):
    s = setup
    normal = s.ops.readback
    counter = 0

    def fail_second(value):
        nonlocal counter
        counter += 1
        if counter == 2:
            raise TimeoutError("cold store unavailable")
        normal(value)

    monkeypatch.setattr(s.ops, "readback", fail_second)
    with pytest.raises(TimeoutError):
        s.runner.run_batch(s.directory, s.state, s.ops, execute=True)
    assert s.state["stage"] == "deleted"
    assert s.batch.exists()
    s.runner.run_batch(s.directory, s.state, s.ops, execute=True)
    assert s.calls.count("delete") == 1
    assert not s.batch.exists()


def test_receipt_mismatch_prevents_delete(setup, monkeypatch):
    s = setup
    monkeypatch.setattr(
        s.ops, "upload", lambda *a: {**s.receipt, "key_id": "different"}
    )
    with pytest.raises(ValueError, match="receipts differ"):
        s.runner.run_batch(s.directory, s.state, s.ops, execute=True)
    assert "delete" not in s.calls
    assert s.state["stage"] == "uploading"


def test_reconcile_upload_only_reads_remote_and_hot_state(setup):
    s = setup
    s.state["stage"] = "uploading"
    s.runner.save(s.directory / "pending.json", s.state)
    result = s.runner.reconcile(s.directory, s.ops)
    assert result["stage"] == "uploaded"
    assert "upload" not in s.calls and "delete" not in s.calls
    assert s.batch.exists()


def test_empty_export_finishes_without_upload_or_delete(setup, monkeypatch):
    s = setup
    with s.database.SessionLocal() as db:
        db.query(s.deleter.OutboxEvent).update({"status": "pending"})
        db.commit()
    monkeypatch.setattr(s.runner.export, "SessionLocal", s.database.SessionLocal)

    def export_empty(directory, batch_id, cursor):
        return s.runner.export.export_batch(
            output_dir=directory,
            batch_id=batch_id,
            limit=2,
            before=s.runner.export.parse_timestamp(s.ops.args.before),
            gateway_revision="a" * 40,
        )

    monkeypatch.setattr(s.ops, "export", export_empty, raising=False)
    state = {"batch_id": str(uuid.uuid4()), "stage": "new", "after": None}
    assert (
        s.runner.run_batch(s.directory, state, s.ops, execute=True)["event_count"] == 0
    )
    assert "upload" not in s.calls and "delete" not in s.calls
    assert (
        s.runner.run_batch(s.directory, state, s.ops, execute=True)["stage"]
        == "verified"
    )


def test_cli_advances_cursor_only_after_verified_batch(setup, monkeypatch):
    s = setup
    s.directory.chmod(0o700)
    s.runner.save(s.directory / "pending.json", s.state)
    monkeypatch.setattr(s.runner, "Operations", lambda args: s.ops)
    argv = [
        "backfill",
        "--directory",
        str(s.directory),
        "--before",
        s.ops.args.before,
        "--expected-gateway-revision",
        "a" * 40,
        "--gateway-url",
        "https://gateway.test",
        "--base-url",
        "https://history.test",
        "--actor-subject",
        "test:operator",
        "--batch-size",
        "2",
    ]
    for flag in ("ca-cert", "reader-cert", "reader-key", "writer-cert", "writer-key"):
        argv.extend(["--" + flag, "/unused/" + flag])
    monkeypatch.setattr(s.runner.sys, "argv", argv)
    assert s.runner.main() == 0
    assert not (s.directory / "cursor.json").exists()
    monkeypatch.setattr(s.runner.sys, "argv", argv + ["--execute"])
    assert s.runner.main() == 0
    assert (
        json.loads((s.directory / "cursor.json").read_text())
        == s.manifest["resume_after"]
    )
    assert not (s.directory / "pending.json").exists()
    assert s.batch.with_suffix(".completed.json").exists()


def test_health_failure_prevents_side_effects(setup, monkeypatch):
    s = setup
    monkeypatch.setattr(
        s.ops, "health", lambda: (_ for _ in ()).throw(ValueError("revision"))
    )
    with pytest.raises(ValueError, match="revision"):
        s.runner.run_batch(s.directory, s.state, s.ops, execute=True)
    assert not s.calls


def test_campaign_lock_is_exclusive_and_rejects_public_directory(setup, tmp_path):
    lock = setup.runner.campaign_lock
    path = tmp_path / "private-campaign"
    with lock(path), pytest.raises(BlockingIOError), lock(path):
        pass
    path.chmod(0o755)
    with pytest.raises(ValueError, match="private"), lock(path):
        pass


@pytest.mark.parametrize("drift", [None, "event", "attempt"])
def test_readback_compares_every_field(setup, drift):
    s = setup
    events = {}
    attempts = {}
    for values in s.snapshot.events:
        row = dict(zip(s.deleter.EVENT_COLUMNS, values, strict=True))
        row["payload"] = json.loads(row.pop("payload_json"))
        row["headers"] = json.loads(row.pop("headers_json"))
        events[row["id"]] = row
    for values in s.snapshot.attempts:
        row = dict(zip(s.deleter.ATTEMPT_COLUMNS, values, strict=True))
        attempts.setdefault(row["outbox_event_id"], []).append(row)
    if drift == "event":
        events[s.ids[-1]]["payload"] = {"changed": True}
    if drift == "attempt":
        attempts[s.ids[-1]][0]["error"] = "changed"

    def handler(request):
        parts = request.url.path.split("/")
        body = attempts[parts[-2]] if parts[-1] == "attempts" else events[parts[-1]]
        return httpx.Response(200, json=body)

    with httpx.Client(
        base_url="https://history.test", transport=httpx.MockTransport(handler)
    ) as client:
        if drift:
            with pytest.raises(ValueError, match="differs|differ"):
                s.runner.readback(client, s.snapshot)
        else:
            s.runner.readback(client, s.snapshot)
