import argparse
import json
import os
import sys
from pathlib import Path
from uuid import UUID

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
POLL_URL = "http://127.0.0.1:5000/api/internal/application-polls"
TOKEN_NAME = "ESI_APPLICATION_BOT_TOKEN"
LIST_FIELDS = ("id", "type", "title", "discord_id", "username", "submitted_at", "delivery_status")


def application_id(value):
    try:
        return str(UUID(value))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an application UUID") from exc


def snowflake(value):
    if not value.isascii() or not value.isdigit() or int(value) <= 0:
        raise argparse.ArgumentTypeError("must be a positive Discord ID")
    return value


def get_token():
    load_dotenv(ROOT / ".env")
    load_dotenv(ROOT / ".env.local", override=True)
    return (os.environ.get(TOKEN_NAME) or "").strip()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Recover manually verified unlinked application polls.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List pending applications without a linked poll.")

    link = commands.add_parser("link", help="Link a manually verified Discord poll.")
    link.add_argument("application_id", type=application_id)
    link.add_argument("channel_id", type=snowflake)
    link.add_argument("poll_message_id", type=snowflake)
    link.add_argument("--verified", action="store_true", required=True,
                      help="Confirm this poll belongs to this application.")

    clear = commands.add_parser("clear", help="Remove a manually verified unlinked pending application.")
    clear.add_argument("application_id", type=application_id)
    clear.add_argument("--verified", action="store_true", required=True,
                       help="Confirm the application can safely be removed.")
    args = parser.parse_args(argv)

    try:
        token = get_token()
    except OSError:
        print("error: could not read the website environment files", file=sys.stderr)
        return 1
    if not token:
        print(f"error: {TOKEN_NAME} is not configured", file=sys.stderr)
        return 1

    method = "GET" if args.command == "list" else "POST"
    url = f"{POLL_URL}/unlinked"
    payload = None
    if args.command == "link":
        url = f"{POLL_URL}/{args.application_id}/link"
        payload = {"channel_id": args.channel_id, "poll_message_id": args.poll_message_id}
    elif args.command == "clear":
        url = f"{POLL_URL}/{args.application_id}/clear-unlinked"
        payload = {"confirm": True}

    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.request(
                method, url, json=payload, headers={"X-ESI-Application-Token": token},
                timeout=15, allow_redirects=False,
            )
        if response.status_code != 200:
            print(f"error: website returned HTTP {response.status_code}; check the website logs", file=sys.stderr)
            return 1
        result = response.json()
    except requests.RequestException as exc:
        print(f"error: website request failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    except ValueError:
        print("error: website returned invalid JSON", file=sys.stderr)
        return 1

    if not isinstance(result, dict):
        print("error: website returned an invalid response", file=sys.stderr)
        return 1
    if args.command == "list":
        applications = result.get("applications")
        if not isinstance(applications, list) or any(not isinstance(item, dict) for item in applications):
            print("error: website returned an invalid applications list", file=sys.stderr)
            return 1
        output = [{key: item.get(key) for key in LIST_FIELDS} for item in applications]
        print(json.dumps(output, indent=2, ensure_ascii=False).replace(token, "[redacted]"))
        return 0

    key = "linked" if args.command == "link" else "removed"
    if result.get("ok") is not True or not isinstance(result.get(key), bool):
        print("error: website returned an invalid response", file=sys.stderr)
        return 1
    if not result[key]:
        print("No eligible unlinked application was changed; list the applications again.", file=sys.stderr)
        return 1
    print("Application poll linked." if args.command == "link" else "Unlinked application removed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
