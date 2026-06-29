#!/usr/bin/env python3
"""Open a real Chrome window, let the user log in (SSO included), capture the
Moodle mobile token from the post-login redirect, then close the browser.

The token is printed to stdout as a single line ``TOKEN=<token>``. Everything
the human should read goes to stderr, so the parent process can capture just
the token.

Run it through uv so Playwright is available without polluting system Python:

    uv run --with playwright --with requests python3 scripts/browser_login.py
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from get_token import LAUNCH_PATH, DEFAULT_DOMAIN, normalise_token, site_root


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def capture_token(domain: str, timeout: float = 240.0) -> str:
    """Drive Chrome through the mobile-launch flow and return the wstoken."""
    from playwright.sync_api import sync_playwright

    site = site_root(domain)
    launch_url = f"{site}{LAUNCH_PATH}"
    captured: dict[str, str] = {}

    def consider(url: str | None) -> None:
        if url and url.startswith("moodlemobile://") and "url" not in captured:
            captured["url"] = url

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome", headless=False)
        except Exception as exc:  # chrome missing / can't open a display
            raise RuntimeError(f"could not launch Chrome: {exc}") from exc

        context = browser.new_context()
        # The redirect target uses a custom scheme; catch it from every angle.
        context.on("request", lambda r: consider(r.url))
        context.on("requestfailed", lambda r: consider(r.url))
        page = context.new_page()
        page.on("framenavigated", lambda f: consider(f.url))

        log("")
        log("A Chrome window just opened. Log in to Moodle there as usual")
        log("(university SSO is fine). I'll grab the token and close it for you.")
        log("")

        try:
            page.goto(launch_url, wait_until="domcontentloaded", timeout=60_000)
        except Exception:
            pass  # bounces to SSO, or fails on the moodlemobile:// hop — both ok

        deadline = time.time() + timeout
        while "url" not in captured and time.time() < deadline:
            # Polling fallback: ask launch.php with the window's own cookies.
            # Once the user is logged in it answers with a moodlemobile:// redirect.
            try:
                resp = context.request.get(launch_url, max_redirects=0)
                location = resp.headers.get("location", "")
                if location.startswith("moodlemobile://"):
                    captured["url"] = location
                    break
            except Exception:
                pass
            try:
                if not context.pages:  # user closed the window
                    break
                page.wait_for_timeout(1000)
            except Exception:
                break

        try:
            browser.close()
        except Exception:
            pass

    if "url" not in captured:
        raise RuntimeError(
            "did not capture a token (timed out, or the window was closed "
            "before login finished)"
        )
    token = normalise_token(captured["url"])
    if not token:
        raise RuntimeError("captured the redirect but could not read the token")
    return token


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture a Moodle token via Chrome.")
    parser.add_argument("--domain", default=DEFAULT_DOMAIN)
    parser.add_argument("--timeout", type=float, default=240.0)
    args = parser.parse_args()
    try:
        token = capture_token(args.domain, args.timeout)
    except Exception as exc:
        log(f"browser login failed: {exc}")
        return 1
    print(f"TOKEN={token}")  # only line on stdout
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
