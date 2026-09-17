from __future__ import annotations

import argparse
import asyncio
import os
import sys
import threading
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

import yaml
from dotenv import load_dotenv
from temporalio.client import Client
from temporalio.worker import Worker

from contracts.stages.g80_approval import ApprovalDecision, HumanApprovalV1
from contracts.stages.idea_request import IdeaRequestV1, Modality
from orchestrator.activities import (
    fetch_identity_reference,
    record_g80_approval,
    run_intake_stage,
    run_stage,
)
from orchestrator.consent_gate import validate_run
from orchestrator.manifest_store import get_connection, load_manifest
from orchestrator.media_prerequisites import require_media_tools
from orchestrator.pipeline import TASK_QUEUE, AvatarPipeline
from orchestrator.registry import register_from_run_config

load_dotenv()

DEFAULT_TEMPORAL_HOST = os.getenv("TEMPORAL_HOST", "127.0.0.1:7233")
PRE_APPROVAL_STAGES = {"S00", "S10", "S20", "S30", "S40", "S50", "S60", "S70"}
EXPECTED_STAGE_IDS = PRE_APPROVAL_STAGES | {"G80", "G90", "S100"}


def _run_worker(
    providers: dict[str, str] | None,
    temporal_host: str,
    ready: threading.Event,
    errors: list[BaseException],
) -> None:
    """Run the local worker and report startup/runtime failures to the CLI."""

    async def _worker_main() -> None:
        resolved = register_from_run_config(providers)
        print(f"[worker] provider resolution: {resolved}")
        client = await Client.connect(temporal_host)
        worker = Worker(
            client,
            task_queue=TASK_QUEUE,
            workflows=[AvatarPipeline],
            activities=[
                run_stage,
                record_g80_approval,
                run_intake_stage,
                fetch_identity_reference,
            ],
        )
        print(f"[worker] Started on task queue: {TASK_QUEUE}")
        ready.set()
        await worker.run()

    try:
        asyncio.run(_worker_main())
    except BaseException as exc:
        errors.append(exc)
        ready.set()
        print(f"[worker] ERROR: {exc}", file=sys.stderr)


async def _start_pipeline(
    idea: IdeaRequestV1, temporal_host: str
) -> tuple[Client, str]:
    client = await Client.connect(temporal_host)
    handle = await client.start_workflow(
        AvatarPipeline.run,
        idea.model_dump_json(),
        id=f"pipeline-{idea.idea_request_id}",
        task_queue=TASK_QUEUE,
    )
    return client, handle.id


async def _wait_for_g80(
    client: Client,
    workflow_id: str,
    run_id: str,
    timeout: float,
    worker_errors: list[BaseException] | None = None,
) -> str:
    """Wait for S00-S70 while also watching the workflow for terminal failure."""
    print("[pipeline] Waiting for stages S00-S70 to complete...")
    handle = client.get_workflow_handle(workflow_id)
    result_task = asyncio.create_task(handle.result())
    deadline = asyncio.get_running_loop().time() + timeout

    try:
        while asyncio.get_running_loop().time() < deadline:
            if worker_errors:
                raise RuntimeError(f"Local worker stopped: {worker_errors[0]}")

            if result_task.done():
                try:
                    await result_task
                except Exception as exc:
                    raise RuntimeError(
                        f"Workflow '{workflow_id}' failed before G80: {exc}"
                    ) from exc
                raise RuntimeError(
                    f"Workflow '{workflow_id}' completed before reaching the G80 gate"
                )

            try:
                with get_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT stage_id FROM manifest_stage_records "
                            "WHERE run_id = %s AND status = 'passed'",
                            (run_id,),
                        )
                        passed_stage_ids = {row[0] for row in cur.fetchall()}
            except Exception as exc:
                raise RuntimeError(
                    f"Could not read workflow progress from PostgreSQL: {exc}"
                ) from exc

            if PRE_APPROVAL_STAGES.issubset(passed_stage_ids):
                print("[pipeline] S00-S70 passed - pipeline paused at G80")
                return run_id
            await asyncio.sleep(0.5)
    finally:
        if not result_task.done():
            result_task.cancel()
            with suppress(asyncio.CancelledError):
                await result_task

    raise TimeoutError(
        f"Timed out after {timeout:g}s waiting for workflow '{workflow_id}' to reach G80"
    )


