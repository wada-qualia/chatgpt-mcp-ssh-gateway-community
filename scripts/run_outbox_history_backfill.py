"""Bounded, journaled operator backfill. Never run in the HTTP request path."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delete_outbox_history_batch as deletion
import export_outbox_history_batch as export
import upload_outbox_history_batch as upload

SCHEMA = "gateway.outbox.history.backfill.v1"
AMBIGUOUS = {"exporting", "uploading", "deleting"}


@contextmanager
def campaign_lock(directory: Path):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise ValueError("campaign directory must be private (0700) and not a symlink")
    with (directory / "lock").open("a") as handle:
        os.chmod(directory / "lock", 0o600)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def save(path: Path, value: dict[str, Any]) -> None:
    deletion.atomic_write_evidence(path, value)


def readback(client: httpx.Client, snapshot: deletion.BatchSnapshot) -> None:
    """Compare every archived field, not just an HTTP status or a sample."""
    attempts: dict[str, list[dict[str, Any]]] = {}
    for values in snapshot.attempts:
        row = dict(zip(deletion.ATTEMPT_COLUMNS, values, strict=True))
        attempts.setdefault(row["outbox_event_id"], []).append(row)
    for values in snapshot.events:
        expected = dict(zip(deletion.EVENT_COLUMNS, values, strict=True))
        expected["payload"] = json.loads(expected.pop("payload_json"))
        expected["headers"] = json.loads(expected.pop("headers_json"))
        event_id = expected["id"]
        event_path = quote(event_id, safe="")
        response = client.get(f"/v1/events/{event_path}")
        response.raise_for_status()
        if response.json() != expected:
            raise ValueError("cold event differs from immutable batch")
        response = client.get(f"/v1/events/{event_path}/attempts")
        response.raise_for_status()
        actual = response.json()
        expected_attempts = attempts.get(event_id, [])
        if not isinstance(actual, list) or sorted(
            actual, key=lambda r: r["id"]
        ) != sorted(expected_attempts, key=lambda r: r["id"]):
            raise ValueError("cold attempts differ from immutable batch")


class Operations:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.binding = {
            "base_url": args.base_url,
            "ca_cert_path": args.ca_cert,
            "client_cert_path": args.reader_cert,
            "client_key_path": args.reader_key,
            "timeout_seconds": args.timeout_seconds,
        }

    def health(self) -> None:
        deletion.validate_runtime_revision(
            execute=True,
            expected_gateway_revision=self.args.expected_gateway_revision,
        )
        with httpx.Client(
            timeout=self.args.timeout_seconds, follow_redirects=False
        ) as client:
            for route, revision_key, status in (
                ("health", "revision", "ok"),
                ("ready", "release_revision", "ready"),
            ):
                response = client.get(f"{self.args.gateway_url.rstrip('/')}/{route}")
                response.raise_for_status()
                body = response.json()
                if (
                    body.get("status") != status
                    or body.get(revision_key) != self.args.expected_gateway_revision
                ):
                    raise ValueError("public gateway health/revision fence failed")

    def capacity(self, directory: Path) -> None:
        if shutil.disk_usage(directory).free < self.args.min_free_bytes:
            raise ValueError("local staging filesystem is below its free-space floor")

    def export(self, directory: Path, batch_id: str, cursor: dict | None):
        return export.export_batch(
            output_dir=directory,
            batch_id=batch_id,
            before=export.parse_timestamp(self.args.before),
            limit=self.args.batch_size,
            gateway_revision=self.args.expected_gateway_revision,
            after_created_at=export.parse_timestamp(cursor["created_at"])
            if cursor
            else None,
            after_id=cursor["id"] if cursor else None,
        )

    def binding_for(self, manifest: dict) -> dict:
        return deletion.fetch_remote_binding(manifest=manifest, **self.binding)

    @contextmanager
    def reader(self):
        context = upload.build_ssl_context(
            ca_cert_path=self.args.ca_cert,
            client_cert_path=self.args.reader_cert,
            client_key_path=self.args.reader_key,
        )
        with httpx.Client(
            base_url=self.args.base_url,
            verify=context,
            timeout=self.args.timeout_seconds,
            follow_redirects=False,
        ) as client:
            yield client

    def absent(self, batch_id: str) -> None:
        with self.reader() as client:
            response = client.get(f"/v1/batches/{batch_id}/manifest")
            if response.status_code != 404:
                raise ValueError("new batch is not confirmed absent remotely")

    def upload(self, manifest_path: Path, batch_path: Path) -> dict:
        return upload.upload_batch(
            **{
                **self.binding,
                "client_cert_path": self.args.writer_cert,
                "client_key_path": self.args.writer_key,
            },
            manifest_path=manifest_path,
            batch_path=batch_path,
        )

    def readback(self, snapshot: deletion.BatchSnapshot) -> None:
        with self.reader() as client:
            readback(client, snapshot)

    def offload(
        self,
        manifest: dict,
        snapshot: deletion.BatchSnapshot,
        receipt: dict,
        evidence: Path,
        execute: bool,
    ) -> dict:
        return deletion.validate_and_offload(
            manifest=manifest,
            snapshot=snapshot,
            receipt=receipt,
            expected_gateway_revision=self.args.expected_gateway_revision,
            actor_subject=self.args.actor_subject,
            execute=execute,
            evidence_output=evidence if execute else None,
        )


def run_batch(directory: Path, state: dict, ops: Operations, *, execute: bool) -> dict:
    journal = directory / "pending.json"

    def stage(value: str) -> None:
        state["stage"] = value
        save(journal, state)
        print(json.dumps({"batch_id": state["batch_id"], "stage": value}), flush=True)

    if state["stage"] in AMBIGUOUS:
        raise ValueError("ambiguous prior operation: reconcile batch before resuming")
    batch_id = str(uuid.UUID(state["batch_id"]))
    batch_path = directory / f"{batch_id}.sqlite3"
    manifest_path = directory / f"{batch_id}.manifest.json"
    evidence = directory / f"{batch_id}.offload.json"
    ops.health()
    ops.capacity(directory)
    if state["stage"] == "new":
        stage("exporting")
        ops.export(directory, batch_id, state["after"])
        # The exporter commits SQLite; persist both outputs before journaling success.
        for path in (batch_path, manifest_path):
            with path.open("rb") as handle:
                os.fsync(handle.fileno())
        stage("exported")
    manifest = upload.load_manifest(manifest_path)
    if (
        manifest["batch_id"] != batch_id
        or manifest["selection"]["after"] != state["after"]
    ):
        raise ValueError("manifest does not match journal batch/cursor")
    if (
        manifest["selection"]["before"]
        != export.parse_timestamp(ops.args.before).isoformat()
    ):
        raise ValueError("manifest cutoff does not match campaign")
    state["resume_after"] = manifest["resume_after"]
    state["event_count"] = manifest["event_count"]
    state["attempt_count"] = manifest["attempt_count"]
    if state["stage"] == "verified":
        # Post-delete verification was fsynced before any plaintext cleanup.
        if manifest["event_count"]:
            ops.binding_for(manifest)
        batch_path.unlink(missing_ok=True)
        return state
    if manifest["event_count"] == 0:
        upload.verify_batch_file(manifest, batch_path)
        with sqlite3.connect(f"file:{batch_path}?mode=ro", uri=True) as connection:
            if (
                connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                or connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                or connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
            ):
                raise ValueError("empty batch integrity/count mismatch")
        stage("verified")
        batch_path.unlink()
        return state
    snapshot = deletion.load_batch_snapshot(
        batch_path=batch_path,
        manifest=manifest,
        max_events=ops.args.batch_size,
    )
    if not execute:
        return state
    if state["stage"] == "exported":
        ops.absent(batch_id)
        stage("uploading")
        writer_receipt = ops.upload(manifest_path, batch_path)
        reader_receipt = ops.binding_for(manifest)
        if reader_receipt != writer_receipt:
            raise ValueError("reader/writer receipts differ")
        save(directory / f"{batch_id}.receipt.json", reader_receipt)
        stage("uploaded")
    receipt = ops.binding_for(manifest)
    if state["stage"] == "uploaded":
        ops.readback(snapshot)
        result = ops.offload(manifest, snapshot, receipt, evidence, False)
        if result["status"] != "validated":
            raise ValueError("unexpected hot state before delete; reconcile required")
        ops.health()
        ops.capacity(directory)
        stage("deleting")
        ops.offload(manifest, snapshot, receipt, evidence, True)
        stage("deleted")
    if state["stage"] != "deleted":
        raise ValueError("invalid pending stage")
    result = ops.offload(manifest, snapshot, receipt, evidence, False)
    if result["status"] != "already_offloaded":
        raise ValueError("post-delete hot/audit verification failed")
    proof = json.loads(evidence.read_text())
    if (
        proof["audit_event_id"] != result["audit_event_id"]
        or proof["plaintext_sha256"] != manifest["plaintext"]["sha256"]
        or proof["ciphertext_sha256"] != receipt["ciphertext_sha256"]
    ):
        raise ValueError("persistent offload evidence does not match")
    ops.readback(snapshot)
    ops.health()
    stage("verified")
    batch_path.unlink()
    return state


def reconcile(directory: Path, ops: Operations) -> dict:
    """Explicit read-only remote/DB reconciliation; never retry a side effect."""
    journal = directory / "pending.json"
    state = json.loads(journal.read_text())
    if state["stage"] not in AMBIGUOUS:
        raise ValueError("no ambiguous operation to reconcile")
    batch_id = str(uuid.UUID(state["batch_id"]))
    manifest = upload.load_manifest(directory / f"{batch_id}.manifest.json")
    snapshot = deletion.load_batch_snapshot(
        batch_path=directory / f"{batch_id}.sqlite3",
        manifest=manifest,
        max_events=ops.args.batch_size,
    )
    if (
        manifest["batch_id"] != batch_id
        or manifest["selection"]["after"] != state["after"]
        or manifest["source"]["gateway_revision"] != ops.args.expected_gateway_revision
        or manifest["selection"]["before"]
        != export.parse_timestamp(ops.args.before).isoformat()
    ):
        raise ValueError("reconciliation manifest does not match campaign")
    ops.health()
    if state["stage"] == "exporting":
        # A complete SHA-bound export can be adopted; partial exports remain blocked.
        for suffix in ("sqlite3", "manifest.json"):
            with (directory / f"{batch_id}.{suffix}").open("rb") as handle:
                os.fsync(handle.fileno())
        state["stage"] = "exported"
    else:
        receipt = ops.binding_for(manifest)
        ops.readback(snapshot)
        save(directory / f"{batch_id}.receipt.json", receipt)
        evidence = directory / f"{batch_id}.offload.json"
        result = ops.offload(manifest, snapshot, receipt, evidence, False)
        if result["status"] == "validated":
            state["stage"] = "uploaded"
        elif result["status"] == "already_offloaded":
            proof = json.loads(evidence.read_text())
            if (
                proof["audit_event_id"] != result["audit_event_id"]
                or proof["plaintext_sha256"] != manifest["plaintext"]["sha256"]
                or proof["ciphertext_sha256"] != receipt["ciphertext_sha256"]
            ):
                raise ValueError("reconciliation evidence mismatch")
            proof["status"] = "reconciled"
            save(evidence, proof)
            state["stage"] = "deleted"
        else:
            raise ValueError("reconciliation hot state is unknown")
    save(journal, state)
    return state


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--before", required=True)
    parser.add_argument("--after-created-at")
    parser.add_argument("--after-id")
    parser.add_argument("--expected-gateway-revision", required=True)
    parser.add_argument("--gateway-url", required=True)
    parser.add_argument("--base-url", required=True)
    for name in ("ca-cert", "reader-cert", "reader-key", "writer-cert", "writer-key"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--actor-subject", required=True)
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--max-batches", type=int, default=1)
    parser.add_argument("--min-free-bytes", type=int, default=4 * 1024**3)
    parser.add_argument("--timeout-seconds", type=float, default=30)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--reconcile", action="store_true")
    args = parser.parse_args()
    if args.execute and args.reconcile:
        parser.error("reconciliation cannot execute new uploads/deletes")
    if not 1 <= args.batch_size <= 10_000 or not 1 <= args.max_batches <= 10:
        parser.error("batch-size must be 1..10000; max-batches must be 1..10")
    if args.min_free_bytes < 1024**3 or not 1 <= args.timeout_seconds <= 120:
        parser.error(
            "free-space floor must be >= 1 GiB; timeout must be 1..120 seconds"
        )
    for endpoint in (args.base_url, args.gateway_url):
        url = urlsplit(endpoint)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.path not in ("", "/")
        ):
            parser.error(
                "endpoints must be HTTPS origins without credentials/query/path"
            )
    if bool(args.after_created_at) != bool(args.after_id):
        parser.error("both initial cursor fields are required together")
    initial = (
        {
            "created_at": export.parse_timestamp(args.after_created_at).isoformat(),
            "id": args.after_id,
        }
        if args.after_id
        else None
    )
    binding = {
        "schema": SCHEMA,
        "before": export.parse_timestamp(args.before).isoformat(),
        "revision": args.expected_gateway_revision,
        "base_url": args.base_url,
        "gateway_url": args.gateway_url,
        "batch_size": args.batch_size,
        "actor_subject": args.actor_subject,
        "initial_cursor": initial,
    }
    os.umask(0o077)
    with campaign_lock(args.directory):
        config_path = args.directory / "campaign.json"
        if config_path.exists():
            if json.loads(config_path.read_text()) != binding:
                raise ValueError(
                    "campaign parameters changed; use a new reviewed campaign"
                )
        else:
            save(config_path, binding)
        cursor_path = args.directory / "cursor.json"
        pending = args.directory / "pending.json"
        ops = Operations(args)
        if args.reconcile:
            print(json.dumps(reconcile(args.directory, ops), sort_keys=True))
            return 0
        for _ in range(args.max_batches):
            cursor = (
                json.loads(cursor_path.read_text()) if cursor_path.exists() else initial
            )
            state = (
                json.loads(pending.read_text())
                if pending.exists()
                else {"batch_id": str(uuid.uuid4()), "stage": "new", "after": cursor}
            )
            state = run_batch(args.directory, state, ops, execute=args.execute)
            print(json.dumps(state, sort_keys=True), flush=True)
            if state["stage"] != "verified":
                break
            save(args.directory / f"{state['batch_id']}.completed.json", state)
            save(cursor_path, state["resume_after"] or state["after"])
            pending.unlink()
            if not state["event_count"] or not args.execute:
                break
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001 - redact SQL/HTTP error payloads at the CLI boundary
        # SQL/HTTP exception strings may include payloads, connection details or tokens.
        print(
            f"backfill stopped ({type(exc).__name__}); retain journal and reconcile",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
