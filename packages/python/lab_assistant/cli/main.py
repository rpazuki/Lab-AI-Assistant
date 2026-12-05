"""The ``lab`` command line.

Operational surface for the things an operator or steward does outside the web
application: inspect configuration, create a scratch schema, run a worker, publish
or roll back a release, validate an export package, and drive the legacy importers.

Every command goes through the same application services the API uses, so a CLI
action and a UI action are the same action.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from lab_assistant import __version__
from lab_assistant.application.pagination import every_release
from lab_assistant.config import ConfigProvenance, Settings, load_settings
from lab_assistant.contracts.errors import (
    ErrorClass,
    InstallationDenied,
    LabAssistantError,
)

__all__ = ["main"]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lab",
        description="Lab AI Assistant operations.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    config = subparsers.add_parser("config", help="inspect effective configuration")
    config_sub = config.add_subparsers(dest="config_command", required=True)
    print_config = config_sub.add_parser(
        "print", help="print effective configuration with per-key source"
    )
    print_config.add_argument("--json", action="store_true", help="emit JSON rather than a table")
    config_sub.add_parser(
        "connectors", help="which connectors this deployment has, and their limits"
    )

    database = subparsers.add_parser("db", help="database operations")
    database_sub = database.add_subparsers(dest="db_command", required=True)
    database_sub.add_parser("create", help="create the schema in a scratch database")
    database_sub.add_parser("check", help="verify the schema matches the application")
    create_admin = database_sub.add_parser(
        "create-admin", help="create the first admin and their workspace"
    )
    create_admin.add_argument("--email", required=True)
    create_admin.add_argument("--workspace", required=True, help="workspace slug")
    create_admin.add_argument("--display-name", default=None)
    verify_audit = database_sub.add_parser(
        "verify-audit", help="verify the audit hash chain for a workspace"
    )
    verify_audit.add_argument("--workspace", required=True, help="workspace slug")
    verify_restore = database_sub.add_parser(
        "verify-restore", help="post-restore integrity check for a workspace"
    )
    verify_restore.add_argument("--workspace", required=True, help="workspace slug")
    revoke_sessions = database_sub.add_parser(
        "revoke-sessions", help="invalidate every issued session for a user"
    )
    revoke_sessions.add_argument("--user", required=True, help="user id")
    set_password = database_sub.add_parser(
        "set-password",
        help="set someone's password and sign them out everywhere",
    )
    set_password.add_argument("--email", required=True)
    backfill_review = database_sub.add_parser(
        "backfill-review",
        help="build the candidate filter index and the duplicate-review queue (idempotent)",
    )
    backfill_review.add_argument(
        "--workspace", default=None, help="workspace slug (default: every workspace)"
    )

    storage = subparsers.add_parser("storage", help="object store and registry operations")
    storage_sub = storage.add_subparsers(dest="storage_command", required=True)
    scan = storage_sub.add_parser(
        "scan", help="walk every object reference and every registered object"
    )
    scan.add_argument("--workspace", required=True, help="workspace slug")
    scan.add_argument(
        "--verify",
        choices=["none", "exists", "digest"],
        default="exists",
        help="how hard to look at the bytes; 'digest' reads every object",
    )
    scan.add_argument(
        "--skip-orphans",
        action="store_true",
        help="do not hold referenced ids in memory to find unreferenced objects",
    )
    backfill = storage_sub.add_parser(
        "backfill", help="register objects the store knows and the database does not"
    )
    backfill.add_argument("--workspace", required=True, help="workspace slug")
    backfill.add_argument(
        "--apply",
        action="store_true",
        help="write the rows; without it this reports what it would do",
    )
    migrate = storage_sub.add_parser(
        "migrate", help="copy every object to another store, verifiably and resumably"
    )
    migrate.add_argument(
        "--apply",
        action="store_true",
        help="copy; without it this inventories both sides and reports the plan",
    )
    migrate.add_argument(
        "--verify",
        choices=["none", "metadata", "digest"],
        default="digest",
        help="how each copy is confirmed; 'digest' reads the destination back",
    )
    migrate.add_argument(
        "--journal",
        type=Path,
        default=None,
        help="progress file; an interrupted run resumes from it (default: var/migrations)",
    )
    migrate.add_argument(
        "--run-id", default=None, help="resume a named run rather than starting a new one"
    )
    migrate.add_argument(
        "--skip-source-only",
        action="store_true",
        help="do not carry payloads the database does not describe",
    )

    backup = subparsers.add_parser("backup", help="private portable backup of this installation")
    backup_sub = backup.add_subparsers(dest="backup_command", required=True)
    create_backup = backup_sub.add_parser(
        "create", help="dump the control plane and copy every object, with a manifest"
    )
    create_backup.add_argument(
        "directory", type=Path, help="a new directory; each backup is its own run"
    )
    create_backup.add_argument(
        "--dry-run",
        action="store_true",
        help="fingerprint and inventory without writing anything",
    )
    create_backup.add_argument(
        "--skip-objects",
        action="store_true",
        help="control plane only; the database alone does not hold the bytes",
    )
    create_backup.add_argument(
        "--verify",
        choices=["none", "metadata", "digest"],
        default="digest",
        help="how each copied object is confirmed; 'digest' reads the backup back",
    )
    verify_backup = backup_sub.add_parser(
        "verify", help="re-digest a backup; touches the installation not at all"
    )
    verify_backup.add_argument("directory", type=Path)
    verify_backup.add_argument(
        "--skip-objects",
        action="store_true",
        help="manifest and dump only; the object sweep reads every payload",
    )
    restore_backup = backup_sub.add_parser(
        "restore", help="preflight a restore, and with --apply carry it out"
    )
    restore_backup.add_argument("directory", type=Path)
    restore_backup.add_argument(
        "--apply",
        action="store_true",
        help="carry it out; without it this writes nothing and reports the verdict",
    )
    restore_backup.add_argument(
        "--intent",
        choices=["clone", "replace"],
        default="clone",
        help=(
            "'clone' is a second installation that may not publish; 'replace' takes over "
            "the original's identity and needs --origin-is-fenced"
        ),
    )
    restore_backup.add_argument(
        "--origin-is-fenced",
        action="store_true",
        help=(
            "assert the original installation is stopped or demoted; required by "
            "--intent replace, because two publishers on one library diverge silently"
        ),
    )
    restore_backup.add_argument(
        "--clean",
        action="store_true",
        help="drop existing objects before replaying the dump",
    )
    restore_backup.add_argument(
        "--verify",
        choices=["none", "metadata", "digest"],
        default="digest",
        help="how each restored object is confirmed",
    )

    archive = subparsers.add_parser(
        "archive", help="portable library snapshots (phase 2, in progress)"
    )
    archive_sub = archive.add_subparsers(dest="archive_command", required=True)
    package = archive_sub.add_parser(
        "package", help="write a published release's closure as a portable snapshot"
    )
    package.add_argument("--workspace", required=True, help="workspace slug")
    package.add_argument("directory", type=Path, help="a new directory for the snapshot")
    package.add_argument(
        "--release-id",
        action="append",
        default=None,
        help="package these releases; repeatable. Default: every servable release",
    )
    package.add_argument(
        "--library-id",
        default=None,
        help="the library this snapshot belongs to (default: the workspace id)",
    )
    inspect_archive = archive_sub.add_parser(
        "inspect", help="what a snapshot contains, without a database"
    )
    inspect_archive.add_argument("directory", type=Path)
    verify_archive = archive_sub.add_parser(
        "verify", help="validate a snapshot: digests, rows and every reference"
    )
    verify_archive.add_argument("directory", type=Path)
    for sub in (inspect_archive, verify_archive):
        sub.add_argument(
            "--policy",
            type=Path,
            default=None,
            help="a policy checkpoint file to apply: reports what current policy withholds",
        )
    verify_archive.add_argument(
        "--payloads",
        action="store_true",
        help="re-digest every payload, and check none that was withheld is present",
    )
    fetch_archive = archive_sub.add_parser(
        "fetch",
        help="copy the snapshot a library's head names, GET only, and validate it",
    )
    fetch_archive.add_argument("directory", type=Path, help="a new or resumable directory")
    fetch_archive.add_argument(
        "--library-id", required=True, help="the library to fetch; no database is needed"
    )
    import_archive = archive_sub.add_parser(
        "import", help="import a fetched snapshot into this installation's database"
    )
    import_archive.add_argument("directory", type=Path, help="what `lab archive fetch` wrote")
    import_archive.add_argument("--workspace", required=True, help="the local workspace slug")
    import_archive.add_argument("--library-id", required=True)
    import_archive.add_argument(
        "--group-map",
        action="append",
        default=[],
        help="source-group-uuid=local-group-uuid; an unmapped group admits nobody",
    )
    publish_archive = archive_sub.add_parser(
        "publish", help="upload a snapshot and move the library head to it"
    )
    publish_archive.add_argument("--workspace", required=True, help="workspace slug")
    publish_archive.add_argument("directory", type=Path)
    publish_archive.add_argument(
        "--apply",
        action="store_true",
        help="move the head; without it this checks and reports what it would do",
    )
    publish_archive.add_argument("--library-id", default=None)
    reconcile_archive = archive_sub.add_parser(
        "reconcile", help="judge interrupted publications against the head"
    )
    reconcile_archive.add_argument("--workspace", required=True, help="workspace slug")
    reconcile_archive.add_argument("--library-id", default=None)
    reconcile_archive.add_argument(
        "--apply", action="store_true", help="record the outcome of each judgement"
    )
    retention_archive = archive_sub.add_parser(
        "retention", help="what the archive may delete, why the rest stays, and deleting it"
    )
    retention_sub = retention_archive.add_subparsers(dest="retention_command", required=True)
    plan_retention = retention_sub.add_parser(
        "plan", help="compute a deletion plan; deletes nothing"
    )
    apply_retention = retention_sub.add_parser(
        "apply", help="delete what a reviewed plan says, if the archive has not changed"
    )
    for sub in (plan_retention, apply_retention):
        sub.add_argument("--workspace", required=True, help="workspace slug")
        sub.add_argument("--library-id", default=None)
    plan_retention.add_argument("--keep-last", type=int, default=3)
    plan_retention.add_argument("--hold-snapshot", action="append", default=[])
    plan_retention.add_argument("--hold-digest", action="append", default=[])
    plan_retention.add_argument("--out", type=Path, default=None, help="write the plan here")
    apply_retention.add_argument("plan", type=Path, help="the reviewed plan file")
    policy_archive = archive_sub.add_parser(
        "policy", help="signed policy checkpoints: revocations, withdrawals, freshness"
    )
    policy_sub = policy_archive.add_subparsers(dest="policy_command", required=True)
    publish_policy = policy_sub.add_parser(
        "publish", help="issue the next checkpoint and move the policy head to it"
    )
    publish_policy.add_argument("--workspace", required=True, help="workspace slug")
    publish_policy.add_argument("--library-id", default=None)
    publish_policy.add_argument(
        "--apply",
        action="store_true",
        help="issue it; without this, build and report what would be issued",
    )
    status_policy = policy_sub.add_parser(
        "status", help="the current checkpoint as a reader would fetch it, and how fresh it is"
    )
    status_policy.add_argument("--workspace", required=True, help="workspace slug")
    status_policy.add_argument("--library-id", default=None)
    for name, help_text in (
        ("inspect", "what a checkpoint file says, without a database"),
        ("verify", "validate a checkpoint file: digest, signature, sequence, freshness"),
    ):
        sub = policy_sub.add_parser(name, help=help_text)
        sub.add_argument("file", type=Path)

    installation = subparsers.add_parser(
        "installation", help="who publishes a library, and handing that over (phase 4)"
    )
    installation_sub = installation.add_subparsers(dest="installation_command", required=True)
    for name, help_text in (
        ("status", "which installation and epoch the library's heads name"),
        ("drain", "sign off as publisher: refuse while work is in flight, write a statement"),
        ("promote", "take the library over at the next epoch, from a drain statement"),
    ):
        sub = installation_sub.add_parser(name, help=help_text)
        sub.add_argument("--workspace", required=True, help="workspace slug")
        sub.add_argument("--library-id", default=None)
        if name == "drain":
            sub.add_argument("--statement", type=Path, required=True, help="where to write it")
        if name == "promote":
            sub.add_argument("--statement", type=Path, default=None)
            sub.add_argument(
                "--origin-fenced",
                action="store_true",
                help="the old publisher is unreachable, and you have stopped it and revoked "
                "its archive credentials",
            )
            sub.add_argument(
                "--accept-loss",
                action="store_true",
                help="promote without the published state in this database",
            )
            sub.add_argument("--apply", action="store_true", help="rewrite both heads")

    task = subparsers.add_parser("task", help="inspect and steer queued work")
    task_sub = task.add_subparsers(dest="task_command", required=True)
    for name, help_text in (
        ("inspect", "print one task's state, lease, and error"),
        ("cancel", "cancel one task"),
        ("retry", "re-queue a dead-lettered task"),
        ("queue", "queue depth and oldest ready task per stage"),
    ):
        sub = task_sub.add_parser(name, help=help_text)
        sub.add_argument("--workspace", required=True, help="workspace slug")
        if name != "queue":
            sub.add_argument("--task", required=True, help="task id")
        if name in ("cancel", "retry"):
            sub.add_argument("--reason", default="operator_action")

    worker = subparsers.add_parser("worker", help="run a worker loop")
    worker.add_argument(
        "worker_class",
        choices=["network", "compute"],
        help="which pool to run: network-bound or compute-bound stages",
    )
    worker.add_argument("--once", action="store_true", help="claim at most one task, then exit")
    worker.add_argument("--owner", default=None, help="lease owner name (defaults to hostname)")

    release = subparsers.add_parser("release", help="corpus release operations")
    release_sub = release.add_subparsers(dest="release_command", required=True)
    for name, help_text in (
        ("list", "list releases and aliases"),
        ("validate", "run release gates"),
        ("publish", "switch the alias to a release"),
        ("rollback", "switch the alias back"),
        ("withdraw", "take a release permanently out of service"),
        ("retract-work", "record a retraction and plan the successor release"),
        ("references", "which releases reference an object digest"),
    ):
        sub = release_sub.add_parser(name, help=help_text)
        sub.add_argument("--workspace", required=True, help="workspace slug")
        if name in ("validate", "publish", "withdraw"):
            sub.add_argument("--release-id", required=True)
        if name in ("publish", "rollback"):
            sub.add_argument("--alias", default="current")
        if name == "retract-work":
            sub.add_argument("--work-id", required=True)
            sub.add_argument("--reason", default="publisher_retraction_notice")
        if name == "references":
            sub.add_argument("--digest", required=True, help="sha256 hex digest")
        sub.add_argument(
            "--actor",
            required=name in ("validate", "publish", "rollback", "withdraw", "retract-work"),
        )

    rights = subparsers.add_parser("rights", help="rights decisions")
    rights_sub = rights.add_subparsers(dest="rights_command", required=True)
    reapply = rights_sub.add_parser(
        "reapply",
        help=(
            "let existing decisions copy content to mirrors where the current policy "
            "grants replicate_content; a dry run unless --apply"
        ),
    )
    reapply.add_argument("--workspace", required=True, help="workspace slug")
    reapply.add_argument(
        "--actor", required=True, help="who decides: their email address or user id"
    )
    reapply.add_argument("--apply", action="store_true", help="write; without it, only report")

    template = subparsers.add_parser("template", help="extraction templates")
    template_sub = template.add_subparsers(dest="template_command", required=True)
    register_template = template_sub.add_parser(
        "register", help="register an extraction template version from a YAML or JSON file"
    )
    register_template.add_argument("file", help="template file (YAML or JSON)")
    register_template.add_argument("--workspace", required=True, help="workspace slug")
    register_template.add_argument("--actor", required=True, help="user id registering it")
    register_template.add_argument(
        "--approve", action="store_true", help="also make it the template extraction uses"
    )
    list_templates = template_sub.add_parser("list", help="list extraction templates")
    list_templates.add_argument("--workspace", required=True, help="workspace slug")
    list_templates.add_argument("--actor", required=True, help="user id listing them")

    acquisition = subparsers.add_parser("acquisition", help="acquisition operations")
    acquisition_sub = acquisition.add_subparsers(dest="acquisition_command", required=True)
    import_folder = acquisition_sub.add_parser(
        "import-folder",
        help="match every PDF in a folder to a waiting acquisition and import the clear matches",
    )
    import_folder.add_argument("folder", help="directory of PDFs (not searched recursively)")
    import_folder.add_argument("--workspace", required=True, help="workspace slug")
    import_folder.add_argument("--actor", required=True, help="user id the imports are made as")
    import_folder.add_argument("--access-basis", default="institutional_subscription_copy")
    import_folder.add_argument(
        "--attestation", default="", help="how these copies were obtained; required to import"
    )
    import_folder.add_argument(
        "--dry-run", action="store_true", help="report matches without importing anything"
    )
    import_ledger = acquisition_sub.add_parser(
        "import-ledger",
        help="import the open-access files a pacq ledger holds into the acquisitions waiting "
        "for them, matched by the DOI each was fetched for",
    )
    import_ledger.add_argument(
        "ledger", help="pacq's ledger, <pacq>/state/ledger.sqlite (opened read-only)"
    )
    import_ledger.add_argument(
        "--pacq-root",
        default=None,
        help="folder the ledger's file paths start from (default: the ledger folder's parent)",
    )
    import_ledger.add_argument("--workspace", required=True, help="workspace slug")
    import_ledger.add_argument("--actor", required=True, help="user id the imports are made as")
    import_ledger.add_argument("--access-basis", default="open_access_copy")
    import_ledger.add_argument(
        "--attestation", default="", help="how these copies were obtained; required to import"
    )
    import_ledger.add_argument(
        "--dry-run", action="store_true", help="report matches without importing anything"
    )

    package = subparsers.add_parser("package", help="export package operations")
    package_sub = package.add_subparsers(dest="package_command", required=True)
    validate_package = package_sub.add_parser("validate", help="validate a package directory")
    validate_package.add_argument("path", type=Path)

    legacy = subparsers.add_parser("legacy", help="legacy migration importers")
    legacy_sub = legacy.add_subparsers(dest="legacy_command", required=True)
    classify = legacy_sub.add_parser("classify", help="classify a legacy asset inventory A-E")
    classify.add_argument("inventory", type=Path, help="JSONL inventory of legacy artefacts")
    reacquire = legacy_sub.add_parser(
        "re-acquisition-list", help="what must be fetched again, and at what cost"
    )
    reacquire.add_argument("inventory", type=Path)

    demo = subparsers.add_parser("demo", help="run the deterministic in-process stack end to end")
    demo.add_argument("--question", default="What lipid yield was reported?")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    settings, provenance = load_settings()
    try:
        return _dispatch(args, settings, provenance)
    except InstallationDenied as denied:
        # Expected and actionable: this host is not the one that does this. A
        # traceback would read as a crash and send somebody looking for a bug
        # in code that is working exactly as configured.
        print(f"refused: {denied.detail}", file=sys.stderr)
        print(
            f"this installation is configured as "
            f"{denied.context.get('installation_role')}; the capability belongs to "
            "the publisher, and no grant or promotion changes that.",
            file=sys.stderr,
        )
        return 3


def _dispatch(args: argparse.Namespace, settings: Settings, provenance: ConfigProvenance) -> int:
    match args.command:
        case "config":
            if args.config_command == "connectors":
                return _config_connectors(settings)
            return _config_print(settings, provenance, as_json=args.json)
        case "db":
            return asyncio.run(_db(args, settings))
        case "storage":
            return asyncio.run(_storage(args, settings))
        case "backup":
            return asyncio.run(_backup(args, settings))
        case "archive":
            return asyncio.run(_archive(args, settings))
        case "installation":
            return asyncio.run(_installation(args, settings))
        case "task":
            return asyncio.run(_task(args, settings))
        case "worker":
            return asyncio.run(_worker(args, settings))
        case "acquisition":
            return asyncio.run(_acquisition(args, settings))
        case "template":
            return asyncio.run(_template(args, settings))
        case "release":
            return asyncio.run(_release(args, settings))
        case "rights":
            return asyncio.run(_rights(args, settings))
        case "package":
            return _package_validate(args.path)
        case "legacy":
            return asyncio.run(_legacy(args, settings))
        case "demo":
            return asyncio.run(_demo(args))
    return 2  # pragma: no cover - argparse rejects anything else


def _config_print(settings: Settings, provenance: ConfigProvenance, *, as_json: bool) -> int:
    """Print effective configuration, redacted, with the source of each key."""
    from lab_assistant.domain.installation import InstanceCapabilities

    redacted = settings.redacted()
    sources = provenance.as_dict()
    blockers = settings.production_blockers()
    # "Why can this host not publish?" is the first question the installation
    # role produces, and the answer should not require reading the source.
    role = InstanceCapabilities(role=settings.installation_role).as_dict()
    if as_json:
        print(
            json.dumps(
                {
                    "environment": settings.env.value,
                    "config": redacted,
                    "sources": sources,
                    "installation": role,
                    "production_blockers": list(blockers),
                },
                indent=2,
                sort_keys=True,
                default=str,
            )
        )
    else:
        print(f"environment: {settings.env.value}")
        print(f"installation role: {role['role']}")
        print(f"  may: {', '.join(role['capabilities'])}")
        width = max(len(key) for key in redacted)
        for key in sorted(redacted):
            source = sources.get(key, "compiled default")
            print(f"  {key:<{width}}  {redacted[key]!r:<40}  [{source}]")
        if blockers:
            print("\nproduction blockers:")
            for blocker in blockers:
                print(f"  - {blocker}")
    return 1 if blockers else 0


def _config_connectors(settings: Settings) -> int:
    """Print the registered connectors, credentials as a boolean.

    An operator diagnosing a failed discovery run needs to know that `pubmed` is
    registered and keyless — the first question after `UnknownConnector` — and this
    output is safe to paste into a support bundle because it holds no credential.
    """
    from lab_assistant.adapters.connectors.registry import (
        live_connector_registry,
        registry_summary,
    )

    summary = registry_summary(live_connector_registry(settings))
    # Whether licensed copies are fetched (and archived): the steward's setting,
    # and a source that serves them.
    licensed_source = any(entry.get("serves_licensed") for entry in summary)
    summary.append(
        {
            "licensed_route": "on"
            if settings.rights_archive_licensed_content and licensed_source
            else "off",
            "archive_licensed_content": settings.rights_archive_licensed_content,
            "licensed_source_registered": licensed_source,
        }
    )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


async def _db(args: argparse.Namespace, settings: Settings) -> int:
    from lab_assistant.adapters.db.engine import create_schema, make_engine
    from lab_assistant.adapters.db.tables import METADATA

    if args.db_command == "set-password":
        return await _set_password(args, settings)
    if args.db_command == "backfill-review":
        return await _backfill_review(args, settings)
    if args.db_command in ("create-admin", "verify-audit", "verify-restore", "revoke-sessions"):
        return await _db_service_command(args, settings)

    engine = make_engine(settings)
    try:
        if args.db_command == "create":
            await create_schema(engine)
            print(f"created {len(METADATA.tables)} tables in {settings.sync_database_url}")
            return 0
        # `check`: every table the application declares must exist.
        from sqlalchemy import inspect

        async with engine.connect() as connection:
            existing = await connection.run_sync(
                lambda sync_connection: set(inspect(sync_connection).get_table_names())
            )
        missing = sorted(set(METADATA.tables) - existing)
        if missing:
            print("missing tables:", ", ".join(missing), file=sys.stderr)
            return 1
        print(f"schema matches: {len(METADATA.tables)} tables present")
        return 0
    finally:
        await engine.dispose()


async def _db_service_command(args: argparse.Namespace, settings: Settings) -> int:
    """Operator commands that go through the application services, not raw SQL.

    Every one of these is referenced by a runbook. They exist as commands rather
    than as psql recipes because a hand-written ``UPDATE`` leaves an unexplained
    state and an audit trail that still verifies while being incomplete.
    """
    import os
    from getpass import getpass

    from lab_assistant.application.accounts import AccountService
    from lab_assistant_api.deps import build_container

    container = build_container(settings)
    try:
        accounts = AccountService(container.context)

        if args.db_command == "create-admin":
            # The password never comes from argv: it would be visible in `ps` and in
            # the operator's shell history.
            password = os.environ.get("LAB_ADMIN_PASSWORD") or getpass("admin password: ")
            if len(password) < 12:
                print("password must be at least 12 characters", file=sys.stderr)
                return 1
            user = await accounts.create_user(email=args.email, password=password)
            workspace, membership = await accounts.create_workspace(
                slug=args.workspace.lower(),
                display_name=args.display_name or args.workspace,
                owner_user_id=user.id,
            )
            print(
                json.dumps(
                    {
                        "user_id": str(user.id),
                        "workspace_id": str(workspace.id),
                        "workspace_slug": workspace.slug,
                        "role": membership.role.value,
                    },
                    indent=2,
                )
            )
            return 0

        if args.db_command == "revoke-sessions":
            user = await accounts.revoke_sessions(user_id=UUID(args.user))
            print(f"sessions revoked for {user.id}; auth epoch is now {user.auth_epoch}")
            return 0

        workspace_id = await _workspace_id(container, args.workspace)
        if workspace_id is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1
        if args.db_command == "verify-audit":
            ok, problems = await _verify_audit(container, workspace_id)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            print("audit chain verifies" if ok else "audit chain FAILED", file=sys.stderr)
            return 0 if ok else 1
        return await _verify_restore(container, workspace_id)
    finally:
        for hook in container.shutdown:
            await hook()


def _read_new_password() -> str | None:
    """The new password from ``LAB_NEW_PASSWORD``, or typed twice at a prompt.

    Never from argv, where it would show in ``ps`` and shell history. Typed twice
    because the point of this command is to know for certain what the password is.
    """
    import os
    from getpass import getpass

    from_env = os.environ.get("LAB_NEW_PASSWORD")
    if from_env:
        return from_env
    first = getpass("new password: ")
    if getpass("again: ") != first:
        print("the two passwords differ; nothing was changed", file=sys.stderr)
        return None
    return first


async def _set_password(
    args: argparse.Namespace,
    settings: Settings,
    *,
    container: Any | None = None,
    read_password: Any = _read_new_password,
) -> int:
    """Set a password from the server, for the account that can no longer sign in.

    Goes through the account service, so the change is hashed the way sign-in
    checks it, every earlier session stops working, and the audit log records it.
    """
    from lab_assistant.application.accounts import AccountService
    from lab_assistant.contracts.errors import ValidationFailure
    from lab_assistant.domain.workspace import normalise_email

    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        email = normalise_email(args.email)
        async with container.context.uow_factory() as uow:
            user = await uow.users.get_by_email(email)
        if user is None:
            print(f"no account has the email {email}", file=sys.stderr)
            return 1
        password = read_password()
        if password is None:
            return 1
        try:
            await AccountService(container.context).set_password(
                user_id=user.id, password=password, actor_id=None
            )
        except ValidationFailure as error:
            print(f"{error}; nothing was changed", file=sys.stderr)
            return 1
        print(f"password set for {email}; every earlier sign-in has ended")
        if not user.is_active:
            print("the account is deactivated, so it still cannot sign in", file=sys.stderr)
        return 0
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


async def _backfill_review(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """Fill the tables bulk review reads, for works and proposals that predate them.

    Safe to run any number of times: a work that already has a summary, a
    proposal already in the queue, and a workspace that already has a review
    history are left alone. The deploy script runs it after
    every migration, so it is normally a no-op that takes a second.
    """
    from lab_assistant.application.bulk_review import BulkReviewService

    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        if args.workspace:
            workspace_id = await _workspace_id(container, args.workspace)
            if workspace_id is None:
                print(f"workspace {args.workspace!r} not found", file=sys.stderr)
                return 1
            workspaces = [(args.workspace, workspace_id)]
        else:
            async with container.context.uow_factory() as uow:
                workspaces = [(w.slug, w.id) for w in await uow.workspaces.list_workspaces()]
        service = BulkReviewService(container.context)
        for slug, workspace_id in workspaces:
            done = await service.backfill(workspace_id)
            print(
                f"{slug}: {done['summarised']} summaries built, "
                f"{done['queued']} duplicate pairs queued, "
                f"{done['history']} earlier review steps recorded"
            )
        return 0
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


async def _workspace_id(container: Any, slug: str) -> UUID | None:
    async with container.context.uow_factory() as uow:
        workspace = await uow.workspaces.get_by_slug(slug.lower())
    return workspace.id if workspace else None


async def _verify_audit(container: Any, workspace_id: UUID) -> tuple[bool, tuple[str, ...]]:
    from lab_assistant.provenance.audit import verify_chain

    async with container.context.uow_factory() as uow:
        events = await uow.audit.list_events(workspace_id, limit=1_000_000)
    return verify_chain(events)


async def _verify_restore(container: Any, workspace_id: UUID) -> int:
    """Confirm a restored deployment is coherent before it serves anything.

    A restore fails in more ways than one, and each needs its own answer:

    - the audit chain can be truncated;
    - a row can point at an object nothing registered, which is what every
      installation that predates the object registry looks like;
    - a registered object's bytes can be absent, denied, cold or corrupt — four
      different next moves, and reporting them as one loses the distinction;
    - a stored manifest can disagree with the digest the release records, or be
      unparseable, which is itself the finding rather than a traceback;
    - a release can have every byte it needs and no search projection, which
      makes it unservable for a different reason;
    - a manifest can name claim revisions or a scope version the database no
      longer holds, which is a release that cannot answer however intact its
      bytes are;
    - an alias can point at a release that is not servable.

    Everything pages with a keyset cursor. The previous implementation read a
    thousand releases and declared the restore verified, which is the failure the
    corpus was already large enough to hit.
    """
    from lab_assistant.application.pagination import iter_pages
    from lab_assistant.application.storage_inventory import (
        PayloadCheck,
        StorageInventoryService,
    )
    from lab_assistant.contracts.release import ReleaseManifest

    problems: list[str] = []
    releases_checked = manifests_checked = aliases_checked = projections_checked = 0
    claims_checked = claims_missing = 0

    chain_ok, chain_problems = await _verify_audit(container, workspace_id)
    problems.extend(f"audit: {problem}" for problem in chain_problems)

    context = container.context
    inventory = await StorageInventoryService(context).sweep(
        workspace_id, payload_check=PayloadCheck.DIGEST
    )
    problems.extend(f"storage: {finding.detail}" for finding in inventory.blocking)

    async with context.uow_factory() as uow:
        async for release in iter_pages(
            lambda after, size: uow.releases.list_all_releases(
                workspace_id, limit=size, after_id=after
            )
        ):
            if not release.status.is_servable:
                continue
            releases_checked += 1
            if release.release_manifest_object_id is None:
                problems.append(f"release {release.id}: no stored manifest object")
                continue
            try:
                payload = await context.object_store.get(release.release_manifest_object_id)
            except Exception as exc:  # a missing or corrupt object is the finding
                problems.append(f"release {release.id}: manifest object unreadable ({exc})")
                continue
            try:
                manifest = ReleaseManifest.model_validate(json.loads(payload))
            except Exception as exc:
                # A manifest that will not parse used to raise out of the whole
                # check, so one bad release hid every finding after it.
                problems.append(f"release {release.id}: manifest does not parse ({exc})")
                continue
            manifests_checked += 1
            # A servable release that declared a projection and has none cannot
            # answer a question. The bytes can all be present and the release
            # still be unservable, so this is its own check.
            if release.projection_ready_profiles and context.search_index is not None:
                chunks = await context.search_index.count_chunks(workspace_id, release.id)
                if chunks == 0:
                    problems.append(
                        f"release {release.id}: declares projections for "
                        f"{', '.join(release.projection_ready_profiles)} and has no chunks"
                    )
                else:
                    projections_checked += 1
            if release.manifest_sha256 and manifest.manifest_sha256 != release.manifest_sha256:
                problems.append(
                    f"release {release.id}: stored manifest digests to "
                    f"{manifest.manifest_sha256[:12]}…, the release records "
                    f"{release.manifest_sha256[:12]}…"
                )
            for scope_version_id in manifest.scope_version_ids:
                if await uow.configs.get_scope_version(workspace_id, scope_version_id) is None:
                    problems.append(
                        f"release {release.id}: scope version {scope_version_id} is absent"
                    )

            for record in manifest.items:
                # The claim revisions this release serves. A manifest naming a
                # revision the database no longer has is a release that cannot
                # answer about that claim, however intact its bytes are.
                for revision_id in record.claim_revision_ids:
                    if await uow.claims.get_revision(workspace_id, revision_id) is None:
                        problems.append(
                            f"release {release.id}: claim revision {revision_id} "
                            f"for work {record.work_id} is absent"
                        )
                        claims_missing += 1
                    else:
                        claims_checked += 1
                if record.rendition_digest is None:
                    continue
                stored = await context.object_store.get_by_digest(
                    record.rendition_digest, workspace_id=workspace_id
                )
                if stored is None:
                    problems.append(
                        f"release {release.id}: object {record.rendition_digest[:12]}… "
                        f"for work {record.work_id} is not in the store"
                    )

        for alias in await uow.releases.list_aliases(workspace_id):
            aliases_checked += 1
            if alias.release_id is None:
                problems.append(f"alias {alias.alias}: points at nothing")
                continue
            target = await uow.releases.get(workspace_id, alias.release_id)
            if target is None:
                problems.append(f"alias {alias.alias}: release {alias.release_id} is absent")
            elif not target.status.is_servable:
                problems.append(
                    f"alias {alias.alias}: release {alias.release_id} is "
                    f"{target.status.value}, which is not servable"
                )

    advisory = [finding.as_dict() for finding in inventory.findings if not finding.blocks_serving]
    print(
        json.dumps(
            {
                "audit_chain": "ok" if chain_ok else "failed",
                "releases_checked": releases_checked,
                "manifests_checked": manifests_checked,
                "projections_checked": projections_checked,
                "claim_revisions_checked": claims_checked,
                "claim_revisions_missing": claims_missing,
                "aliases_checked": aliases_checked,
                "storage": inventory.as_dict(),
                "advisory": advisory,
                "problems": problems,
            },
            indent=2,
        )
    )
    if problems:
        print(
            f"{len(problems)} problem(s): do not serve this restore until each one is explained",
            file=sys.stderr,
        )
        return 1
    print("restore verified", file=sys.stderr)
    return 0


async def _storage(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """Sweep the join between the database and the object store, or repair it.

    ``container`` is injectable so a test drives the same code an operator does.
    """
    from lab_assistant.application.storage_inventory import (
        PayloadCheck,
        StorageInventoryService,
    )

    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        if args.storage_command == "migrate":
            return await _storage_migrate(args, settings, container)

        workspace_id = await _workspace_id(container, args.workspace)
        if workspace_id is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1
        service = StorageInventoryService(container.context)

        if args.storage_command == "scan":
            report = await service.sweep(
                workspace_id,
                payload_check=PayloadCheck(args.verify),
                report_orphans=not args.skip_orphans,
            )
            print(json.dumps(report.as_dict(), indent=2))
            if report.blocking:
                print(
                    f"{len(report.blocking)} blocking finding(s): do not serve this "
                    "installation until each one is explained",
                    file=sys.stderr,
                )
                return 1
            if report.findings:
                print(
                    f"{len(report.findings)} finding(s), none blocking serving",
                    file=sys.stderr,
                )
            else:
                print("storage and database agree", file=sys.stderr)
            return 0

        report = await service.backfill(workspace_id, dry_run=not args.apply)
        print(json.dumps(report.as_dict(), indent=2))
        if report.unrecoverable:
            print(
                f"{len(report.unrecoverable)} reference(s) the store cannot account for "
                "either: those payloads are gone, and no registry row can be invented "
                "for them",
                file=sys.stderr,
            )
            return 1
        verb = "would register" if report.dry_run else "registered"
        print(f"{verb} {report.registered} object(s)", file=sys.stderr)
        return 0
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


def _destination_store(settings: Settings):
    """Build the migration destination from its own environment namespace.

    ``LAB_MIGRATE_*`` mirrors ``LAB_OBJECT_STORE_*``. A separate namespace
    because both stores have to be described at once, and credentials stay in
    the environment rather than on a command line that lands in shell history
    and process listings.
    """
    import os

    kind = os.environ.get("LAB_MIGRATE_OBJECT_STORE_KIND")
    if not kind:
        raise LabAssistantError(
            "no migration destination configured",
            context={
                "set": "LAB_MIGRATE_OBJECT_STORE_KIND=filesystem|s3|gcs",
                "then": "LAB_MIGRATE_OBJECT_STORE_ROOT, or the LAB_MIGRATE_OBJECT_STORE_* "
                "bucket, region, endpoint and credentials",
            },
        ).with_class(ErrorClass.INVALID_CONTENT)

    if kind == "filesystem":
        root = os.environ.get("LAB_MIGRATE_OBJECT_STORE_ROOT")
        if not root:
            raise LabAssistantError(
                "LAB_MIGRATE_OBJECT_STORE_ROOT is required for a filesystem destination"
            ).with_class(ErrorClass.INVALID_CONTENT)
        from lab_assistant.adapters.object_store.filesystem import FilesystemObjectStore

        return FilesystemObjectStore(Path(root))

    if kind == "s3":
        from lab_assistant.adapters.object_store.s3 import S3ObjectStore, S3StoreConfig

        return S3ObjectStore(
            S3StoreConfig(
                bucket=os.environ.get("LAB_MIGRATE_OBJECT_STORE_BUCKET"),
                region=os.environ.get("LAB_MIGRATE_OBJECT_STORE_REGION"),
                endpoint=os.environ.get("LAB_MIGRATE_OBJECT_STORE_ENDPOINT"),
                access_key=os.environ.get("LAB_MIGRATE_OBJECT_STORE_ACCESS_KEY"),
                secret_key=os.environ.get("LAB_MIGRATE_OBJECT_STORE_SECRET_KEY"),
                session_token=os.environ.get("LAB_MIGRATE_OBJECT_STORE_SESSION_TOKEN"),
                prefix=os.environ.get("LAB_MIGRATE_OBJECT_STORE_PREFIX", ""),
                multipart_threshold=settings.object_store_multipart_threshold_bytes,
            )
        )

    if kind == "gcs":
        from lab_assistant.adapters.object_store.gcs import GcsObjectStore, GcsStoreConfig

        return GcsObjectStore(
            GcsStoreConfig(
                bucket=os.environ.get("LAB_MIGRATE_OBJECT_STORE_BUCKET"),
                project=os.environ.get("LAB_MIGRATE_OBJECT_STORE_PROJECT"),
                endpoint=os.environ.get("LAB_MIGRATE_OBJECT_STORE_ENDPOINT"),
                credentials_path=os.environ.get("LAB_MIGRATE_OBJECT_STORE_CREDENTIALS_PATH"),
                prefix=os.environ.get("LAB_MIGRATE_OBJECT_STORE_PREFIX", ""),
                multipart_threshold=settings.object_store_multipart_threshold_bytes,
            )
        )

    raise LabAssistantError(
        f"unknown LAB_MIGRATE_OBJECT_STORE_KIND {kind!r}; expected 'filesystem', 's3' or 'gcs'"
    ).with_class(ErrorClass.INVALID_CONTENT)


async def _storage_migrate(args: argparse.Namespace, settings: Settings, container: Any) -> int:
    """Inventory both stores, then copy — installation-wide, not per workspace."""
    from lab_assistant.application.storage_migration import (
        MigrationJournal,
        StorageMigrationService,
        VerifyLevel,
    )

    destination = _destination_store(settings)
    run_id = args.run_id or uuid4().hex
    journal_path = args.journal or (
        settings.object_store_root.parent / "migrations" / f"{run_id}.jsonl"
    )
    journal = MigrationJournal(Path(journal_path))
    service = StorageMigrationService(container.context, destination=destination)

    report = await service.migrate(
        journal=journal if args.apply else None,
        dry_run=not args.apply,
        verify=VerifyLevel(args.verify),
        include_source_only=not args.skip_source_only,
        run_id=run_id,
    )
    payload = report.as_dict()
    payload["journal"] = str(journal.path)
    print(json.dumps(payload, indent=2))

    close = getattr(destination, "aclose", None)
    if close is not None:
        await close()

    if report.problems:
        print(
            f"{len(report.problems)} object(s) did not migrate: the old store stays "
            "primary until each one is explained",
            file=sys.stderr,
        )
        return 1
    if report.dry_run:
        print(
            f"would copy {report.copied} object(s), {report.bytes_copied} bytes; "
            f"re-run with --apply (resume id {report.run_id})",
            file=sys.stderr,
        )
        return 0
    print(
        f"copied {report.copied} object(s), verified {report.verified}; "
        "the old store is still primary until you change the configuration",
        file=sys.stderr,
    )
    return 0


async def _backup(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """Take, check, or put back a private recovery backup.

    ``container`` is injectable so a test drives the same code an operator does,
    rather than a parallel implementation that could disagree with it.
    """
    from lab_assistant.adapters.db.migrations import migration_order
    from lab_assistant.adapters.object_store.filesystem import FilesystemObjectStore
    from lab_assistant.application.backup import BackupService, installation_identity
    from lab_assistant.application.storage_migration import VerifyLevel
    from lab_assistant.domain.recovery import RestoreIntent

    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        snapshot = getattr(container, "database_snapshot", None)
        if snapshot is None:
            snapshot = _database_snapshot(container, settings)
        installation_id, identity_source = installation_identity(settings)
        service = BackupService(
            container.context,
            snapshot=snapshot,
            installation_id=installation_id,
            store_factory=FilesystemObjectStore,
            writer_epoch=settings.writer_epoch,
            identity_source=identity_source,
        )

        if args.backup_command == "create":
            report = await service.create(
                args.directory,
                include_objects=not args.skip_objects,
                dry_run=args.dry_run,
                verify=VerifyLevel(args.verify),
            )
            print(json.dumps(report.as_dict(), indent=2, default=str))
            if report.problems:
                for problem in report.problems:
                    print(f"  - {problem}", file=sys.stderr)
                return 1
            if report.dry_run:
                print(
                    "dry run: nothing was written. Re-run without --dry-run to take it.",
                    file=sys.stderr,
                )
                return 0
            manifest = report.manifest
            assert manifest is not None  # create always builds one when it writes
            if manifest.incomplete:
                for item in manifest.incomplete:
                    print(f"  - incomplete: {item}", file=sys.stderr)
                print(
                    "this backup records a hole in itself; a known hole is not a recovery point",
                    file=sys.stderr,
                )
                return 1
            print(
                f"backup {manifest.backup_id} written to {report.directory}. "
                "Put it in encrypted off-site storage: it holds password hashes and "
                "unreviewed evidence.",
                file=sys.stderr,
            )
            return 0

        if args.backup_command == "verify":
            verification = await service.verify(args.directory, check_objects=not args.skip_objects)
            print(json.dumps(verification.as_dict(), indent=2, default=str))
            if not verification.ok:
                for problem in verification.problems:
                    print(f"  - {problem}", file=sys.stderr)
                print(
                    f"{len(verification.problems)} problem(s): this backup is not a "
                    "recovery point until each one is explained",
                    file=sys.stderr,
                )
                return 1
            print(
                f"verified {verification.components_checked} component(s) and "
                f"{verification.objects_checked} object(s)",
                file=sys.stderr,
            )
            return 0

        report = await service.restore(
            args.directory,
            intent=RestoreIntent(args.intent),
            apply=args.apply,
            origin_is_fenced=args.origin_is_fenced,
            migration_order=migration_order(),
            clean=args.clean,
            verify=VerifyLevel(args.verify),
        )
        print(json.dumps(report.as_dict(), indent=2, default=str))
        for step in report.next_steps:
            print(f"  next: {step}", file=sys.stderr)
        if report.problems:
            for problem in report.problems:
                print(f"  - {problem}", file=sys.stderr)
            print(
                f"{len(report.problems)} blocking finding(s): this restore is refused",
                file=sys.stderr,
            )
            return 1
        if not report.applied:
            print("preflight only: nothing was changed. Re-run with --apply.", file=sys.stderr)
        return 0
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


async def _archive_publish(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """Move the library head to a snapshot, or judge an interrupted attempt.

    `publish` without `--apply` checks the head and reports the verdict without
    touching anything, because the interesting failures — a fenced epoch, a
    foreign owner — are worth seeing before an upload starts.
    """
    from lab_assistant.application.archive_publish import PublicationService
    from lab_assistant.application.backup import installation_identity

    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        workspace_id = await _workspace_id(container, args.workspace)
        if workspace_id is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1

        installation_id, _source = installation_identity(settings)
        library_id = UUID(args.library_id) if args.library_id else workspace_id
        service = PublicationService(
            container.context,
            control=_archive_control(settings),
            library_id=library_id,
            installation_id=installation_id,
            writer_epoch=settings.writer_epoch,
            verifier=_archive_verifier(settings),
            require_signature=settings.archive_require_signature,
        )

        if args.archive_command == "reconcile":
            verdicts = await service.reconcile(apply=args.apply)
            print(json.dumps([verdict.as_dict() for verdict in verdicts], indent=2))
            if not args.apply and verdicts:
                print(
                    "judgement only: re-run with --apply to record these outcomes",
                    file=sys.stderr,
                )
            return 0

        report = await service.publish(workspace_id, args.directory, dry_run=not args.apply)
        print(json.dumps(report.as_dict(), indent=2, default=str))
        for step in report.next_steps:
            print(f"  next: {step}", file=sys.stderr)
        if not report.ok:
            for problem in report.problems:
                print(f"  - {problem}", file=sys.stderr)
            return 1
        return 0
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


def _archive_signer(settings: Settings):
    """The publisher's signing key, when this deployment was given one.

    Settings that are present and never read are the F18 pattern, and these
    were: until this was wired, configuring a key signed nothing.
    """
    if settings.archive_signing_key_path is None:
        return None
    if not settings.archive_signing_key_id:
        raise LabAssistantError(
            "LAB_ARCHIVE_SIGNING_KEY_PATH is set and LAB_ARCHIVE_SIGNING_KEY_ID is not",
            context={"hint": "a reader pins keys by identifier, so a signature needs one"},
        ).with_class(ErrorClass.INVALID_QUERY)
    from lab_assistant.adapters.signing import Ed25519Signer

    return Ed25519Signer.from_path(
        settings.archive_signing_key_path, key_identifier=settings.archive_signing_key_id
    )


def _archive_verifier(settings: Settings):
    """The keys this deployment trusts, or ``None`` when it was told of none."""
    if not settings.archive_trusted_keys:
        return None
    from lab_assistant.adapters.signing import Ed25519Verifier

    return Ed25519Verifier(settings.archive_trusted_keys)


def _archive_control(settings: Settings):
    """The control store for the configured backend.

    The head needs compare-and-swap, which every backend offers and none offers
    the same way — an ETag, a generation, a digest under a lock. It is built
    from the archive store when one is configured, and from the object store
    otherwise (`Settings.archive_store_settings`).
    """
    settings = settings.archive_store_settings()
    if settings.object_store_kind == "s3":
        from lab_assistant.adapters.object_store.control import S3ControlStore
        from lab_assistant.adapters.object_store.s3 import S3StoreConfig

        return S3ControlStore(S3StoreConfig.from_settings(settings))
    if settings.object_store_kind == "gcs":
        from lab_assistant.adapters.object_store.control import GcsControlStore
        from lab_assistant.adapters.object_store.gcs import GcsStoreConfig

        return GcsControlStore(GcsStoreConfig.from_settings(settings))
    from lab_assistant.adapters.object_store.control import FilesystemControlStore

    return FilesystemControlStore(settings.object_store_root)


def _database_snapshot(container: Any, settings: Settings):
    """The dump/restore adapter over the container's own engine.

    Built here rather than in the container because nothing else needs it: an
    API process that held a `pg_dump` runner would be carrying a privilege it
    never uses.
    """
    from lab_assistant.adapters.db.snapshot import PostgresDatabaseSnapshot

    engine = getattr(container, "engine", None)
    if engine is None:
        from lab_assistant.adapters.db.engine import make_engine

        engine = make_engine(settings)
    return PostgresDatabaseSnapshot(engine, database_url=settings.database_url)


async def _archive(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """Package a release into a portable snapshot, or check one.

    `inspect` and `verify` take a directory and open no database: that is the
    importer's position, and a validator that needed the producer's database
    would be checking the wrong thing.
    """
    from lab_assistant.application.archive_validate import validate_snapshot

    if args.archive_command == "policy":
        return await _archive_policy(args, settings, container=container)

    if args.archive_command == "fetch":
        return await _archive_fetch(args, settings, container=container)

    if args.archive_command == "import":
        return await _archive_import(args, settings, container=container)

    if args.archive_command == "retention":
        return await _archive_retention(args, settings, container=container)

    if args.archive_command in ("inspect", "verify"):
        policy = None
        if args.policy is not None:
            policy = _load_checkpoint(args.policy)
            if policy is None:
                return 1
        report = validate_snapshot(
            args.directory,
            verifier=_archive_verifier(settings),
            require_signature=settings.archive_require_signature,
            policy=policy,
            now=_now(container),
            payloads=getattr(args, "payloads", False),
        )
        print(json.dumps(report.as_dict(), indent=2, default=str))
        if args.archive_command == "inspect":
            # Reporting, not a gate: inspect says what is there, and `verify`
            # is the one whose exit code a script should branch on.
            return 0
        if not report.ok:
            for finding in report.blocking:
                print(f"  - {finding.code}: {finding.detail}", file=sys.stderr)
            print(
                f"{len(report.blocking)} blocking finding(s): this snapshot cannot be "
                "imported until each one is explained",
                file=sys.stderr,
            )
            return 1
        advisory = [f for f in report.findings if not f.blocks]
        for finding in advisory:
            print(f"  - {finding.code}: {finding.detail}", file=sys.stderr)
        print("snapshot valid", file=sys.stderr)
        return 0

    from lab_assistant.application.archive_catalog import ArchiveCatalogBuilder
    from lab_assistant.application.backup import installation_identity

    if args.archive_command in ("publish", "reconcile"):
        return await _archive_publish(args, settings, container=container)

    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        workspace_id = await _workspace_id(container, args.workspace)
        if workspace_id is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1

        installation_id, _source = installation_identity(settings)
        # One library per workspace in v1. Joining several into one, or
        # importing another lab's, needs a mapping workflow that does not
        # exist yet, so the default is the identity mapping.
        library_id = UUID(args.library_id) if args.library_id else workspace_id
        builder = ArchiveCatalogBuilder(
            container.context,
            library_id=library_id,
            installation_id=installation_id,
            writer_epoch=settings.writer_epoch,
            signer=_archive_signer(settings),
        )
        # The checkpoint current now, so the snapshot names the policy it was
        # built under. Read from the archive, and a failure to read it raises:
        # a snapshot that recorded "no policy" because the head was unreadable
        # would let a reader apply an older checkpoint than it should.
        from lab_assistant.application.archive_control import read_policy_head

        policy_head, _version = await read_policy_head(_archive_control(settings), library_id)
        build = await builder.build(
            workspace_id,
            args.directory,
            release_ids=tuple(UUID(value) for value in args.release_id)
            if args.release_id
            else None,
            policy_sequence=policy_head.policy_sequence if policy_head else 0,
            policy_artifact_digest=policy_head.checkpoint_digest if policy_head else None,
        )
        print(json.dumps(build.as_dict(), indent=2, default=str))
        if not build.ok:
            for problem in build.problems:
                print(f"  - {problem}", file=sys.stderr)
            return 1
        print(
            f"snapshot {build.snapshot_id} written to {build.directory}. "
            "Run `lab archive verify` on it before anything depends on it.",
            file=sys.stderr,
        )
        return 0
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


async def _archive_import(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """Import a fetched snapshot. Refuses anything that does not validate."""
    from lab_assistant.application.archive_import import SnapshotImporter

    group_map: dict[UUID, UUID] = {}
    for entry in args.group_map:
        source, _, local = entry.partition("=")
        group_map[UUID(source)] = UUID(local)
    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        workspace_id = await _workspace_id(container, args.workspace)
        if workspace_id is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1
        report = await SnapshotImporter(
            container.context,
            library_id=UUID(args.library_id),
            verifier=_archive_verifier(settings),
            require_signature=settings.archive_require_signature,
            group_map=group_map,
        ).import_snapshot(workspace_id, args.directory)
        print(json.dumps(report.as_dict(), indent=2))
        for problem in report.problems:
            print(f"  - {problem}", file=sys.stderr)
        for note in report.notes:
            print(f"  note: {note}", file=sys.stderr)
        return 0 if report.ok else 1
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


async def _archive_retention(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """Plan a purge, or apply a reviewed one. Planning never deletes."""
    from lab_assistant.application.archive_retention import RetentionPlanner

    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        workspace_id = await _workspace_id(container, args.workspace)
        if workspace_id is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1
        control = _archive_control(settings)
        planner = RetentionPlanner(
            container.context,
            control=control,
            library_id=UUID(args.library_id) if args.library_id else workspace_id,
        )
        if args.retention_command == "plan":
            plan = await planner.plan(
                workspace_id,
                keep_last=args.keep_last,
                held_snapshots=tuple(UUID(value) for value in args.hold_snapshot),
                held_digests=tuple(args.hold_digest),
            )
            text = json.dumps(plan.as_dict(), indent=2)
            print(text)
            if args.out:
                Path(args.out).write_text(text + "\n", encoding="utf-8")
            for reason in plan.blocked:
                print(f"  kept: {reason}", file=sys.stderr)
            print(
                f"{len(plan.deletions)} key(s) would be deleted; review the plan, then "
                "`lab archive retention apply` it",
                file=sys.stderr,
            )
            return 0
        if not hasattr(control, "delete"):
            print(
                "this archive backend does not delete from this process: a bucket's deletion "
                "authority is a separate principal with its own lifecycle rules (ADR-0028)",
                file=sys.stderr,
            )
            return 1
        result = await planner.apply(
            workspace_id, json.loads(Path(args.plan).read_bytes()), deletion=control
        )
        print(json.dumps(result, indent=2))
        return 0
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


async def _archive_fetch(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """Copy the head's snapshot into a directory, reading and never writing.

    The command a reader runs first, so it needs no database: what it produces
    is a directory that validates with its payloads, and importing it is a
    separate step that can be retried without fetching again.
    """
    from lab_assistant.application.archive_fetch import SnapshotFetcher

    fetcher = SnapshotFetcher(
        _archive_control(settings),
        library_id=UUID(args.library_id),
        verifier=_archive_verifier(settings),
        require_signature=settings.archive_require_signature,
        max_object_bytes=settings.object_store_max_object_bytes or None,
    )
    report = await fetcher.fetch(args.directory, now=_now(container))
    print(json.dumps(report.as_dict(), indent=2, default=str))
    for problem in report.problems:
        print(f"  - {problem}", file=sys.stderr)
    if report.validation is not None:
        for finding in report.validation.blocking:
            print(f"  - {finding.code}: {finding.detail}", file=sys.stderr)
    if not report.ok:
        print(
            "the fetched snapshot is not complete and valid; nothing may import it", file=sys.stderr
        )
        return 1
    print(
        f"snapshot {report.head.snapshot_id if report.head else '?'} fetched to {args.directory}: "
        f"{report.fetched} file(s) copied, {report.resumed} already present",
        file=sys.stderr,
    )
    return 0


def _now(container: Any | None):
    """The composition root's clock when there is one, the system's otherwise.

    Freshness is a statement about a moment. A command that drives services
    through a container asks that container's clock, so the command and the
    services agree about what time it is — in production both are the system
    clock, and under test both are the harness's.
    """
    if container is not None:
        return container.context.now()
    from lab_assistant.contracts.runtime import system_clock

    return system_clock()


def _load_checkpoint(path: Path):
    """A checkpoint file parsed, or ``None`` with the reason on stderr."""
    from lab_assistant.contracts.archive_policy import PolicyCheckpoint

    try:
        return PolicyCheckpoint.model_validate(json.loads(Path(path).read_bytes()))
    except (OSError, ValueError) as exc:
        print(f"{path} is not a readable policy checkpoint ({exc})", file=sys.stderr)
        return None


async def _archive_policy(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """Issue, fetch, or check policy checkpoints.

    `inspect` and `verify` take a file and open no database, for the reason the
    snapshot commands do. `status` reads the archive the way a reader will —
    the head, then the checkpoint it names — and exits non-zero unless that
    checkpoint is current, so a monitor can alert before readers go quiet.
    """
    from lab_assistant.application.archive_validate import validate_policy_checkpoint

    if args.policy_command in ("inspect", "verify"):
        report = validate_policy_checkpoint(
            args.file,
            verifier=_archive_verifier(settings),
            require_signature=settings.archive_require_signature,
            now=_now(container),
        )
        print(json.dumps(report.as_dict(), indent=2, default=str))
        if args.policy_command == "inspect":
            return 0
        for finding in report.findings:
            print(f"  - {finding.code}: {finding.detail}", file=sys.stderr)
        if not report.ok:
            print(
                f"{len(report.blocking)} blocking finding(s): a reader must not apply this "
                "checkpoint",
                file=sys.stderr,
            )
            return 1
        print("checkpoint valid", file=sys.stderr)
        return 0

    from datetime import timedelta

    from lab_assistant.application.archive_policy import PolicyCheckpointBuilder, PolicyService
    from lab_assistant.application.backup import installation_identity

    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        workspace_id = await _workspace_id(container, args.workspace)
        if workspace_id is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1

        installation_id, _source = installation_identity(settings)
        library_id = UUID(args.library_id) if args.library_id else workspace_id
        public_hours = settings.archive_policy_public_validity_hours
        service = PolicyService(
            container.context,
            control=_archive_control(settings),
            builder=PolicyCheckpointBuilder(
                container.context,
                library_id=library_id,
                installation_id=installation_id,
                writer_epoch=settings.writer_epoch,
                validity=timedelta(hours=settings.archive_policy_validity_hours),
                public_validity=timedelta(hours=public_hours) if public_hours else None,
                signer=_archive_signer(settings),
            ),
            library_id=library_id,
            installation_id=installation_id,
            writer_epoch=settings.writer_epoch,
        )

        if args.policy_command == "status":
            return await _archive_policy_status(
                service, settings, library_id, now=container.context.now()
            )

        issued = await service.issue(workspace_id, dry_run=not args.apply)
        print(json.dumps(issued.as_dict(), indent=2, default=str))
        for step in issued.next_steps:
            print(f"  next: {step}", file=sys.stderr)
        if not issued.ok:
            for problem in issued.problems:
                print(f"  - {problem}", file=sys.stderr)
            return 1
        return 0
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


async def _archive_policy_status(
    service: Any, settings: Settings, library_id: UUID, *, now: Any
) -> int:
    from lab_assistant.application.archive_validate import validate_policy_payload

    head, _version = await service.read_head()
    if head is None:
        print(
            json.dumps({"library_id": str(library_id), "policy_head": None}, indent=2),
        )
        print(
            "no policy checkpoint has been issued for this library; "
            "`lab archive policy publish --apply` issues the first",
            file=sys.stderr,
        )
        return 1
    # The bytes a reader would fetch, through the checks `verify` runs, rather
    # than through a second implementation of them.
    report = validate_policy_payload(
        await service.fetch_bytes(head),
        name=Path(head.location).name,
        location=head.location,
        verifier=_archive_verifier(settings),
        require_signature=settings.archive_require_signature,
        now=now,
        library_id=library_id,
    )
    if report.checkpoint is not None and report.checkpoint.signing_digest() != (
        head.checkpoint_digest
    ):
        print(
            "the checkpoint does not digest to what the policy head records",
            file=sys.stderr,
        )
        return 1
    print(json.dumps({"policy_head": head.model_dump(mode="json"), **report.as_dict()}, indent=2))
    for finding in report.findings:
        print(f"  - {finding.code}: {finding.detail}", file=sys.stderr)
    current = report.ok and report.verdict is not None and report.verdict.serves(public=False)
    return 0 if current else 1


async def _installation(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """The handover commands. Each is safe to repeat; ``promote`` changes
    nothing without ``--apply``."""
    from lab_assistant.application.backup import installation_identity
    from lab_assistant.application.handover import HandoverService
    from lab_assistant.contracts.handover import HandoverStatement

    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        workspace_id = await _workspace_id(container, args.workspace)
        if workspace_id is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1
        installation_id, _source = installation_identity(settings)
        service = HandoverService(
            container.context,
            control=_archive_control(settings),
            library_id=UUID(args.library_id) if args.library_id else workspace_id,
            installation_id=installation_id,
            writer_epoch=settings.writer_epoch,
        )

        if args.installation_command == "status":
            print(json.dumps(await service.status(), indent=2))
            return 0

        if args.installation_command == "drain":
            drained = await service.drain(workspace_id)
            print(json.dumps(drained.as_dict(), indent=2, default=str))
            if not drained.ok or drained.statement is None:
                for blocker in drained.blockers:
                    print(f"  - {blocker.code}: {blocker.detail}", file=sys.stderr)
                return 1
            Path(args.statement).write_text(
                drained.statement.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
            print(f"drain statement written to {args.statement}", file=sys.stderr)
            return 0

        statement = (
            HandoverStatement.model_validate_json(Path(args.statement).read_bytes())
            if args.statement
            else None
        )
        promoted = await service.promote(
            workspace_id,
            statement=statement,
            origin_fenced=args.origin_fenced,
            accept_loss=args.accept_loss,
            dry_run=not args.apply,
        )
        print(json.dumps(promoted.as_dict(), indent=2, default=str))
        for step in promoted.next_steps:
            print(f"  next: {step}", file=sys.stderr)
        if not promoted.ok:
            print(f"  - {promoted.verdict.detail}", file=sys.stderr)
            return 1
        return 0
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


async def _task(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """Inspect and steer one task.

    ``container`` is injectable so a test drives the same code an operator does,
    against the in-memory adapters, rather than a parallel implementation that
    could disagree with the real one.
    """
    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        workspace_id = await _workspace_id(container, args.workspace)
        if workspace_id is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1

        if args.task_command == "queue":
            snapshot = await container.orchestrator.queue_snapshot(workspace_id=workspace_id)
            print(json.dumps(snapshot, indent=2, sort_keys=True, default=str))
            return 0

        task_id = UUID(args.task)
        if args.task_command == "retry":
            task = await container.orchestrator.retry_dead_letter(
                workspace_id=workspace_id, task_id=task_id
            )
            print(f"task {task.id} re-queued as {task.state.value} (attempt {task.attempt})")
            return 0

        async with container.context.uow_factory() as uow:
            task = await uow.tasks.get(workspace_id, task_id)
            if task is None:
                print(f"task {task_id} not found", file=sys.stderr)
                return 1
            if args.task_command == "cancel":
                if task.state.is_terminal:
                    print(
                        f"task {task_id} is already {task.state.value}; nothing to cancel",
                        file=sys.stderr,
                    )
                    return 1
                task.cancel(now=container.context.now())
                task.error_detail = args.reason
                await uow.tasks.update(task)
                await uow.commit()
                print(f"task {task_id} cancelled ({args.reason})")
                return 0
            print(
                json.dumps(
                    {
                        "id": str(task.id),
                        "stage": task.stage.value,
                        "state": task.state.value,
                        "attempt": task.attempt,
                        "max_attempts": task.max_attempts,
                        "lease_owner": task.lease_owner,
                        "lease_expires_at": task.lease_expires_at,
                        "not_before": task.not_before,
                        "depends_on": [str(item) for item in task.depends_on],
                        "error_class": task.error_class.value if task.error_class else None,
                        "error_detail": task.error_detail,
                        "counts_as_failure": task.state.counts_as_failure,
                        "input_fingerprint": task.input_fingerprint,
                    },
                    indent=2,
                    default=str,
                )
            )
            return 0
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


async def _worker(args: argparse.Namespace, settings: Settings) -> int:
    import socket

    from lab_assistant.domain.installation import InstanceCapabilities
    from lab_assistant_api.deps import build_container  # composition root reuse

    # Whether workers run is a deployment decision rather than a setting, so the
    # refusal lives where one actually starts. It matters most in the case that
    # looks harmless: a reader restored from a publisher's backup inherits a
    # queue full of ready work and would begin acquiring and publishing as the
    # installation it was copied from.
    refusal = InstanceCapabilities(role=settings.installation_role).refuse_worker_startup()
    if refusal is not None:
        print(refusal, file=sys.stderr)
        print(
            "set LAB_INSTALLATION_ROLE=publisher if this host is meant to be the "
            "publisher, and make sure the original one is not.",
            file=sys.stderr,
        )
        return 2

    owner = args.owner or f"{socket.gethostname()}/{args.worker_class}"
    container = build_container(settings)
    orchestrator = container.orchestrator
    try:
        if args.once:
            result = await orchestrator.run_once(owner=owner, worker_class=args.worker_class)
            print(json.dumps(result.__dict__))
            return 0
        print(f"worker {owner} started (stages: {args.worker_class})", file=sys.stderr)
        while True:
            result = await orchestrator.run_once(owner=owner, worker_class=args.worker_class)
            if result.idle:
                await asyncio.sleep(settings.worker_poll_interval_seconds)
    except KeyboardInterrupt:  # pragma: no cover - operator interrupt
        print("worker stopping", file=sys.stderr)
        return 0
    finally:
        for hook in container.shutdown:
            await hook()


async def _template(args: argparse.Namespace, settings: Settings) -> int:
    """`lab template register|list`: the same service as the Datasheets page."""
    from pathlib import Path

    import yaml

    from lab_assistant.application.context import resolve_actor
    from lab_assistant.application.datasheets import DatasheetService
    from lab_assistant_api.deps import build_container

    container = build_container(settings)
    try:
        async with container.context.uow_factory() as uow:
            workspace = await uow.workspaces.get_by_slug(args.workspace.lower())
        if workspace is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1
        actor = await resolve_actor(
            container.context, user_id=UUID(args.actor), workspace_id=workspace.id
        )
        service = DatasheetService(container.context, container.orchestrator)
        if args.template_command == "list":
            for item in await service.list_templates(actor):
                active = "  (active)" if item["active"] else ""
                print(f"{item['key']:<40} {item['status']:<9} {item['title']}{active}")
            return 0
        definition = yaml.safe_load(Path(args.file).read_text(encoding="utf-8"))
        if not isinstance(definition, dict):
            print(f"{args.file} does not hold a template", file=sys.stderr)
            return 1
        template, created = await service.register_template(actor, definition)
        print(f"{'registered' if created else 'already registered'} {template['key']}")
        if args.approve:
            approved = await service.approve_template(
                actor, template_id=template["template_id"], version=template["version"]
            )
            print(f"approved {approved['key']}: extraction now uses it")
        return 0
    finally:
        for hook in container.shutdown:
            await hook()


def _folder_files(args: argparse.Namespace) -> Any:
    """`import-folder`'s files, read one at a time; ``None`` when there are none."""
    from lab_assistant.application.bulk_import import BulkFile

    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"{folder} is not a directory", file=sys.stderr)
        return None
    paths = sorted(path for path in folder.iterdir() if path.suffix.lower() == ".pdf")
    if not paths:
        print(f"no PDF files in {folder}", file=sys.stderr)
        return None
    return (
        BulkFile(filename=path.name, content=path.read_bytes(), media_type="application/pdf")
        for path in paths
    )


