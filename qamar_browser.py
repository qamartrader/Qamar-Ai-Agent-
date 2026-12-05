"""Qamar browser ko agent ke baghair alag se kholne wala helper (pehli dafa login ke liye)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any
from urllib.parse import quote

import requests

from config_loader import load_config

_QAMAR_LINK = 9223
PROJECT_ROOT = Path(__file__).resolve().parent


def find_chrome_executable() -> str | None:
    """Windows aur Linux par installed Google Chrome executable dhoondhta hai."""
    candidates: list[Path] = []
    if os.name == "nt":
        for env_var in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData"):
            base = os.environ.get(env_var)
            if base:
                candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    else:
        candidates.extend(
            [
                Path("/opt/google/chrome/chrome"),
                Path("/usr/bin/google-chrome"),
                Path("/usr/bin/google-chrome-stable"),
                Path("/usr/bin/chromium"),
                Path("/usr/bin/chromium-browser"),
                Path("/snap/bin/chromium"),
            ]
        )

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    for cmd in (
        "google-chrome",
        "google-chrome-stable",
        "chrome",
        "chrome.exe",
        "chromium",
        "chromium-browser",
    ):
        found = shutil.which(cmd)
        if found:
            return found
    return None


def resolve_profile_dir(config: dict[str, Any]) -> Path:
    """Config ke mutabiq qamar-browser profile folder ka path banata hai."""
    raw = str(config.get("terminal", {}).get("browser_profile_dir", "qamar-browser"))
    p = Path(raw)
    if p.is_absolute():
        return p
    return PROJECT_ROOT / p


def is_qamar_browser_running() -> bool:
    """Check karta hai ke Qamar browser pehle se chal raha hai ya nahi."""
    try:
        resp = requests.get(f"http://127.0.0.1:{_QAMAR_LINK}/json/version", timeout=1.5)
        return resp.status_code == 200
    except Exception:
        return False


def open_tab_in_running_browser(url: str) -> bool:
    """Pehle se chal rahe Qamar browser mein Exness terminal ka naya tab kholta hai."""
    encoded = quote(url, safe=":/?&=#")
    endpoint = f"http://127.0.0.1:{_QAMAR_LINK}/json/new?{encoded}"
    for method in (requests.put, requests.get):
        try:
            resp = method(endpoint, timeout=3.0)
            if resp.status_code in (200, 201):
                return True
        except Exception:
            continue
    return False


def launch_qamar_browser(config_path: str | Path = PROJECT_ROOT / "config.yaml") -> int:
    """Qamar browser ko installed Chrome + qamar-browser profile ke saath kholta hai."""
    config = load_config(config_path)
    url = str(config["terminal"]["url"])
    profile_dir = resolve_profile_dir(config)
    profile_dir.mkdir(parents=True, exist_ok=True)

    if is_qamar_browser_running():
        if open_tab_in_running_browser(url):
            print("Qamar browser is already open - opened an Exness tab in the same window.")
            return 0
        print("Qamar browser is already running, but a new tab could not be opened.")
        return 1

    chrome_exe = find_chrome_executable()
    if not chrome_exe:
        print("Google Chrome not found - install Google Chrome first, then press START.")
        return 1

    args = [
        chrome_exe,
        f"--user-data-dir={profile_dir}",
        f"--remote-debugging-port={_QAMAR_LINK}",
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
        url,
    ]
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    launcher_hint = "run_agent.bat" if os.name == "nt" else "./run_agent.sh"
    print(f"Qamar browser opened ({profile_dir}).")
    print(f"Log into Exness inside Qamar browser, then close the browser or run {launcher_hint}.")
    return 0


def main() -> int:
    return launch_qamar_browser()


if __name__ == "__main__":
    sys.exit(main())
