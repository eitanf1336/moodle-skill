#!/usr/bin/env python3
"""Get a Moodle web-service token and save it to config.ini.

Default (browser): opens a Chrome window, you log in normally — university SSO
included — and the token is captured from Moodle's post-login redirect, then
verified and written to config.ini. The window closes itself. Nothing to copy.

Other methods:
    --method login   type a Moodle username + password (only works where the
                     site issues tokens from a password, i.e. not pure SSO)
    --method paste   open a page, copy the token, paste it here
    --token VALUE    save a token you already have

Examples:
    python3 scripts/get_token.py                        # open Chrome and log in
    python3 scripts/get_token.py --method login          # username + password
    python3 scripts/get_token.py --token 'PASTED_TOKEN'  # save a known token
"""

from __future__ import annotations

import argparse
import configparser
import getpass
import json
import os
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

import requests

# Reuse the parsing/url helpers the CLI already ships with.
from moodle_cli import build_base_url, extract_middle_triple_token

DEFAULT_DOMAIN = "moodle25.technion.ac.il"
SERVICE = "moodle_mobile_app"
LAUNCH_PATH = (
    "/admin/tool/mobile/launch.php"
    "?service=moodle_mobile_app&passport=12345&urlscheme=moodlemobile"
)
MANAGE_TOKEN_PATH = "/user/managetoken.php"


class InvalidLogin(Exception):
    """Username/password was wrong — worth letting the user retry."""


class LoginUnavailable(Exception):
    """The site won't issue tokens from a password — use the paste method."""


def read_domain(config_path: Path) -> str:
    parser = configparser.ConfigParser()
    if config_path.exists():
        parser.read(config_path, encoding="utf-8")
        if parser.has_section("moodle"):
            return parser["moodle"].get("domain", DEFAULT_DOMAIN) or DEFAULT_DOMAIN
    return DEFAULT_DOMAIN


def site_root(domain: str) -> str:
    value = domain.strip().rstrip("/")
    if value.startswith("http://") or value.startswith("https://"):
        return value
    return f"https://{value}"


def normalise_token(raw: str) -> str:
    """Turn anything the user pasted into a usable web-service token.

    Accepts a full ``moodlemobile://token=...`` URL, a bare ``token=...``
    fragment, a base64 ``signature:::token:::privatetoken`` blob, or a plain
    token. Returns the real wstoken (the middle triple segment when present).
    """
    value = raw.strip().strip('"').strip("'")
    if "token=" in value:
        value = value.split("token=", 1)[1]
    # A pasted URL may be percent-encoded and/or have trailing params.
    value = value.split("&", 1)[0].split("#", 1)[0]
    value = urllib.parse.unquote(value).strip()
    return extract_middle_triple_token(value) or value


def fetch_token_via_login(domain: str, username: str, password: str) -> str:
    """One-step token grab via login/token.php. Raises on failure."""
    url = f"{site_root(domain)}/login/token.php"
    resp = requests.get(
        url,
        params={"username": username, "password": password, "service": SERVICE},
        timeout=30,
    )
    resp.raise_for_status()
    try:
        data = resp.json()
    except json.JSONDecodeError as exc:  # SSO sites may return an HTML page
        raise LoginUnavailable(
            "login/token.php did not return JSON — this site needs the "
            "browser method (run with --method paste)."
        ) from exc
    if "token" in data:
        return data["token"]
    code = (data.get("errorcode") or "").lower()
    message = data.get("error") or code or "unknown error"
    if code == "invalidlogin":
        raise InvalidLogin(message)
    # Anything else (disabled web services, disabled password auth, etc.)
    # means the password path can't work here.
    raise LoginUnavailable(message)


def verify_token(domain: str, token: str) -> dict:
    """Call core_webservice_get_site_info; return it or raise."""
    url = build_base_url(domain)
    resp = requests.get(
        url,
        params={
            "wstoken": token,
            "wsfunction": "core_webservice_get_site_info",
            "moodlewsrestformat": "json",
        },
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict) and data.get("exception"):
        raise RuntimeError(data.get("message", "token rejected by Moodle"))
    return data