def _ledger_files(args: argparse.Namespace) -> Any:
    """`import-ledger`'s files, read one at a time; ``None`` when there are none."""
    from lab_assistant.adapters import pacq_ledger

    ledger = Path(args.ledger)
    if not ledger.is_file():
        print(f"{ledger} is not a file", file=sys.stderr)
        return None
    try:
        classes = pacq_ledger.classes_in(ledger)
        entries = pacq_ledger.read_ledger(
            ledger, root=Path(args.pacq_root) if args.pacq_root else None
        )
    except (pacq_ledger.NotALedger, pacq_ledger.FilesUnreadable) as exc:
        print(str(exc), file=sys.stderr)
        return None
    left = {
        name: count
        for name, count in sorted(classes.items())
        if name not in pacq_ledger.IMPORTED_CLASSES
    }
    print(
        f"{len(entries)} file(s) in {', '.join(sorted(pacq_ledger.IMPORTED_CLASSES))}"
        + (
            "; not read: " + ", ".join(f"{count} {name}" for name, count in left.items())
            if left
            else ""
        )
    )
    if not entries:
        return None
    return pacq_ledger.bulk_files(entries)


async def _acquisition(
    args: argparse.Namespace, settings: Settings, *, container: Any | None = None
) -> int:
    """`lab acquisition import-folder` and `import-ledger`: server-side bulk imports.

    The same service as the web drop, so a file imported here gets exactly the
    checks a file dropped in the browser does. Batches of the service's maximum
    size are sent in turn, so a large import is not one all-or-nothing request,
    and files are read only as their batch is filled. ``container`` is injectable
    so a test drives the same code an operator does.
    """
    from lab_assistant.application.bulk_import import MAX_FILES, BulkFile, BulkImportService
    from lab_assistant.application.context import resolve_actor

    if args.acquisition_command == "import-ledger":
        files = _ledger_files(args)
    else:
        files = _folder_files(args)
    if files is None:
        return 1
    owned = container is None
    if container is None:
        from lab_assistant_api.deps import build_container

        container = build_container(settings)
    try:
        async with container.context.uow_factory() as uow:
            workspace = await uow.workspaces.get_by_slug(args.workspace.lower())
        if workspace is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1
        actor = await resolve_actor(
            container.context, user_id=UUID(args.actor), workspace_id=workspace.id
        )
        service = BulkImportService(container.context, container.orchestrator)
        totals: dict[str, int] = {}

        def report(outcome: str, filename: str, plan_id: Any, detail: str | None) -> None:
            totals[outcome] = totals.get(outcome, 0) + 1
            print(
                f"{outcome:<9}  {filename}"
                + (f"  plan={plan_id}" if plan_id else "")
                + (f"  ({detail})" if detail else "")
            )

        batch: list[Any] = []

        async def send() -> None:
            for result in await service.run(
                actor,
                files=batch,
                access_basis=args.access_basis,
                attestation=args.attestation,
                dry_run=args.dry_run,
            ):
                report(result.outcome.value, result.filename, result.plan_id, result.detail)
            batch.clear()

        for item in files:
            if not isinstance(item, BulkFile):
                # Refused before matching: the ledger's file is missing or changed,
                # or there is nothing importable for it yet.
                report(item.outcome, item.filename, None, item.detail)
                continue
            batch.append(item)
            if len(batch) == MAX_FILES:
                await send()
        if batch:
            await send()
        print(json.dumps(totals, sort_keys=True))
        failed = totals.get("rejected", 0)
        return 1 if failed else 0
    finally:
        if owned:
            for hook in container.shutdown:
                await hook()


