#!/usr/bin/env python3
"""Fetch and store a Moodle web-service token the easy way.

Two methods, picked automatically (or forced with --method):

  login  Send your username + password to <domain>/login/token.php and get the
         token back in one step. Only works on sites that allow plain Moodle
         login (i.e. NOT pure SSO / SAML / CAS).

  paste  Open one launch link, log in in your browser, then paste whatever the
         browser redirects you to (a moodlemobile://token=... URL, the raw
         token= value, or an already-decoded token). Works everywhere,
         including SSO sites like the Technion Moodle.

Either way the token is normalised and written into config.ini, then verified
against the Moodle API so you know it actually works.

Examples:
    python3 scripts/get_token.py              # interactive, auto-pick method
    python3 scripts/get_token.py --method paste
    python3 scripts/get_token.py --method login --username you@campus
    python3 scripts/get_token.py --token 'moodlemobile://token= abc...'  # non-interactive
"""

from __future__ import annotations

import argparse
import configparser
import getpass
import json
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
    except json.JSONDecodeError as exc:  # SSO sites often return an HTML page
        raise RuntimeError(
            "login/token.php did not return JSON. This site probably uses SSO; "
            "use --method paste instead."
        ) from exc
    if "token" in data:
        return data["token"]
    error = data.get("error") or data.get("errorcode") or "unknown error"
    raise RuntimeError(f"Moodle refused the login: {error}")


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


def method_login(domain: str, args: argparse.Namespace) -> str:
    username = args.username or input("Moodle username: ").strip()
    password = args.password or getpass.getpass("Moodle password (hidden): ")
    return fetch_token_via_login(domain, username, password)


def method_paste(domain: str, args: argparse.Namespace) -> str:
    if args.token:
        return normalise_token(args.token)
    print("\n1. Open this link in your browser and log in if asked:\n")
    print(f"   {site_root(domain)}{LAUNCH_PATH}\n")
    print("2. Moodle redirects to a 'moodlemobile://token=...' address.")
    print("   - If the browser asks to open an app, cancel it; the URL is in")
    print("     the address bar (or right-click the link -> Copy).")
    print("   - If you see a blank/blocked page, copy its URL from the bar.\n")
    pasted = input("3. Paste the whole moodlemobile:// URL (or the token) here:\n   ").strip()
    if not pasted:
        raise RuntimeError("Nothing pasted; aborting.")
    return normalise_token(pasted)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch and store a Moodle token.")
    parser.add_argument("--config", type=Path, default=Path("config.ini"))
    parser.add_argument(
        "--method",
        choices=["login", "paste", "auto"],
        default="auto",
        help="auto tries login first, then falls back to paste (default).",
    )
    parser.add_argument("--username", help="Moodle username (login method).")
    parser.add_argument("--password", help="Moodle password (login method; insecure on CLI).")
    parser.add_argument("--token", help="Pre-grabbed redirect URL or token (paste method).")
    parser.add_argument("--no-verify", action="store_true", help="Skip the API check.")
    args = parser.parse_args(argv)

    domain = read_domain(args.config)
    print(f"Moodle domain: {domain}")

    token: str | None = None
    if args.token:  # explicit paste input short-circuits everything
        token = normalise_token(args.token)
    elif args.method == "login":
        token = method_login(domain, args)
    elif args.method == "paste":
        token = method_paste(domain, args)
    else:  # auto
        try:
            print("Trying one-step login (works only on non-SSO sites)...")
            token = method_login(domain, args)
        except (RuntimeError, requests.RequestException) as exc:
            print(f"  -> login method unavailable: {exc}")
            print("Falling back to the paste method.")
            token = method_paste(domain, args)

    if not token:
        print("Could not obtain a token.", file=sys.stderr)
        return 1

    if not args.no_verify:
        try:
            info = verify_token(domain, token)
            who = info.get("fullname", "?")
            site = info.get("sitename", domain)
            print(f"\nToken works. Logged in as {who} on {site}.")
        except (RuntimeError, requests.RequestException) as exc:
            print(f"\nToken did NOT verify: {exc}", file=sys.stderr)
            print("Not writing config.ini. Double-check the pasted value.", file=sys.stderr)
            return 1

    write_config(args.config, domain, token)
    print(f"Saved token to {args.config}. You're ready: python3 scripts/moodle_query.py courses")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