def write_config(config_path: Path, domain: str, token: str) -> None:
    parser = configparser.ConfigParser()
    if config_path.exists():
        parser.read(config_path, encoding="utf-8")
    if not parser.has_section("moodle"):
        parser.add_section("moodle")
    parser["moodle"]["token"] = token
    parser["moodle"].setdefault("domain", domain)
    with config_path.open("w", encoding="utf-8") as handle:
        parser.write(handle)


def prompt_password(prompt: str = "Moodle password: ") -> str:
    """Read a password, echoing a '*' for each character typed.

    Falls back to getpass (no echo) when stdin is not an interactive tty.
    """
    if not sys.stdin.isatty():
        return getpass.getpass(prompt)
    import termios
    import tty

    sys.stdout.write(prompt)
    sys.stdout.flush()
    fd = sys.stdin.fileno()
    old_attrs = termios.tcgetattr(fd)
    chars: list[bytes] = []
    try:
        tty.setraw(fd)
        while True:
            ch = os.read(fd, 1)  # fd-level read: no text buffering
            if not ch or ch in (b"\r", b"\n"):
                break
            if ch == b"\x03":  # Ctrl-C
                raise KeyboardInterrupt
            if ch == b"\x04":  # Ctrl-D on empty line = EOF
                if not chars:
                    raise EOFError
                continue
            if ch in (b"\x7f", b"\b"):  # backspace / delete
                if chars:
                    chars.pop()
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
                continue
            if ch < b" ":  # ignore other control chars
                continue
            chars.append(ch)
            sys.stdout.write("*")
            sys.stdout.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
        sys.stdout.write("\n")
        sys.stdout.flush()
    return b"".join(chars).decode("utf-8", "ignore")


def method_login(domain: str, args: argparse.Namespace) -> str:
    """Ask for username + password and get a token. Retries a wrong password."""
    print("Enter your Moodle login (the same one you use on the website).\n")
    for attempt in range(3):
        username = args.username or input("Moodle username: ").strip()
        password = args.password or prompt_password("Moodle password: ")
        try:
            return fetch_token_via_login(domain, username, password)
        except InvalidLogin:
            args.username = args.password = None  # re-ask both next time
            left = 2 - attempt
            if left:
                print(f"Wrong username or password. Try again ({left} left).\n")
            else:
                print("Wrong username or password.")
    raise RuntimeError("Could not log in after 3 tries.")


def method_paste(domain: str, args: argparse.Namespace) -> str:
    """Browser path: user logs in, copies the token, pastes it here."""
    if args.token:
        return normalise_token(args.token)
    print("\nBrowser method:\n")
    print("1. Open this page in your browser and log in normally:\n")
    print(f"     {site_root(domain)}{MANAGE_TOKEN_PATH}\n")
    print('2. Find the "Moodle mobile web service" row and copy its token')
    print("   (a long string of letters and numbers).\n")
    pasted = input("3. Paste the token here: ").strip()
    if not pasted:
        raise RuntimeError("Nothing pasted; aborting.")
    return normalise_token(pasted)


def _can_import(module: str) -> bool:
    import importlib.util

    return importlib.util.find_spec(module) is not None


def method_browser(domain: str, args: argparse.Namespace) -> str:
    """Open Chrome, let the user log in, and capture the token from the redirect.

    Playwright isn't in system Python, so we run the capture script through uv
    (which pulls Playwright on demand and drives the installed Chrome).
    """
    here = Path(__file__).resolve().parent
    script = here / "browser_login.py"
    if _can_import("playwright"):
        runner = [sys.executable]
    elif shutil.which("uv"):
        runner = ["uv", "run", "--with", "playwright", "--with", "requests", "python3"]
    else:
        raise LoginUnavailable(
            "browser login needs Playwright. Install uv (https://astral.sh/uv) "
            "or run with --method login / --method paste."
        )
    cmd = [*runner, str(script), "--domain", domain, "--timeout", str(args.timeout)]
    # Let the child's stderr (instructions) reach the user; capture only stdout.
    proc = subprocess.run(cmd, cwd=here, stdout=subprocess.PIPE, text=True)
    for line in proc.stdout.splitlines():
        if line.startswith("TOKEN="):
            return line[len("TOKEN="):].strip()
    raise RuntimeError("browser login did not return a token.")