async def _release(args: argparse.Namespace, settings: Settings) -> int:
    from lab_assistant.application.context import resolve_actor
    from lab_assistant.application.releases import ReleaseService
    from lab_assistant_api.deps import build_container

    container = build_container(settings)
    try:
        async with container.context.uow_factory() as uow:
            workspace = await uow.workspaces.get_by_slug(args.workspace.lower())
        if workspace is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1

        if args.release_command == "list":
            async with container.context.uow_factory() as uow:
                releases = await every_release(uow, workspace.id)
                aliases = await uow.releases.list_aliases(workspace.id)
            for release in releases:
                print(
                    f"{release.id}  {release.name}@{release.semantic_version}  "
                    f"{release.status.value:<11}  manifest={release.manifest_sha256}"
                )
            for alias in aliases:
                print(f"alias {alias.alias} -> {alias.release_id}")
            return 0

        if args.release_command == "references":
            # Answers "may I delete this object" before a disk-pressure decision:
            # deleting bytes a published release cites breaks every citation into it.
            return await _release_references(container, workspace.id, digest=args.digest)

        actor = await resolve_actor(
            container.context, user_id=UUID(args.actor), workspace_id=workspace.id
        )
        service = ReleaseService(container.context)
        if args.release_command == "validate":
            report = await service.validate(actor, release_id=UUID(args.release_id))
            print(
                json.dumps(
                    {
                        "passed": report.passed,
                        "gates": report.gates,
                        "failures": list(report.failures),
                    },
                    indent=2,
                )
            )
            return 0 if report.passed else 1
        if args.release_command == "publish":
            alias = await service.publish(actor, release_id=UUID(args.release_id), alias=args.alias)
            print(f"alias {alias.alias} -> {alias.release_id}")
            return 0
        if args.release_command == "withdraw":
            release = await service.withdraw(actor, release_id=UUID(args.release_id))
            print(f"release {release.id} is now {release.status.value}")
            return 0
        if args.release_command == "retract-work":
            from lab_assistant.application.refresh import RefreshService

            plan = await RefreshService(container.context).record_retraction(
                actor, work_id=UUID(args.work_id), reason_code=args.reason
            )
            print(json.dumps(plan.as_dict(), indent=2, sort_keys=True, default=str))
            return 0
        alias = await service.rollback(actor, alias=args.alias)
        print(f"alias {alias.alias} rolled back to {alias.release_id}")
        return 0
    finally:
        for hook in container.shutdown:
            await hook()


