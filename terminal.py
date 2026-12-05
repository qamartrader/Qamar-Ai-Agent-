"""Exness Web Terminal ke liye Playwright driver (Qamar browser + smart detection)."""

from __future__ import annotations

from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, TypeVar

from playwright.sync_api import Browser, BrowserContext, Locator, Page, Playwright, sync_playwright

_T = TypeVar("_T")

_QAMAR_LINK = 9223
LOCATE_TIMEOUT_MS = 3000
LOCATE_RETRIES = 3
LOCATE_RETRY_WAIT_S = 2
PROJECT_ROOT = Path(__file__).resolve().parent

STEALTH_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
if (!window.chrome) { window.chrome = {}; }
if (!window.chrome.runtime) { window.chrome.runtime = {}; }
"""


class TerminalError(Exception):
    """Browser ya Exness terminal ke masle par exception."""


class ControlNotFoundError(TerminalError):
    """Jab koi zaroori button ya input field na pehchana jaye."""


_BIDI_CHARS_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def _strip_bidi(text: str) -> str:
    return _BIDI_CHARS_RE.sub("", text)


def _parse_number(text: str | None) -> float | None:
    """Text mein se comma hata kar pehla number nikalta hai; na mile to None."""
    if not text:
        return None
    cleaned = re.sub(r"(?<=\d),(?=\d)", "", _strip_bidi(str(text)))
    match = re.search(r"[-+]?\d+(?:\.\d+)?", cleaned)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _parse_all_numbers(text: str | None) -> list[float]:
    """Text mein maujood tamam numbers ki list wapas karta hai."""
    if not text:
        return []
    cleaned = re.sub(r"(?<=\d),(?=\d)", "", _strip_bidi(str(text)))
    values: list[float] = []
    for raw in re.findall(r"[-+]?\d+(?:\.\d+)?", cleaned):
        try:
            values.append(float(raw))
        except ValueError:
            continue
    return values


class ExnessTerminal:
    """Qamar browser mein Exness Web Terminal ko DOM/role/text se chalata hai."""

    is_live_terminal: bool = True

    def __init__(self, config: dict[str, Any]) -> None:
        term_cfg = config.get("terminal", {})
        self.url = str(term_cfg.get("url", "https://my.exness.market/webtrading/"))
        self.symbol = str(term_cfg.get("symbol", "XAU/USD"))
        self.symbol_key = self.symbol.split("/")[0].strip().upper() or "XAU"
        raw_profile = str(term_cfg.get("browser_profile_dir", "qamar-browser"))
        p = Path(raw_profile)
        self.profile_dir = p if p.is_absolute() else PROJECT_ROOT / p

        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._attached: bool = False
        self._owner_thread_id: int | None = None
        self._thread_dispatcher: Callable[[Callable[[], Any]], Any] | None = None
        self.dom_retry_wait_seconds: float = float(term_cfg.get("dom_retry_wait_seconds", 1.0))
        self.page_change_log_path: Path = PROJECT_ROOT / "page_changes.jsonl"
        self.last_account_id: str | None = None
        self.last_positions_readable: bool = True
        self.last_positions_error: str | None = None
        self.last_page_change: str | None = None
        self.last_browser_connected: bool | None = None
        self.last_browser_error: str | None = None
        self.browser_disconnect_count: int = 0

    def _try_attach(self) -> bool:
        """Pehle se chal rahe Qamar browser se judne ki koshish karta hai."""
        if self._pw is None:
            return False
        endpoint = f"http://127.0.0.1:{_QAMAR_LINK}"
        try:
            browser = self._pw.chromium.connect_over_cdp(endpoint, timeout=5000)
            if not browser.contexts:
                try:
                    browser.close()
                except Exception:
                    pass
                return False
            self._browser = browser
            self._context = browser.contexts[0]
            self._attached = True
            self._apply_stealth(self._context)
            return True
        except Exception:
            return False

    @staticmethod
    def _apply_stealth(context: BrowserContext) -> None:
        try:
            context.add_init_script(STEALTH_INIT_SCRIPT)
        except Exception:
            pass

    @staticmethod
    def _classify_launch_error(exc: Exception) -> TerminalError:
        msg = str(exc).lower()
        if any(tok in msg for tok in ("already", "in use", "lock", "singleton", "user data directory")):
            return TerminalError(
                "Qamar browser is already running - close the existing window and press START again."
            )
        if any(tok in msg for tok in ("not found", "executable", "failed to find", "cannot find", "channel")):
            return TerminalError(
                "Google Chrome not found - install Google Chrome first, then press START."
            )
        return TerminalError(f"Could not launch Qamar browser: {exc}")

    def _select_or_open_page(self) -> Page:
        if self._context is None:
            raise TerminalError("Browser context is not ready.")
        target_part = "my.exness.market/webtrading"
        for page in self._context.pages:
            try:
                if target_part in (page.url or "").lower():
                    page.bring_to_front()
                    return page
            except Exception:
                continue

        blank_page: Page | None = None
        for page in self._context.pages:
            try:
                if (page.url or "").strip().lower() in ("", "about:blank"):
                    blank_page = page
                    break
            except Exception:
                continue

        page = blank_page if blank_page is not None else self._context.new_page()
        page.bring_to_front()
        page.goto(self.url, wait_until="domcontentloaded", timeout=30000)
        time.sleep(3)
        return page

    def _set_tab_title(self) -> None:
        if self._page is None:
            return
        try:
            self._page.evaluate("document.title = 'Qamar browser - XAU/USD'")
        except Exception:
            pass

    def set_thread_dispatcher(self, dispatcher: Callable[[Callable[[], Any]], Any] | None) -> None:
        """Registers a callback that runs Playwright actions on the browser owner thread."""
        self._thread_dispatcher = dispatcher

    def _on_owner_thread(self, fn: Callable[[], _T]) -> _T:
        owner_tid = self._owner_thread_id
        if owner_tid is not None and threading.get_ident() != owner_tid:
            if self._thread_dispatcher is not None:
                return self._thread_dispatcher(fn)
            raise TerminalError("Terminal browser action called from wrong thread without dispatcher.")
        return fn()

    def start(self) -> None:
        """Qamar browser kholta ya attach karta hai aur Exness terminal tayyar karta hai."""
        self.close()
        self._owner_thread_id = threading.get_ident()
        self._pw = sync_playwright().start()
        try:
            if not self._try_attach():
                self.profile_dir.mkdir(parents=True, exist_ok=True)
                try:
                    self._context = self._pw.chromium.launch_persistent_context(
                        user_data_dir=str(self.profile_dir),
                        channel="chrome",
                        headless=False,
                        viewport={"width": 1600, "height": 900},
                        args=[
                            "--disable-blink-features=AutomationControlled",
                            f"--remote-debugging-port={_QAMAR_LINK}",
                        ],
                    )
                    self._attached = False
                except Exception as exc:
                    exc_low = str(exc).lower()
                    missing_chan = any(
                        tok in exc_low
                        for tok in ("not found", "executable", "failed to find", "cannot find", "channel")
                    )
                    from qamar_browser import find_chrome_executable

                    chrome_path = find_chrome_executable() if missing_chan else None
                    if chrome_path:
                        try:
                            self._context = self._pw.chromium.launch_persistent_context(
                                user_data_dir=str(self.profile_dir),
                                executable_path=chrome_path,
                                headless=False,
                                viewport={"width": 1600, "height": 900},
                                args=[
                                    "--disable-blink-features=AutomationControlled",
                                    f"--remote-debugging-port={_QAMAR_LINK}",
                                ],
                            )
                            self._attached = False
                        except Exception as exc2:
                            raise self._classify_launch_error(exc2) from exc2
                    else:
                        raise self._classify_launch_error(exc) from exc
                self._apply_stealth(self._context)

            self._page = self._select_or_open_page()
            self.wait_for_terminal(timeout_s=60)
            self._wait_for_portfolio_and_expand()
            self._set_tab_title()
            self.last_browser_connected = True
            self.last_browser_error = None
        except Exception as exc:
            self.last_browser_connected = False
            self.last_browser_error = str(exc)
            self.close()
            raise

    def _verification_page_visible(self) -> bool:
        if self._page is None:
            return False
        try:
            body = self._page.locator("body").inner_text(timeout=2000).lower()
        except Exception:
            return False
        return any(
            phrase in body
            for phrase in ("security verification", "just a moment", "verify you are human")
        )

    def wait_for_terminal(self, timeout_s: int = 60) -> None:
        """Terminal par Buy aur Sell dono buttons aane ka intezaar karta hai."""
        self._require_page()
        deadline = time.monotonic() + timeout_s
        saw_verification = False

        while True:
            if self._verification_page_visible():
                saw_verification = True
            try:
                self.find_trade_button("buy", retries=1)
                self.find_trade_button("sell", retries=1)
                return
            except ControlNotFoundError:
                pass

            if time.monotonic() >= deadline:
                if saw_verification or self._verification_page_visible():
                    raise TerminalError(
                        "Exness verification is waiting - complete verification in Qamar browser, then press START."
                    )
                raise TerminalError(
                    "Please log into Exness inside Qamar browser, then press START again."
                )
            time.sleep(3)

    def reconnect(self) -> None:
        """Browser crash/disconnect par sirf ek dafa dobara judne ki koshish."""
        self.close()
        self.start()

    def close(self) -> None:
        """Attached ho to sirf rabta todta hai; khud khola ho to browser band karta hai."""
        try:
            if self._attached:
                if self._browser is not None:
                    try:
                        self._browser.close()
                    except Exception:
                        pass
            else:
                if self._context is not None:
                    try:
                        self._context.close()
                    except Exception:
                        pass
        finally:
            self._browser = None
            self._context = None
            self._page = None
            self._attached = False
            self._owner_thread_id = None
            self.last_browser_connected = False
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:
                    pass
                self._pw = None

    def _require_page(self) -> Page:
        if self._page is None:
            self.last_browser_connected = False
            self.last_browser_error = "Terminal page is not open."
            raise TerminalError("Terminal page is not open.")
        try:
            if self._page.is_closed():
                self.last_browser_connected = False
                self.last_browser_error = "Qamar browser terminal tab was closed."
                self.browser_disconnect_count += 1
                raise TerminalError("Qamar browser terminal tab was closed.")
        except TerminalError:
            raise
        except Exception as exc:
            self.last_browser_connected = False
            self.last_browser_error = f"Terminal connection lost: {exc}"
            self.browser_disconnect_count += 1
            raise TerminalError(f"Terminal connection lost: {exc}") from exc
        self.last_browser_connected = True
        self.last_browser_error = None
        return self._page

    def _trade_button_strategies(self, page: Page, side: str) -> list[Locator]:
        pattern = re.compile(rf"\b{re.escape(side)}\b", re.IGNORECASE)
        cap = side.capitalize()
        return [
            page.locator(f"[data-test='order-button-{side}']"),
            page.get_by_role("button", name=pattern),
            page.locator("button", has_text=pattern),
            page.locator(f"text={cap}"),
        ]

    def _log_page_change(self, event: str, detail: str, **fields: Any) -> None:
        from datetime import datetime
        import json

        self.last_page_change = f"{event}: {detail}"
        rec = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "event": event,
            "detail": detail,
            "url": (self._page.url if self._page is not None and not self._page.is_closed() else ""),
            **fields,
        }
        try:
            with self.page_change_log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _rescan_trade_button(self, page: Page, side_clean: str) -> Locator | None:
        """Full DOM rescan fallback when known Buy/Sell selectors fail after a page update."""
        candidates = [
            page.locator("button"),
            page.locator("[role='button']"),
            page.locator("[data-test*='order' i], [data-test*='trade' i]"),
        ]
        for group in candidates:
            try:
                cnt = min(40, group.count())
                for idx in range(cnt):
                    loc = group.nth(idx)
                    if not loc.is_visible():
                        continue
                    txt = self._read_row_text(loc)
                    low = txt.lower()
                    if any(skip in low for skip in ("confirm", "cancel", "place order", "close")):
                        continue
                    price_val = _parse_number(txt)
                    if side_clean in low and price_val is not None and price_val >= 100.0:
                        self._log_page_change(
                            "selector_fallback",
                            f"Recovered {side_clean.upper()} button via DOM rescan",
                            side=side_clean,
                        )
                        return loc
            except Exception:
                continue
        return None

    def find_trade_button(self, side: str, *, retries: int = LOCATE_RETRIES) -> Locator:
        """Har action se pehle Buy/Sell button ko fresh dhoondhta aur price tasdeeq karta hai."""
        page = self._require_page()
        side_clean = side.strip().lower()
        if side_clean not in ("buy", "sell"):
            raise ValueError(f"Invalid side: {side}")

        wait_s = max(0.2, float(getattr(self, "dom_retry_wait_seconds", 1.0)))
        for attempt in range(max(1, retries)):
            for strategy in self._trade_button_strategies(page, side_clean):
                try:
                    strategy.wait_for(state="visible", timeout=LOCATE_TIMEOUT_MS)
                    text = strategy.inner_text(timeout=LOCATE_TIMEOUT_MS)
                    low = text.lower()
                    if any(skip in low for skip in ("confirm", "cancel", "place order")):
                        continue
                    price_val = _parse_number(text)
                    if side_clean in low and price_val is not None and price_val >= 100.0:
                        return strategy
                except Exception:
                    continue
            if attempt < retries - 1:
                time.sleep(wait_s)

        rescanned = self._rescan_trade_button(page, side_clean)
        if rescanned is not None:
            return rescanned

        self._log_page_change(
            "layout_changed_paused",
            f"{side_clean.capitalize()} button missing after {retries} retries + DOM rescan",
            side=side_clean,
        )
        raise ControlNotFoundError(
            f"STOPPED - Exness page layout changed ({side_clean.capitalize()} button not found)."
        )

    def _label_input_strategies(self, page: Page, label: str) -> list[Locator]:
        pattern = re.compile(re.escape(label), re.IGNORECASE)
        lower = label.lower()
        xpath_label_following = (
            "xpath=//label[contains(translate(normalize-space(.), "
            "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), "
            f"'{lower}')]/following::input[1]"
        )
        xpath_any_following = (
            "xpath=//*[contains(translate(normalize-space(.), "
            "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), "
            f"'{lower}')]/following::input[1]"
        )
        strategies = [
            page.get_by_label(pattern),
            page.locator(xpath_label_following),
            page.locator(xpath_any_following),
            page.locator("div, label, section, fieldset", has_text=pattern).locator("input"),
        ]
        data_test_map = {
            "volume": "[data-test='order-panel-volume-input'] input",
            "lots": "[data-test='order-panel-volume-input'] input",
            "take profit": "[data-test='order-panel-tp-input'] input",
            "tp": "[data-test='order-panel-tp-input'] input",
            "stop loss": "[data-test='order-panel-sl-input'] input",
            "sl": "[data-test='order-panel-sl-input'] input",
        }
        if lower in data_test_map:
            strategies.insert(2, page.locator(data_test_map[lower]))
        return strategies

    def _rescan_input_near_label(self, page: Page, label: str) -> Locator | None:
        """Scans visible input elements for matching placeholder/aria-label/nearby text."""
        lower = label.lower()
        inputs = page.locator("input")
        try:
            cnt = min(40, inputs.count())
            for idx in range(cnt):
                inp = inputs.nth(idx)
                try:
                    if not inp.is_visible():
                        continue
                    meta = " ".join(
                        str(inp.get_attribute(attr) or "")
                        for attr in ("aria-label", "placeholder", "name", "data-test")
                    ).lower()
                    if lower in meta:
                        self._log_page_change(
                            "selector_fallback",
                            f"Recovered '{label}' input via DOM rescan",
                            label=label,
                        )
                        return inp
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def _find_input_near_label(self, label: str, *, retries: int = LOCATE_RETRIES) -> Locator:
        """Volume / TP / SL ke liye label ke paas wala input field fresh dhoondhta hai."""
        page = self._require_page()
        wait_s = max(0.2, float(getattr(self, "dom_retry_wait_seconds", 1.0)))
        for attempt in range(max(1, retries)):
            for strategy in self._label_input_strategies(page, label):
                try:
                    strategy.wait_for(state="visible", timeout=LOCATE_TIMEOUT_MS)
                    return strategy
                except Exception:
                    continue
            if attempt < retries - 1:
                time.sleep(wait_s)

        rescanned = self._rescan_input_near_label(page, label)
        if rescanned is not None:
            return rescanned

        self._log_page_change(
            "layout_changed_paused",
            f"Input '{label}' missing after {retries} retries + DOM rescan",
            label=label,
        )
        raise ControlNotFoundError(f"{label} input field not found (page layout may have changed).")

    def _find_first_available_input(self, labels: list[str]) -> Locator:
        last_err: Exception | None = None
        for idx, lbl in enumerate(labels):
            try:
                retries = LOCATE_RETRIES if idx == 0 else 1
                return self._find_input_near_label(lbl, retries=retries)
            except ControlNotFoundError as exc:
                last_err = exc
        raise ControlNotFoundError(str(last_err or f"Input not found: {labels}"))

    def get_prices(self) -> tuple[float | None, float | None]:
        """Buy aur Sell buttons ke text se live prices parhta hai."""
        self._require_page()
        try:
            buy_btn = self.find_trade_button("buy", retries=1)
            sell_btn = self.find_trade_button("sell", retries=1)
            buy_val = _parse_number(buy_btn.inner_text(timeout=LOCATE_TIMEOUT_MS))
            sell_val = _parse_number(sell_btn.inner_text(timeout=LOCATE_TIMEOUT_MS))
        except ControlNotFoundError:
            return None, None
        except Exception as exc:
            msg = str(exc).lower()
            if any(tok in msg for tok in ("closed", "target", "browser", "crashed", "disconnected")):
                raise TerminalError(f"Terminal rabta toot gaya: {exc}") from exc
            return None, None

        if buy_val is None or sell_val is None:
            return None, None
        return buy_val, sell_val

    def get_mid_price(self) -> float | None:
        return self._on_owner_thread(self._get_mid_price_impl)

    def _get_mid_price_impl(self) -> float | None:
        buy_val, sell_val = self.get_prices()
        if buy_val is None or sell_val is None:
            return None
        return (buy_val + sell_val) / 2.0

    def get_spread(self) -> float | None:
        """Returns live bid/ask price spread (broker execution offset)."""
        return self._on_owner_thread(self._get_spread_impl)

    def _get_spread_impl(self) -> float | None:
        buy_val, sell_val = self.get_prices()
        if buy_val is None or sell_val is None:
            return None
        return round(abs(buy_val - sell_val), 4)

    def get_account_metrics(self) -> dict[str, float | None]:
        """Reads live balance and equity from Exness Web Terminal body text."""
        return self._on_owner_thread(self._get_account_metrics_impl)

    def _get_account_metrics_impl(self) -> dict[str, float | None]:
        page = self._require_page()
        try:
            body_text = page.locator("body").inner_text(timeout=2000)
        except Exception:
            return {"balance": None, "equity": None}
        cleaned = re.sub(r"(?<=\d),(?=\d)", "", _strip_bidi(body_text))

        def _extract(label: str) -> float | None:
            m = re.search(
                rf"{label}\s*[:\-\s]*(?:\$|usd)?\s*(-?\d+(?:\.\d+)?)",
                cleaned,
                re.IGNORECASE,
            )
            if not m:
                return None
            try:
                return float(m.group(1))
            except ValueError:
                return None

        return {"balance": _extract("balance"), "equity": _extract("equity")}

    def get_balance(self) -> float | None:
        """Page par Balance wali patti se current balance nikalta hai; na mile to None."""
        return self.get_account_metrics().get("balance")

    def get_equity(self) -> float | None:
        """Page par Equity wali patti se current equity nikalta hai; na mile to None."""
        return self.get_account_metrics().get("equity")

    def get_account_id(self) -> str | None:
        """Reads active Exness account number (#XXXXXXX) freshly from terminal DOM."""
        return self._on_owner_thread(self._get_account_id_impl)

    def _get_account_id_impl(self) -> str | None:
        page = self._require_page()
        selectors = [
            "[data-test*='account' i]",
            "[class*='account' i]",
            "header",
        ]
        for sel in selectors:
            try:
                loc = page.locator(sel)
                cnt = min(8, loc.count())
                for idx in range(cnt):
                    txt = _strip_bidi(self._read_row_text(loc.nth(idx)))
                    m = re.search(r"#\s*(\d{5,14})", txt) or re.search(
                        r"(?:account|demo|real|mt[45]|standard|zero)[^\d#]{0,16}#?\s*(\d{5,14})",
                        txt,
                        re.IGNORECASE,
                    )
                    if m:
                        acc = f"#{m.group(1)}"
                        self.last_account_id = acc
                        return acc
            except Exception:
                continue
        try:
            body_text = _strip_bidi(page.locator("body").inner_text(timeout=2000))
            m = re.search(r"#\s*(\d{6,14})", body_text)
            if m:
                acc = f"#{m.group(1)}"
                self.last_account_id = acc
                return acc
        except Exception:
            pass
        return self.last_account_id

    def _read_row_text(self, row: Locator) -> str:
        try:
            txt = row.inner_text(timeout=1500)
            if txt and txt.strip():
                return txt
        except Exception:
            pass
        try:
            return row.text_content(timeout=1500) or ""
        except Exception:
            return ""

    def _dismiss_modify_popup_if_open(self, page: Page) -> None:
        close_btn = page.locator("[data-test='order-modify-close-button']")
        try:
            if close_btn.count() > 0 and close_btn.first.is_visible():
                close_btn.first.click(timeout=1500)
                time.sleep(0.3)
        except Exception:
            pass

        custom_dlg = page.locator("[data-test='custom-dialog']")
        try:
            if custom_dlg.count() > 0 and custom_dlg.first.is_visible():
                dont_show = custom_dlg.first.locator("text=/don.t show again/i")
                if dont_show.count() > 0 and dont_show.first.is_visible():
                    dont_show.first.click(timeout=1000)
                    time.sleep(0.2)
                for btn_pat in (r"^No$", r"^Close$", r"^Cancel$", r"^OK$"):
                    btn = custom_dlg.first.get_by_role(
                        "button", name=re.compile(btn_pat, re.IGNORECASE)
                    )
                    if btn.count() > 0 and btn.first.is_visible():
                        btn.first.click(timeout=1500)
                        time.sleep(0.3)
                        break
        except Exception:
            pass

    def _wait_for_portfolio_and_expand(self, timeout_s: float = 6.0) -> None:
        if self._page is None:
            return
        deadline = time.monotonic() + timeout_s
        open_tab = self._page.locator("[data-test='portfolio_tabs_open']")
        while time.monotonic() < deadline:
            try:
                if open_tab.count() > 0:
                    self._ensure_open_tab_visible(self._page)
                    return
            except Exception:
                pass
            time.sleep(0.5)

    def _ensure_open_tab_visible(self, page: Page) -> None:
        panel_open = page.locator("[id$='-panel-open']")
        open_tab = page.locator("[data-test='portfolio_tabs_open']")
        try:
            if open_tab.count() > 0:
                panel_visible = panel_open.count() > 0 and panel_open.first.is_visible()
                selected = open_tab.first.get_attribute("aria-selected") == "true"
                if not panel_visible or not selected:
                    open_tab.first.click(timeout=LOCATE_TIMEOUT_MS)
                    time.sleep(0.4)
            ungroup_opt = page.locator(
                "[data-test='portfolio-widget'] [data-test='options-switcher'] [data-test='option-2']"
            )
            if ungroup_opt.count() > 0 and ungroup_opt.first.get_attribute("aria-checked") != "true":
                ungroup_opt.first.click(timeout=LOCATE_TIMEOUT_MS)
                time.sleep(0.4)
        except Exception:
            pass

    def _first_exness_open_row(self, page: Page) -> Locator | None:
        for selector in (
            "[id$='-panel-open'] [data-test^='portfolio_list_row_']:not([data-test='portfolio_list_row_header'])",
            "[id$='-panel-open'] [data-test^='portfolio_list_group_row_']",
        ):
            rows = page.locator(selector)
            try:
                count = rows.count()
                for idx in range(count):
                    row = rows.nth(idx)
                    row_text = self._read_row_text(row)
                    if self.symbol_key in row_text.upper():
                        return row
            except Exception as exc:
                msg = str(exc).lower()
                if "different thread" in msg or "greenlet" in msg:
                    raise TerminalError(f"Playwright thread mismatch: {exc}") from exc
                continue
        return None

    def _parse_portfolio_row(self, row: Locator) -> dict[str, Any] | None:
        """Extracts side, entry, volume, P/L, TP, SL, and row ID from an Exness portfolio row."""
        row_text = self._read_row_text(row)
        if self.symbol_key not in row_text.upper():
            return None
        pos_id = ""
        try:
            pos_id = str(row.get_attribute("data-test") or "").strip()
        except Exception:
            pos_id = ""
        nums = _parse_all_numbers(row_text)
        open_price = None
        close_price = None
        try:
            op_cell = row.locator("[data-test='openPrice']")
            if op_cell.count() > 0:
                open_price = _parse_number(self._read_row_text(op_cell.first))
            cp_cell = row.locator("[data-test='closePrice']")
            if cp_cell.count() > 0:
                close_price = _parse_number(self._read_row_text(cp_cell.first))
        except Exception:
            pass
        if open_price is not None:
            nums = [open_price] + [n for n in nums if n != open_price]
        has_tp = False
        has_sl = False
        tp_price = None
        sl_price = None
        volume_val = None
        pnl_val = None
        low_txt = row_text.lower()
        side_guess = "sell" if "sell" in low_txt else ("buy" if "buy" in low_txt else "")
        try:
            tp_cell = row.locator("[data-test='tp']")
            sl_cell = row.locator("[data-test='sl']")
            vol_cell = row.locator("[data-test='volume']")
            pnl_cell = row.locator("[data-test='pnl'], [data-test='profit']")
            if tp_cell.count() > 0:
                tp_price = _parse_number(self._read_row_text(tp_cell.first))
                has_tp = tp_price is not None
            if sl_cell.count() > 0:
                sl_price = _parse_number(self._read_row_text(sl_cell.first))
                has_sl = sl_price is not None
            if vol_cell.count() > 0:
                volume_val = _parse_number(self._read_row_text(vol_cell.first))
            if pnl_cell.count() > 0:
                pnl_val = _parse_number(self._read_row_text(pnl_cell.first))
        except Exception:
            pass
        if volume_val is None:
            for n in nums:
                if 0.005 <= float(n) <= 50.0:
                    volume_val = float(n)
                    break
        return {
            "id": pos_id or None,
            "raw": _strip_bidi(row_text).strip(),
            "numbers": nums,
            "side": side_guess,
            "open_price": open_price,
            "close_price": close_price,
            "volume": volume_val,
            "unrealized_pnl": pnl_val,
            "realized_pnl": pnl_val,
            "has_tp": has_tp,
            "has_sl": has_sl,
            "tp_price": tp_price,
            "sl_price": sl_price,
        }

    def get_open_positions(self) -> list[dict[str, Any]]:
        """Exness Open panel aur standard table rows mein se XAU open positions parhta hai."""
        return self._on_owner_thread(self._get_open_positions_impl)

    def _get_open_positions_impl(self) -> list[dict[str, Any]]:
        page = self._require_page()
        positions: list[dict[str, Any]] = []
        try:
            self._ensure_open_tab_visible(page)
            for selector in (
                "[id$='-panel-open'] [data-test^='portfolio_list_row_']:not([data-test='portfolio_list_row_header'])",
                "[id$='-panel-open'] [data-test^='portfolio_list_group_row_']",
            ):
                exness_rows = page.locator(selector)
                ex_count = exness_rows.count()
                for idx in range(ex_count):
                    parsed = self._parse_portfolio_row(exness_rows.nth(idx))
                    if parsed is not None:
                        positions.append(parsed)
                if positions:
                    self.last_positions_readable = True
                    self.last_positions_error = None
                    return positions

            try:
                badge = page.locator("[data-test='portfolio_tabs_open_badge']")
                if badge.count() > 0:
                    badge_num = _parse_number(self._read_row_text(badge.first))
                    no_orders = page.locator("[id$='-panel-open'] [data-test='portfolio_no_orders']")
                    no_orders_vis = no_orders.count() > 0 and no_orders.first.is_visible()
                    if badge_num is not None and badge_num >= 1 and not no_orders_vis:
                        time.sleep(0.5)
                        self._ensure_open_tab_visible(page)
                        retry_rows = page.locator(
                            "[id$='-panel-open'] [data-test^='portfolio_list_row_']:not([data-test='portfolio_list_row_header'])"
                        )
                        if retry_rows.count() == 0:
                            self.last_positions_readable = True
                            self.last_positions_error = None
                            return [
                                {
                                    "raw": f"{self.symbol} open ({int(badge_num)})",
                                    "numbers": [],
                                    "has_tp": False,
                                    "has_sl": False,
                                    "tp_price": None,
                                    "sl_price": None,
                                }
                            ]
                        for r_idx in range(retry_rows.count()):
                            parsed = self._parse_portfolio_row(retry_rows.nth(r_idx))
                            if parsed is not None:
                                positions.append(parsed)
                        if positions:
                            self.last_positions_readable = True
                            self.last_positions_error = None
                            return positions
            except Exception:
                pass

            rows = page.locator("table tbody tr")
            count = rows.count()
            for idx in range(count):
                row_text = rows.nth(idx).inner_text(timeout=1500)
                if self.symbol_key in row_text.upper():
                    clean_raw = _strip_bidi(row_text).strip()
                    nums = _parse_all_numbers(row_text)
                    low_t = clean_raw.lower()
                    side_g = "sell" if "sell" in low_t else ("buy" if "buy" in low_t else "")
                    vol_g = next((float(n) for n in nums if 0.005 <= float(n) <= 50.0), None)
                    op_g = next((float(n) for n in nums if 1000.0 <= float(n) <= 10000.0), None)
                    positions.append(
                        {
                            "raw": clean_raw,
                            "numbers": nums,
                            "side": side_g,
                            "open_price": op_g,
                            "volume": vol_g,
                        }
                    )
            no_orders_any = page.locator("[data-test='portfolio_no_orders'], [id$='-panel-open'], table")
            if no_orders_any.count() == 0 and not positions:
                self.last_positions_readable = False
                self.last_positions_error = "Open positions panel/table DOM not found"
                self._log_page_change("panel_unreadable", self.last_positions_error)
            else:
                self.last_positions_readable = True
                self.last_positions_error = None
        except Exception as exc:
            self.last_positions_readable = False
            self.last_positions_error = str(exc)
            self._log_page_change("panel_unreadable", f"Open positions read failed: {exc}")
            return []
        return positions

    def get_closed_positions(self, *, limit: int = 20) -> list[dict[str, Any]]:
        """Reads recently closed XAU/USD orders (realized P/L) from Exness Closed tab safely."""
        return self._on_owner_thread(lambda: self._get_closed_positions_impl(limit=limit))

    def _get_closed_positions_impl(self, *, limit: int = 20) -> list[dict[str, Any]]:
        page = self._page
        if page is None or page.is_closed():
            return []
        closed: list[dict[str, Any]] = []
        try:
            closed_tab = page.locator("[data-test='portfolio_tabs_closed']")
            if closed_tab.count() == 0:
                return []
            closed_tab.first.click(timeout=LOCATE_TIMEOUT_MS)
            time.sleep(0.35)
            rows = page.locator(
                "[id$='-panel-closed'] [data-test^='portfolio_list_row_']:not([data-test='portfolio_list_row_header'])"
            )
            cnt = min(int(limit), rows.count())
            for idx in range(cnt):
                parsed = self._parse_portfolio_row(rows.nth(idx))
                if parsed is not None:
                    closed.append(parsed)
        except Exception:
            pass
        finally:
            try:
                self._ensure_open_tab_visible(page)
            except Exception:
                pass
        return closed

    def get_open_positions_status(self) -> dict[str, Any]:
        """Returns {'readable': bool, 'positions': list, 'error': str | None} cleanly."""
        pos = self.get_open_positions()
        return {
            "readable": bool(self.last_positions_readable),
            "positions": pos,
            "error": self.last_positions_error,
        }

    def _fill_and_verify(
        self,
        field: Locator,
        target: float,
        fmt: str,
        tolerance: float,
        name: str,
        *,
        press_enter: bool = True,
    ) -> None:
        formatted = format(target, fmt)
        field.click(timeout=LOCATE_TIMEOUT_MS)
        field.fill("")
        field.fill(formatted)
        if press_enter:
            try:
                field.press("Tab")
            except Exception:
                pass
        time.sleep(0.4)
        actual_raw = field.input_value(timeout=LOCATE_TIMEOUT_MS)
        actual = _parse_number(actual_raw)
        if actual is None or abs(actual - target) > tolerance:
            raise TerminalError(
                f"{name} verification failed: wrote {formatted}, read {actual_raw!r}"
            )

    def set_volume(self, lots: float) -> None:
        """Volume field bhar kar parh kar tasdeeq karta hai (0.005 -> .3f, 0.01+ -> .2f)."""
        field = self._find_first_available_input(["Volume", "Lots"])
        has_milli = abs(round(float(lots), 2) - float(lots)) > 1e-6
        fmt = ".3f" if has_milli else ".2f"
        tol = 0.0005 if has_milli else 0.001
        self._fill_and_verify(field, float(lots), fmt, tol, "Volume")

    def click_trade_button(self, side: str) -> None:
        """Fresh Buy/Sell button par ek hi click aur optional confirmation dialog check."""
        page = self._require_page()
        stale_cancel = page.locator("[data-test='order-panel-XAUUSD'] button:has-text('Cancel')")
        try:
            if stale_cancel.count() > 0 and stale_cancel.first.is_visible():
                stale_cancel.first.click(timeout=1500)
                time.sleep(0.3)
        except Exception:
            pass

        btn = self.find_trade_button(side)
        btn.click(timeout=LOCATE_TIMEOUT_MS)
        time.sleep(0.8)

        confirm_pattern = re.compile(r"(confirm|place order)", re.IGNORECASE)
        for strategy in (
            page.locator("[data-test='order-panel-confirmation']"),
            page.get_by_role("button", name=confirm_pattern),
            page.locator("button", has_text=confirm_pattern),
        ):
            try:
                strategy.wait_for(state="visible", timeout=2000)
                strategy.click(timeout=LOCATE_TIMEOUT_MS)
                time.sleep(0.5)
                break
            except Exception:
                continue

    def _modify_exness_open_row(
        self, page: Page, row: Locator, tp: float | None, sl: float | None
    ) -> None:
        self._dismiss_modify_popup_if_open(page)
        opened = False
        for btn_loc in (
            row.locator("[data-test='portfolio-order-modify-btn']"),
            row.locator("button[aria-label*='modify' i], button[aria-label*='edit' i]"),
            row.locator("[data-test='tp'] button, [data-test='sl'] button"),
        ):
            try:
                if btn_loc.count() > 0 and btn_loc.first.is_visible():
                    try:
                        btn_loc.first.scroll_into_view_if_needed(timeout=1000)
                    except Exception:
                        pass
                    btn_loc.first.click(timeout=LOCATE_TIMEOUT_MS)
                    opened = True
                    break
            except Exception:
                continue
        if not opened:
            raise TerminalError("Exness modify button not found on open position row.")

        popup = page.locator("[data-test='order-modify-popup']")
        try:
            popup.wait_for(state="visible", timeout=LOCATE_TIMEOUT_MS)
        except Exception as exc:
            raise TerminalError("Exness Modify Position popup did not open.") from exc

        try:
            if tp is not None:
                tp_inp = popup.locator("[data-test='modify-desktop-tp'] input")
                tp_inp.wait_for(state="visible", timeout=LOCATE_TIMEOUT_MS)
                self._fill_and_verify(tp_inp, tp, ".2f", 0.01, "Take Profit", press_enter=True)
            if sl is not None:
                sl_inp = popup.locator("[data-test='modify-desktop-sl'] input")
                sl_inp.wait_for(state="visible", timeout=LOCATE_TIMEOUT_MS)
                self._fill_and_verify(sl_inp, sl, ".2f", 0.01, "Stop Loss", press_enter=True)

            apply_btn = popup.locator("[data-test='order-modify-desktop-apply-button'] button")
            if apply_btn.count() == 0:
                apply_btn = popup.get_by_role(
                    "button", name=re.compile(r"modify position|save|apply", re.IGNORECASE)
                )
            apply_btn.first.wait_for(state="visible", timeout=LOCATE_TIMEOUT_MS)
            btn_wait = time.monotonic() + 1.5
            while time.monotonic() < btn_wait:
                try:
                    if apply_btn.first.is_enabled():
                        break
                except Exception:
                    break
                time.sleep(0.1)
            if not apply_btn.first.is_enabled():
                err_txt = re.sub(r"\s+", " ", self._read_row_text(popup))[:180]
                raise TerminalError(f"Exness rejected TP/SL value (Apply disabled): {err_txt}")
            apply_btn.first.click(timeout=LOCATE_TIMEOUT_MS)
            try:
                popup.wait_for(state="hidden", timeout=4000)
            except Exception as exc:
                err_txt = re.sub(r"\s+", " ", self._read_row_text(popup))[:180]
                raise TerminalError(f"Exness rejected the TP/SL modification: {err_txt}") from exc

            # Poll fresh broker row up to 3.0s until Exness UI confirms updated TP/SL cell
            verify_deadline = time.monotonic() + 3.0
            last_tp: float | None = None
            last_sl: float | None = None
            while True:
                fresh_row = self._first_exness_open_row(page) or row
                tp_ok = True
                sl_ok = True
                if tp is not None:
                    tp_cell = fresh_row.locator("[data-test='tp']")
                    last_tp = _parse_number(self._read_row_text(tp_cell.first)) if tp_cell.count() > 0 else None
                    tp_ok = last_tp is not None and abs(last_tp - tp) <= 0.25
                if sl is not None:
                    sl_cell = fresh_row.locator("[data-test='sl']")
                    last_sl = _parse_number(self._read_row_text(sl_cell.first)) if sl_cell.count() > 0 else None
                    sl_ok = last_sl is not None and abs(last_sl - sl) <= 0.25
                if tp_ok and sl_ok:
                    break
                if time.monotonic() >= verify_deadline:
                    if tp is not None and not tp_ok:
                        raise TerminalError(
                            f"Take Profit mismatch on broker row: expected {tp:.2f}, saw {last_tp}"
                        )
                    raise TerminalError(
                        f"Stop Loss mismatch on broker row: expected {sl:.2f}, saw {last_sl}"
                    )
                time.sleep(0.25)
        except TerminalError:
            self._dismiss_modify_popup_if_open(page)
            raise
        except Exception as exc:
            self._dismiss_modify_popup_if_open(page)
            raise TerminalError(f"Exness position modify failed: {exc}") from exc

    def set_tp_sl(self, tp: float, sl: float) -> None:
        """Khuli trade par TP/SL set karta hai (Exness Modify popup ya fallback fields)."""
        self._on_owner_thread(lambda: self._set_tp_sl_impl(tp, sl))

    def _set_tp_sl_impl(self, tp: float, sl: float) -> None:
        page = self._require_page()
        self._ensure_open_tab_visible(page)
        exness_row = self._first_exness_open_row(page)
        if exness_row is not None:
            self._modify_exness_open_row(page, exness_row, tp=tp, sl=sl)
            return

        tp_field = self._find_first_available_input(["Take Profit", "TP"])
        self._fill_and_verify(tp_field, tp, ".2f", 0.01, "Take Profit", press_enter=False)
        sl_field = self._find_first_available_input(["Stop Loss", "SL"])
        self._fill_and_verify(sl_field, sl, ".2f", 0.01, "Stop Loss")

    def modify_position_sl(self, new_sl: float) -> None:
        """Trailing ke liye XAU wali pehli open position par Stop Loss update karta hai."""
        self._on_owner_thread(lambda: self._modify_position_sl_impl(new_sl))

    def _modify_position_sl_impl(self, new_sl: float) -> None:
        page = self._require_page()
        self._dismiss_modify_popup_if_open(page)
        self._ensure_open_tab_visible(page)
        exness_row = self._first_exness_open_row(page)
        if exness_row is not None:
            self._modify_exness_open_row(page, exness_row, tp=None, sl=new_sl)
            return
        raise TerminalError("No open XAU position found in Exness terminal to update Stop Loss.")

    def modify_position_tp(self, new_tp: float) -> None:
        """User ki ijazat ke baad XAU wali pehli open position par Take Profit update karta hai."""
        self._on_owner_thread(lambda: self._modify_position_tp_impl(new_tp))

    def _modify_position_tp_impl(self, new_tp: float) -> None:
        page = self._require_page()
        self._dismiss_modify_popup_if_open(page)
        self._ensure_open_tab_visible(page)
        exness_row = self._first_exness_open_row(page)
        if exness_row is not None:
            self._modify_exness_open_row(page, exness_row, tp=new_tp, sl=None)
            return
        raise TerminalError("No open XAU position found in Exness terminal to update Take Profit.")

    def close_first_position(self) -> bool:
        """Emergency close: pehli XAU position row par close button dabata hai."""
        return self._on_owner_thread(self._close_first_position_impl)

    def _close_first_position_impl(self) -> bool:
        page = self._require_page()
        try:
            self._dismiss_modify_popup_if_open(page)
            self._ensure_open_tab_visible(page)
            exness_row = self._first_exness_open_row(page)
            if exness_row is not None:
                close_btn = exness_row.locator("[data-test='portfolio-order-close-btn']")
                close_btn.wait_for(state="visible", timeout=2500)
                close_btn.click(timeout=2500)
                time.sleep(0.6)
                confirm_btn = page.get_by_role(
                    "button", name=re.compile(r"confirm|close position", re.IGNORECASE)
                )
                try:
                    confirm_btn.wait_for(state="visible", timeout=1500)
                    confirm_btn.click(timeout=1500)
                    time.sleep(0.5)
                except Exception:
                    pass
                return True

            rows = page.locator("table tbody tr")
            count = rows.count()
            for idx in range(count):
                row = rows.nth(idx)
                if self.symbol_key not in row.inner_text(timeout=1500).upper():
                    continue
                close_pattern = re.compile(r"^(close|x|×)$|close", re.IGNORECASE)
                for candidate in (
                    row.get_by_role("button", name=close_pattern),
                    row.locator("button", has_text=close_pattern),
                    row.locator("[aria-label*='close' i], [title*='close' i]"),
                ):
                    try:
                        candidate.wait_for(state="visible", timeout=2000)
                        candidate.click(timeout=2000)
                        time.sleep(0.5)
                        confirm_btn = page.get_by_role(
                            "button", name=re.compile(r"confirm|close", re.IGNORECASE)
                        )
                        try:
                            confirm_btn.wait_for(state="visible", timeout=1500)
                            confirm_btn.click(timeout=1500)
                        except Exception:
                            pass
                        return True
                    except Exception:
                        continue
            return False
        except Exception:
            return False

    def screenshot(self, path: str | Path) -> None:
        """Ghalti par screenshot leta hai; fail ho to khamoshi se aage barhta hai."""
        try:
            if self._page is not None and not self._page.is_closed():
                self._page.screenshot(path=str(path))
        except Exception:
            pass