def _get_master_hash(run_id: str) -> str:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT output_hash FROM stage_run_records "
                "WHERE run_id = %s AND stage_id = 'S60' AND output_hash IS NOT NULL "
                "ORDER BY attempt DESC LIMIT 1",
                (run_id,),
            )
            row = cur.fetchone()
    if not row or not row[0]:
        raise RuntimeError(
            f"No S60 output hash exists for run '{run_id}'; refusing test approval"
        )
    return row[0]


async def _send_explicit_test_approval(
    client: Client, workflow_id: str, run_id: str
) -> None:
    master_hash = _get_master_hash(run_id)
    approval = HumanApprovalV1(
        reviewer_id="explicit_test_reviewer",
        decision=ApprovalDecision.APPROVED,
        master_video_hash=master_hash,
        timestamp=datetime.now(timezone.utc),
        comments="Explicitly requested by --test-approve for an offline dry run",
    )
    handle = client.get_workflow_handle(workflow_id)
    await handle.signal("approve", approval.model_dump(mode="json"))
    print(f"[approve] Explicit test approval sent for S60 hash {master_hash[:16]}...")


async def _wait_for_completion(
    client: Client, workflow_id: str, timeout: float
) -> dict:
    handle = client.get_workflow_handle(workflow_id)
    print("[pipeline] Waiting for G90 + S100 to complete...")
    try:
        result = await asyncio.wait_for(handle.result(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise TimeoutError(
            f"Timed out after {timeout:g}s waiting for workflow '{workflow_id}' to finish"
        ) from exc
    print("[pipeline] Workflow completed")
    return result


def _verify(run_id: str, privacy: str, workflow_result: dict) -> None:
    print("\n" + "=" * 60)
    print("M1 VERIFICATION")
    print("=" * 60)

    manifest = load_manifest(run_id)
    passed_stage_ids = {
        stage.stage_id for stage in manifest.stages if stage.status.value == "passed"
    }

    for stage in manifest.stages:
        status = stage.status.value
        mark = "PASS" if status == "passed" else "FAIL"
        print(
            f"  {mark:4} {stage.stage_id:6} | {status:8} | "
            f"{len(stage.output_artifact_ids)} artifact(s)"
        )

    g90_payload = (workflow_result.get("G90") or {}).get("payload") or {}
    s100_payload = (workflow_result.get("S100") or {}).get("payload") or {}
    synthetic_flag = g90_payload.get("contains_synthetic_media") is True
    receipt_found = bool(s100_payload)
    receipt_privacy = s100_payload.get("privacy")
    receipt_dry_run = s100_payload.get("dry_run")
    effective_privacy = receipt_privacy or privacy

    print()
    expected_passed = EXPECTED_STAGE_IDS.issubset(passed_stage_ids)
    print(f"  Stages passed:      {len(EXPECTED_STAGE_IDS & passed_stage_ids)}/{len(EXPECTED_STAGE_IDS)}")
    print(f"  SHA checks:         {'passed' if expected_passed else 'failed'}")
    print(f"  synthetic media:    {synthetic_flag}")
    print(f"  privacy=unlisted:   {effective_privacy == 'unlisted'}")
    print(f"  publish receipt:    {receipt_found}")
    print(f"  dry_run:            {receipt_dry_run}")

    all_pass = (
        expected_passed
        and synthetic_flag
        and receipt_found
        and effective_privacy == "unlisted"
        and receipt_dry_run is True
    )
    if not all_pass:
        raise RuntimeError("Offline workflow verification failed; see checks above")
    print("M1 RESULT: PASS")


async def _run_command(args: argparse.Namespace, config: dict) -> None:
    media_tools = require_media_tools()
    for name in ("ffmpeg", "ffprobe"):
        print(f"[prerequisite] {name}: {media_tools[name]['path']}")
        print(f"[prerequisite] {media_tools[name]['version']}")

    topic = args.idea or config.get("topic", "M1 walking skeleton")
    run_id = args.run_id or config.get("run_id") or f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    modality = Modality(config.get("modality", "avatar"))
    identity_id = config.get("identity_id") if modality == Modality.AVATAR else None
    temporal_host = config.get("temporal_host") or DEFAULT_TEMPORAL_HOST

    idea = IdeaRequestV1(
        idea_request_id=run_id,
        modality=modality,
        topic=topic,
        identity_id=identity_id,
        voice_id=config.get("voice_id", "voice_001"),
        style_id=config.get("style_id"),
    )
    validate_run(idea)

    print(f"\n{'=' * 60}")
    print("AVATAR HARNESS - run")
    print(f"  run_id:          {run_id}")
    print(f"  topic:           {topic}")
    print(f"  modality:        {modality.value}")
    print(f"  privacy:         {args.privacy}")
    print(f"  temporal_host:   {temporal_host}")
    print(f"  explicit approve:{args.test_approve}")
    print(f"{'=' * 60}\n")

    provider_overrides = config.get("providers") or {}
    if not isinstance(provider_overrides, dict):
        raise ValueError("Run config 'providers' must be a YAML mapping")
    if provider_overrides:
        print(f"  providers: {provider_overrides}")

    worker_ready = threading.Event()
    worker_errors: list[BaseException] = []
    worker_thread = threading.Thread(
        target=_run_worker,
        args=(provider_overrides, temporal_host, worker_ready, worker_errors),
        daemon=True,
    )
    worker_thread.start()
    if not worker_ready.wait(timeout=min(args.timeout_seconds, 15.0)):
        raise TimeoutError("Timed out waiting for the local Temporal worker to start")
    if worker_errors:
        raise RuntimeError(f"Local worker failed to start: {worker_errors[0]}")

    client, workflow_id = await asyncio.wait_for(
        _start_pipeline(idea, temporal_host), timeout=args.timeout_seconds
    )
    print(f"[pipeline] Started workflow: {workflow_id}")

    await _wait_for_g80(
        client,
        workflow_id,
        run_id,
        timeout=args.timeout_seconds,
        worker_errors=worker_errors,
    )

    if not args.test_approve:
        print("[pipeline] G80 reached. No approval was sent.")
        print(
            "[pipeline] Continue only with an explicit action: "
            f"python -m scripts.approve {workflow_id} {run_id} approved"
        )
        return

    await _send_explicit_test_approval(client, workflow_id, run_id)
    workflow_result = await _wait_for_completion(
        client, workflow_id, timeout=args.timeout_seconds
    )
    _verify(run_id, args.privacy, workflow_result)


def main() -> int:
    parser = argparse.ArgumentParser(prog="avatar-harness")
    sub = parser.add_subparsers(dest="command")
    run_parser = sub.add_parser("run", help="Run the offline-capable pipeline")
    run_parser.add_argument("--run-id", default=None, help="Override the run ID")
    run_parser.add_argument("--config", required=True, help="Path to run config YAML")
    run_parser.add_argument("--idea", help="Override topic from config")
    run_parser.add_argument("--privacy", default="unlisted", choices=["unlisted", "private"])
    run_parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=180.0,
        help="Bound for worker startup, G80, and completion waits",
    )
    run_parser.add_argument(
        "--test-approve",
        action="store_true",
        help="Explicitly approve the real S60 hash at G80 for this dry-run test",
    )

    args = parser.parse_args()
    if args.command != "run":
        parser.print_help()
        return 1
    if args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive")

    config_path = Path(args.config)
    if not config_path.exists():
        print(f"ERROR: Config not found: {config_path}", file=sys.stderr)
        return 1
    try:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if not isinstance(config, dict):
            raise ValueError("run config must contain a YAML mapping")
        asyncio.run(_run_command(args, config))
    except KeyboardInterrupt:
        print("ERROR: Interrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