async def _rights(args: argparse.Namespace, settings: Settings) -> int:
    """``lab rights reapply``: the current policy's replicate_content, on old decisions."""
    from lab_assistant.application.context import resolve_actor
    from lab_assistant.application.rights_reapply import RightsReapplyService
    from lab_assistant.domain.workspace import normalise_email
    from lab_assistant_api.deps import build_container

    container = build_container(settings)
    try:
        async with container.context.uow_factory() as uow:
            workspace = await uow.workspaces.get_by_slug(args.workspace.lower())
            if "@" in args.actor:
                user = await uow.users.get_by_email(normalise_email(args.actor))
                user_id = user.id if user else None
            else:
                user_id = UUID(args.actor)
        if workspace is None:
            print(f"workspace {args.workspace!r} not found", file=sys.stderr)
            return 1
        if user_id is None:
            print(f"no account for {args.actor!r}", file=sys.stderr)
            return 1
        actor = await resolve_actor(container.context, user_id=user_id, workspace_id=workspace.id)
        report = await RightsReapplyService(container.context).reapply(actor, apply=args.apply)
        print(json.dumps(report.as_dict(), indent=2))
        if report.widened and not args.apply:
            print(
                f"dry run: {report.widened} decision(s) would gain replicate_content; "
                "run again with --apply to write",
                file=sys.stderr,
            )
        elif report.widened:
            print(
                f"{report.widened} decision(s) now allow replicate_content. Mirrors get the "
                "text with the next `scripts/archive.sh publish` and sync.",
                file=sys.stderr,
            )
        return 0
    finally:
        for hook in container.shutdown:
            await hook()


