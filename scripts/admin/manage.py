"""Interactive operator bootstrap; passwords never enter command arguments or logs."""

import argparse
import getpass
import os
import re
import sys
import tempfile
import warnings
from pathlib import Path
from urllib.parse import urlsplit

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))


def update_env(path: Path, updates: dict[str, str]) -> None:
    content = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    lines = content.splitlines()
    for key, value in updates.items():
        replacement = f'{key}="{value}"'
        matches = [
            i for i, line in enumerate(lines) if re.match(rf"^\s*{key}\s*=", line)
        ]
        if matches:
            lines[matches[0]] = replacement
            for index in reversed(matches[1:]):
                del lines[index]
        else:
            lines.append(replacement)
    handle, temporary = tempfile.mkstemp(prefix=".admin-config-", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as output:
            output.write("\n".join(lines) + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", default="operator")
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--origin", default="")
    parser.add_argument("--disable", action="store_true")
    args = parser.parse_args()
    env_file = repo / ".env"
    if not env_file.exists():
        parser.error("Run Setup.ps1 first. No existing configuration was changed.")
    if args.disable:
        update_env(env_file, {"ADMIN_ENABLED": "false"})
        print("Admin disabled in configuration. Restart the application to apply.")
        return 0
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{3,64}", args.username):
        parser.error(
            "Username must contain 3–64 letters, digits, dot, underscore or hyphen."
        )
    if args.local:
        origins = "http://localhost:5174,http://127.0.0.1:5174"
        if args.origin:
            parser.error(
                "Use --local alone for loopback, or --origin for HTTPS hosting."
            )
    else:
        if not re.fullmatch(r"https://[A-Za-z0-9.\[\]:-]+/?", args.origin):
            parser.error(
                "Origin must be a single HTTPS origin without quotes or whitespace."
            )
        parsed = urlsplit(args.origin)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or parsed.username
            or parsed.password
        ):
            parser.error(
                "Supply an explicit HTTPS --origin, or --local for this machine only."
            )
        origins = args.origin.rstrip("/")
    if not sys.stdin.isatty():
        parser.error("Run interactively in a terminal; do not pipe passwords.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass(
                "New admin password (14–256 characters; not an SSI key): "
            )
            repeated = getpass.getpass("Repeat password: ")
    except getpass.GetPassWarning:
        print(
            "Secure password input unavailable. Configuration unchanged.",
            file=sys.stderr,
        )
        return 1
    if password != repeated:
        print("Passwords did not match. Configuration unchanged.", file=sys.stderr)
        return 1
    from app.core.admin_security import hash_password

    try:
        encoded = hash_password(password)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    password = ""
    update_env(
        env_file,
        {
            "ADMIN_ENABLED": "true",
            "ADMIN_USERNAME": args.username,
            "ADMIN_PASSWORD_HASH": encoded,
            "ADMIN_COOKIE_SECURE": "false" if args.local else "true",
            "ADMIN_ORIGINS": origins,
            "ADMIN_ALLOWED_HOSTS": "localhost,127.0.0.1"
            if args.local
            else parsed.hostname,
        },
    )
    print("Admin configured. Password and hash were not printed.")
    print(
        "Restart with Stop-Admin.ps1 then Start-Admin.ps1. Open http://127.0.0.1:5174 and sign in."
    )
    print("Previous sessions will be rejected after restart when credentials change.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
