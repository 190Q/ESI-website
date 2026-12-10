import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from shop import api_keys


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _open_secret_file(path):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if os.name == "nt":
            result = subprocess.run(
                ["whoami", "/user", "/fo", "csv", "/nh"],
                check=True, capture_output=True, text=True,
            )
            row = next(csv.reader(result.stdout.splitlines()))
            sid = row[1]
            if not re.fullmatch(r"S-1-(?:\d+-)*\d+", sid):
                raise ValueError("Could not determine the current Windows user SID")
            subprocess.run(
                ["icacls", path, "/inheritance:r", "/grant:r", f"*{sid}:(F)"],
                check=True, capture_output=True,
            )
        else:
            os.fchmod(fd, 0o600)
        return fd
    except Exception:
        os.close(fd)
        os.unlink(path)
        raise


def _create(args):
    fd = _open_secret_file(args.output)
    key_id = None
    try:
        key_id, token = api_keys.create_key(
            args.discord_id, args.label, int(time.time()) + args.days * 86400, args.rate,
        )
        with os.fdopen(fd, "w", encoding="ascii") as out:
            fd = None
            out.write(token + "\n")
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        if fd is not None:
            os.close(fd)
        if key_id:
            api_keys.update_key(key_id, revoke=True)
        os.unlink(args.output)
        raise
    print(f"Created key {key_id}. Secret saved to {args.output}; it cannot be shown again.")


def _list():
    result = api_keys.list_keys()
    now = int(time.time())
    for row in result["keys"]:
        if row["revoked_at"] is not None:
            row["status"] = "revoked"
        elif row["expires_at"] <= now:
            row["status"] = "expired"
        elif row["suspended_until"] is not None and row["suspended_until"] > now:
            row["status"] = "suspended"
        else:
            row["status"] = "active"
        for field in ("created_at", "expires_at", "suspended_until", "revoked_at", "last_used_at"):
            if row[field] is not None:
                row[field] = datetime.fromtimestamp(row[field], timezone.utc).isoformat()
    print(json.dumps(result, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Manage manually issued shop API keys.")
    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser("create", help="Issue a key to a Discord ID.")
    create.add_argument("discord_id")
    create.add_argument("--output", required=True, help="New private file for the one-time secret.")
    create.add_argument("--label", default="")
    create.add_argument("--days", type=positive, default=365, help="Key lifetime in days (default: 365).")
    create.add_argument("--rate", type=positive, help="Requests per minute for this key.")

    commands.add_parser("list", help="List key metadata and limits, never secrets.")
    revoke = commands.add_parser("revoke", help="Permanently revoke a key.")
    revoke.add_argument("key_id")
    remove = commands.add_parser("remove", help="Permanently delete a key and its metadata.")
    remove.add_argument("key_id")
    suspend = commands.add_parser("suspend", help="Temporarily suspend a key.")
    suspend.add_argument("key_id")
    suspend.add_argument("--minutes", type=positive, required=True)
    resume = commands.add_parser("resume", help="End a key suspension.")
    resume.add_argument("key_id")
    expiry = commands.add_parser("expiry", help="Set a new expiry from now.")
    expiry.add_argument("key_id")
    expiry.add_argument("--days", type=positive, required=True)
    limit = commands.add_parser("limit", help="Set or clear a key-specific rate.")
    limit.add_argument("key_id")
    rate = limit.add_mutually_exclusive_group(required=True)
    rate.add_argument("--rate", type=positive)
    rate.add_argument("--default", action="store_true")
    limits = commands.add_parser("limits", help="Set default and global requests per minute.")
    limits.add_argument("--default-rate", type=positive)
    limits.add_argument("--global-rate", type=positive)
    args = parser.parse_args()

    try:
        if args.command == "create":
            _create(args)
        elif args.command == "list":
            _list()
        elif args.command == "remove":
            if not api_keys.delete_key(args.key_id):
                parser.error("Key not found")
            print(f"Removed key {args.key_id}.")
        elif args.command == "limits":
            api_keys.set_limits(default_rate=args.default_rate, global_rate=args.global_rate)
            print("Updated API key limits.")
        else:
            options = {
                "revoke": {"revoke": True},
                "suspend": {"suspended_until": int(time.time()) + getattr(args, "minutes", 0) * 60},
                "resume": {"suspended_until": None},
                "expiry": {"expires_at": int(time.time()) + getattr(args, "days", 0) * 86400},
                "limit": {"rate_limit": getattr(args, "rate", None)},
            }
            if not api_keys.update_key(args.key_id, **options[args.command]):
                parser.error("Key not found or already revoked")
            print(f"Updated key {args.key_id}.")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"error: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