async def _release_references(container: Any, workspace_id: UUID, *, digest: str) -> int:
    """Which releases cite a digest, and whether any of them is still served."""
    async with container.context.uow_factory() as uow:
        aliases = {
            alias.release_id: alias.alias
            for alias in await uow.releases.list_aliases(workspace_id)
            if alias.release_id is not None
        }
        citing: list[dict[str, Any]] = []
        for release in await every_release(uow, workspace_id):
            items = await uow.releases.list_items(workspace_id, release.id)
            works = [
                str(item.record.work_id) for item in items if item.record.rendition_digest == digest
            ]
            if works:
                citing.append(
                    {
                        "release_id": str(release.id),
                        "status": release.status.value,
                        "served_as": aliases.get(release.id),
                        "work_ids": sorted(works),
                    }
                )
        asset = await uow.assets.find_asset_by_digest(workspace_id, digest)

    safe = not any(
        entry["served_as"] is not None or entry["status"] in ("published", "superseded")
        for entry in citing
    )
    print(
        json.dumps(
            {
                "digest": digest,
                "asset_id": str(asset.id) if asset else None,
                "citing_releases": citing,
                "safe_to_delete": safe,
            },
            indent=2,
        )
    )
    # Non-zero when something still needs it: a script can gate a deletion on this.
    return 0 if safe else 1