def check_connection(config_path: Path, domain: str) -> int:
    """Report whether the saved token works. 0 = connected, 1 = not.

    Used by `moodle-skill status` so a tool/assistant can tell, before running
    a query, whether it needs to run `moodle-skill login` first.
    """
    from moodle_cli import load_config

    token = load_config(config_path).token
    if not token:
        print("Not connected: no token yet. Run: moodle-skill login")
        return 1
    try:
        info = verify_token(domain, token)
    except (RuntimeError, requests.RequestException) as exc:
        print(f"Not connected: token rejected ({exc}). Run: moodle-skill login")
        return 1
    print(f"Connected as {info.get('fullname', '?')} on {info.get('sitename', domain)}.")
    return 0


def obtain_token(domain: str, args: argparse.Namespace) -> str:
    if args.token:  # user already has a token/URL — just save it
        return normalise_token(args.token)
    if args.method == "browser":
        return method_browser(domain, args)
    if args.method == "paste":
        return method_paste(domain, args)
    # method == "login": username + password
    return method_login(domain, args)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Get a Moodle web-service token and save it to config.ini."
    )
    parser.add_argument("--config", type=Path, default=Path("config.ini"))
    parser.add_argument(
        "--method",
        choices=["browser", "login", "paste"],
        default="browser",
        help="browser = open Chrome, log in, auto-capture (default). "
        "login = username/password. paste = copy a token in by hand.",
    )
    parser.add_argument("--username", help="Moodle username (login method).")
    parser.add_argument("--password", help="Moodle password (login method; insecure on CLI).")
    parser.add_argument("--token", help="Save a token you already have, no prompts.")
    parser.add_argument("--timeout", type=float, default=240.0,
                        help="Seconds to wait for browser login (default 240).")
    parser.add_argument("--no-verify", action="store_true", help="Skip the API check.")
    parser.add_argument("--check", action="store_true",
                        help="Only report whether the saved token works; don't log in.")
    parser.add_argument("--force", action="store_true",
                        help="Log in again even if the saved token still works.")
    args = parser.parse_args(argv)

    domain = read_domain(args.config)

    if args.check:
        return check_connection(args.config, domain)

    # Don't make the user log in if the saved token already works.
    if not args.token and not args.force:
        from moodle_cli import load_config

        existing = load_config(args.config).token
        if existing:
            try:
                info = verify_token(domain, existing)
                print(f"Already connected as {info.get('fullname', '?')} on "
                      f"{info.get('sitename', domain)}.")
                print("Your saved token still works — no need to log in. "
                      "Use 'moodle-skill login --force' to get a new one.")
                return 0
            except (RuntimeError, requests.RequestException):
                pass  # no/expired token: fall through and log in

    print(f"Moodle: {domain}\n")

    try:
        token = obtain_token(domain, args)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        return 1
    except (RuntimeError, requests.RequestException) as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1

    if not token:
        print("Could not get a token.", file=sys.stderr)
        return 1

    if not args.no_verify:
        try:
            info = verify_token(domain, token)
            print(f"\nWorks — logged in as {info.get('fullname', '?')} "
                  f"on {info.get('sitename', domain)}.")
        except (RuntimeError, requests.RequestException) as exc:
            print(f"\nThat token did not work: {exc}", file=sys.stderr)
            print("config.ini was not changed.", file=sys.stderr)
            return 1

    write_config(args.config, domain, token)
    print(f"Saved to {args.config}. Try it: moodle-skill courses")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
