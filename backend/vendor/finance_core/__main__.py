"""Command line entry point: ``python -m finance_core <command>``."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from . import db, migrate

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_PRODUCTION_REFUSED = 2
EXIT_FAILED = 3
EXIT_REPORT_FAILED = 4

REPORT_FAILURE_STATUSES = {
    migrate.REPORT_STATUS_COMMITTED_FAILED,
    migrate.REPORT_STATUS_RESTORED_FAILED,
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m finance_core",
        description="finance-core maintenance commands (copies only; production is refused)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    migrate_parser = sub.add_parser("migrate", help="apply the v1 -> v2 structural migration")
    migrate_parser.add_argument("--db", required=True, help="path to a database copy")
    migrate_parser.add_argument("--to", type=int, default=2, help="target schema version (2)")
    migrate_parser.add_argument("--dry-run", action="store_true", help="run everything, then roll back")
    migrate_parser.add_argument("--report", help="write the JSON report to this path (0600)")
    migrate_parser.add_argument("--backup-dir", help="directory for the pre-migration backup")

    restore_parser = sub.add_parser("restore", help="restore a copy from a migration backup")
    restore_parser.add_argument("--backup", required=True, help="backup file")
    restore_parser.add_argument("--db", required=True, help="database copy to overwrite")
    restore_parser.add_argument("--report", help="write the JSON report to this path (0600)")
    return parser


def _summary(report: dict) -> dict:
    checks = report.get("checks") or {}
    backup = report.get("backup")
    backup_path = backup.get("path") if isinstance(backup, dict) else backup
    backup_hash = backup.get("sha256") if isinstance(backup, dict) else report.get("backup_sha256")
    rehearsal = report.get("rehearsal") or {}
    return {
        "status": report.get("status"),
        "dry_run": report.get("dry_run"),
        "rehearsal_only": report.get("rehearsal_only"),
        "target_unchanged": report.get("target_unchanged"),
        "target_db": report.get("target_db"),
        "schema_version_before": report.get("schema_version_before"),
        "schema_version_after": report.get("schema_version_after"),
        "rehearsal_schema_version_after": report.get("rehearsal_schema_version_after"),
        "file_sha256_before": report.get("file_sha256_before"),
        "file_sha256_after": report.get("file_sha256_after"),
        "file_sha256_unchanged": report.get("file_sha256_unchanged"),
        "backup": backup_path,
        "backup_sha256": backup_hash,
        "schema_version": report.get("schema_version"),
        "all_digests_equal": report.get("all_digests_equal"),
        "tables": len(report.get("tables") or []),
        "all_original_columns_identical": checks.get("all_original_columns_identical"),
        "integrity_check": checks.get("integrity_check", report.get("integrity_check")),
        "foreign_key_violations": checks.get("foreign_key_violations", report.get("foreign_key_violations")),
        "amount_minor_exceptions": (checks.get("amount_minor") or {}).get("exceptions"),
        "conservation_all_match": (checks.get("conservation") or {}).get("all_match"),
        "cleanup_error": rehearsal.get("cleanup_error"),
        "leftovers": rehearsal.get("leftovers") or [],
        "sidecar_cleanup": report.get("sidecar_cleanup"),
        "production_updated": report.get("production_updated"),
        "report": report.get("report_path"),
        "report_written": report.get("report_written", True),
        "report_error": report.get("report_error"),
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "migrate":
            environment = db.preflight_write_environment(
                args.db, args.backup_dir, args.report
            )
            report = migrate.migrate_database(
                args.db,
                to=args.to,
                dry_run=args.dry_run,
                report_path=args.report,
                backup_dir=args.backup_dir,
                environment=environment,
            )
        elif args.command == "restore":
            environment = db.preflight_write_environment(
                args.backup, args.db, args.report
            )
            report = migrate.restore_database(
                args.backup, args.db, report_path=args.report, environment=environment
            )
        else:  # pragma: no cover - argparse enforces the choices
            raise SystemExit(EXIT_USAGE)
    except db.ProductionPathRefused as exc:
        print(json.dumps({"status": "refused", "error": exc.code, "message": str(exc)}, ensure_ascii=False))
        return EXIT_PRODUCTION_REFUSED
    except (db.DatabaseOpenError, OSError) as exc:
        print(json.dumps({"status": "failed", "error": getattr(exc, "code", "IO_ERROR"), "message": str(exc)}, ensure_ascii=False))
        return EXIT_FAILED
    except migrate.MigrationError as exc:
        print(
            json.dumps(
                {"status": "failed", "error": exc.code, "step": exc.step, "message": str(exc)},
                ensure_ascii=False,
            )
        )
        return EXIT_FAILED
    if args.report and report.get("report_written", True):
        report["report_path"] = str(args.report)
    print(json.dumps(_summary(report), ensure_ascii=False))
    if report.get("status") in REPORT_FAILURE_STATUSES:
        # The data changed but the report could not be written: a dedicated
        # non-zero exit code, never the generic failure that implies no change.
        return EXIT_REPORT_FAILED
    if report.get("status") == migrate.REPORT_STATUS_DRY_RUN_FAILED:
        # A dry run never changed the target; its report failure is a plain
        # exit 3, explicitly distinct from exit 4 (data changed).
        return EXIT_FAILED
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