def _package_validate(path: Path) -> int:
    """Validate an export package on disk, offline."""
    from lab_assistant.application.export import ExportPackage, validate_package
    from lab_assistant.contracts.release import ExportPackageManifest

    if not path.is_dir():
        print(f"{path} is not a directory", file=sys.stderr)
        return 1
    files = {
        str(item.relative_to(path)): item.read_bytes()
        for item in sorted(path.rglob("*"))
        if item.is_file()
    }
    manifest_path = "metadata/release.json"
    if manifest_path not in files:
        print(f"missing {manifest_path}", file=sys.stderr)
        return 1
    payload_digests: dict[str, str] = {}
    for line in files.get("manifest-sha256.txt", b"").decode().splitlines():
        digest, _, name = line.partition("  ")
        if name:
            payload_digests[name] = digest
    tag_digests: dict[str, str] = {}
    for line in files.get("tagmanifest-sha256.txt", b"").decode().splitlines():
        digest, _, name = line.partition("  ")
        if name:
            tag_digests[name] = digest
    release = json.loads(files[manifest_path])
    manifest = ExportPackageManifest(
        release_id=UUID(release["release_id"]),
        workspace_id=UUID(release.get("workspace_id", str(UUID(int=0)))),
        payload_digests=payload_digests,
        tag_digests=tag_digests,
    )
    valid, problems = validate_package(ExportPackage(files=files, manifest=manifest))
    if valid:
        print(f"package at {path} is valid ({len(payload_digests)} payload files)")
        return 0
    for problem in problems:
        print(f"  - {problem}", file=sys.stderr)
    return 1


