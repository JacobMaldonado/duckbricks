"""Command-line restore: ``python -m app.restore_backup [BACKUP_ID | --latest]``."""

from __future__ import annotations

import argparse
import sys

from app.services.default_jobs.backup_store import BackupStore
from app.services.default_jobs.restore_service import RestoreService


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.restore_backup",
        description="Restore DuckBricks databases. Without arguments, lists the stored backups.",
    )
    parser.add_argument("backup_id", nargs="?", help="backup to restore, as shown in the list")
    parser.add_argument("--latest", action="store_true", help="restore the newest backup")
    parser.add_argument(
        "--replace",
        action="store_true",
        help="allow replacing databases that hold data; the current ones are renamed, not deleted",
    )
    options = parser.parse_args(arguments)

    try:
        store = BackupStore.from_configuration()
        points = store.list_restore_points()
        if not options.backup_id and not options.latest:
            print(f"Backups in {store.location}/:")
            for point in points:
                size = point.size_bytes / 1024 / 1024
                print(f"  {point.backup_id}  {size:.1f} MB  {', '.join(point.databases)}")
            if not points:
                print("  none")
            return 0
        if options.latest and not options.backup_id:
            if not points:
                raise ValueError(f"No backups found in {store.location}/.")
            backup_id = points[0].backup_id
        else:
            backup_id = options.backup_id
        RestoreService(store).restore(backup_id, replace=options.replace)
    except Exception as exc:
        print(f"Restore failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