async def _legacy(args: argparse.Namespace, settings: Settings) -> int:
    from lab_assistant.migration.legacy_import import LegacyImporter
    from lab_assistant_api.deps import build_container

    container = build_container(settings)
    try:
        importer = LegacyImporter(container.context)
        records = LegacyImporter.load_jsonl(args.inventory)
        if args.legacy_command == "re-acquisition-list":
            print(json.dumps(importer.re_acquisition_list(records), indent=2, sort_keys=True))
            return 0
        # `classify` runs without a workspace actor: it only reads and reports.
        from collections import Counter

        from lab_assistant.migration.legacy_import import classify_asset

        counts: Counter[str] = Counter()
        rows: list[dict[str, Any]] = []
        for record in records:
            asset_class, reason = classify_asset(record)
            counts[asset_class.value] += 1
            rows.append(
                {
                    "id": record.get("path") or record.get("id"),
                    "class": asset_class.value,
                    "reason": reason,
                }
            )
        print(json.dumps({"counts": dict(sorted(counts.items())), "rows": rows}, indent=2))
        return 0
    finally:
        for hook in container.shutdown:
            await hook()


async def _demo(args: argparse.Namespace) -> int:
    """Publish a small corpus and answer a question against it, in process.

    No network, no database, no model provider: in-memory adapters, a fixed clock,
    and the fake provider. It runs the same services the API runs, so what it
    proves is real — a citation minted here resolves through the same lineage code
    a deployment uses.
    """
    from lab_assistant.application.chat import ChatService
    from lab_assistant.contracts.policy import (
        Effect,
        PolicyAction,
        ResourceType,
        SubjectType,
    )
    from lab_assistant.domain.workspace import Role
    from lab_assistant.testing import build_harness, make_actor, publish_demo_corpus

    harness = build_harness()
    user = await harness.accounts.create_user(
        email="demo@lab.invalid", password="a-long-passphrase"
    )
    workspace, _ = await harness.accounts.create_workspace(
        slug="demo", display_name="Demo lab", owner_user_id=user.id
    )
    admin = make_actor(user_id=user.id, workspace_id=workspace.id, role=Role.ADMIN)
    grants = [
        await harness.accounts.grant(
            admin,
            subject_type=SubjectType.WORKSPACE,
            subject_id=workspace.id,
            resource_type=ResourceType.WORKSPACE,
            resource_id=workspace.id,
            action=action,
            effect=Effect.ALLOW,
            policy_basis="demo_open_corpus",
        )
        for action in (
            PolicyAction.QUERY,
            PolicyAction.VIEW_CONTENT,
            PolicyAction.INDEX,
            PolicyAction.DISPLAY_EXCERPT,
            PolicyAction.DISPLAY_FULL_CONTENT,
        )
    ]
    actor = make_actor(
        user_id=user.id, workspace_id=workspace.id, role=Role.ADMIN, grants=tuple(grants)
    )

    corpus = await publish_demo_corpus(harness, actor)
    chat = ChatService(harness.context)
    session = await chat.create_session(actor)
    outcome = await chat.ask(actor, session_id=session.id, question=args.question)

    citations = outcome.message.citations
    print(outcome.text)
    print()
    resolved = 0
    for citation in citations:
        evidence = await chat.resolve_citation(
            actor, message_id=outcome.message.id, handle=citation.handle
        )
        if not evidence.get("resolved"):
            print(f"  [{citation.handle}] unresolved: {evidence.get('reason')}")
            continue
        resolved += 1
        print(f"  [{citation.handle}] {_evidence_preview(evidence)}")
    print(
        json.dumps(
            {
                "workspace": workspace.slug,
                "release_id": str(corpus.release_id),
                "alias_current": str(corpus.served_release_id),
                "citations": len(citations),
                "citations_resolved": resolved,
                "unsupported_handles": list(outcome.unsupported_handles),
                "audit_events": len(harness.db.audit_events),
            },
            indent=2,
        )
    )
    # An answer nobody can trace is the failure this system exists to prevent, so
    # the demo fails rather than printing a citation-free wall of text.
    if citations and resolved == len(citations):
        return 0
    print("demo produced no resolvable citation", file=sys.stderr)
    return 1


def _evidence_preview(evidence: dict[str, Any], *, width: int = 110) -> str:
    """The first line of what a citation opened, span or node."""
    span = evidence.get("span")
    if isinstance(span, dict) and span.get("quote_preview"):
        text = str(span["quote_preview"])
    else:
        nodes = evidence.get("nodes") or []
        text = str(nodes[0].get("text", "")) if nodes else ""
    text = " ".join(text.split())
    return text[:width] + ("…" if len(text) > width else "")


if __name__ == "__main__":  # pragma: no cover - console entry point
    raise SystemExit(main())
