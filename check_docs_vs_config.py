"""Verifies that README.md and DESIGN.md match config.yaml (Single Source of Truth)."""

from __future__ import annotations

from pathlib import Path
import re
import sys
from typing import Any

from config_loader import load_config
from state import format_lot

PROJECT_ROOT = Path(__file__).resolve().parent


def _pct_tokens(val: float) -> tuple[str, ...]:
    pct = val * 100.0 if val <= 1.0 else val
    rounded = int(round(pct))
    return (f"{pct:.1f}%", f"{rounded}%", f"{val}")


def _contains_any(text: str, tokens: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(tok.lower() in low for tok in tokens)


def check_docs_vs_config(project_root: Path = PROJECT_ROOT) -> list[str]:
    """Compares key settings in config.yaml against README.md and DESIGN.md."""
    cfg_path = project_root / "config.yaml"
    cfg: dict[str, Any] = load_config(cfg_path)
    errors: list[str] = []

    docs: dict[str, str] = {}
    for name in ("README.md", "DESIGN.md"):
        p = project_root / name
        if not p.exists():
            errors.append(f"Missing documentation file: {name}")
        else:
            docs[name] = p.read_text(encoding="utf-8")

    if not docs:
        return errors

    trading = cfg.get("trading", {})
    risk = cfg.get("risk", {})
    lots = risk.get("lots", {})
    nf = cfg.get("news_filter", {})
    tts = cfg.get("tts", {})
    voice = cfg.get("voice", {})
    strat = cfg.get("strategy", {})
    ai_cfg = cfg.get("ai", {})

    # 1) Strategy & max_spread & TP/SL custom R:R ratio
    strat_name = str(strat.get("name", "liquidity_trap"))
    max_spread = f"{float(trading.get('max_spread', 0.60)):.2f}"
    rr_val = float(trading.get("rr_ratio", strat.get("rr_ratio", 3.0)))
    rr_tokens = (f"1:{rr_val:g}", f"1:{rr_val:.1f}", f"{rr_val:.1f}")
    # 2) TP/SL fidelity + 50% cost-to-cost BE (SL = entry) + trailing 50% -> 30%
    fidelity = str(trading.get("tpsl_fidelity", "strict")).lower()
    trail_trig = _pct_tokens(float(trading.get("trailing_trigger_pct", 0.50)))
    trail_lock = _pct_tokens(float(trading.get("trailing_lock_pct", 0.30)))
    be_trig = _pct_tokens(float(trading.get("breakeven_trigger_pct", 0.50)))
    # 3) Risk gate, consecutive losses & lots (USD daily loss limit; no cooldown or post-lock small lot)
    dl_usd_raw = risk.get("daily_loss_limit_usd", 14.01)
    dl_usd = float(dl_usd_raw) if dl_usd_raw is not None else None
    dd_pct = float(risk.get("equity_drawdown_lock_pct", 5.0))
    cl_cfg = risk.get("consecutive_losses", {}) if isinstance(risk.get("consecutive_losses"), dict) else {}
    max_cl = int(cl_cfg.get("max_losses", risk.get("max_consecutive_losses", 3)))
    dl_tokens = (f"${dl_usd:.2f}", f"${dl_usd:g}", f"{dl_usd:.2f}") if dl_usd is not None else ()
    dd_tokens = (f"{dd_pct:.1f}%", f"{int(round(dd_pct))}%")
    ai_fail_open = bool(ai_cfg.get("fail_open", False))
    if risk.get("daily_loss_limit_pct") is not None:
        errors.append("config.yaml: legacy dead key 'daily_loss_limit_pct' must be removed")
    for legacy_key in ("cooldown_minutes", "lock_duration", "lock_reset_mode", "post_lock_mode", "post_lock_first_trade_lot"):
        if legacy_key in cl_cfg:
            errors.append(f"config.yaml: removed consecutive_losses key '{legacy_key}' must stay deleted")
    # 4) News window + fail_closed
    mb = str(int(nf.get("minutes_before", 15)))
    ma = str(int(nf.get("minutes_after", 30)))
    nf_curr = str((nf.get("currencies") or ["USD"])[0])
    nf_impact = str(nf.get("impact", "High"))
    nf_fail_closed = bool(nf.get("fail_closed", True))
    # 5) Voice
    tts_voice = str(tts.get("voice", "ur-PK-AsadNeural"))
    mic_def = str(voice.get("mic_default", "off")).lower()
    adv_voice = bool(voice.get("advisor_voice_enabled", True))

    for doc_name, txt in docs.items():
        low = txt.lower()
        for level in ("Normal", "Medium", "High", "Low"):
            lot_str = format_lot(float(lots.get(level, 0.01)))
            if level.lower() not in low or lot_str not in txt:
                errors.append(f"{doc_name}: missing or mismatched risk lot for {level} ({lot_str})")

        if not _contains_any(txt, rr_tokens):
            errors.append(f"{doc_name}: missing or mismatched rr_ratio ({rr_tokens[0]})")
        if not ai_fail_open and re.search(r"fail_open\s*:\s*true", low):
            errors.append(f"{doc_name}: stale 'fail_open: true' contradicts config.yaml (ai.fail_open: false)")
        if not ai_fail_open and "fail_open: false" not in low:
            errors.append(f"{doc_name}: missing 'fail_open: false' for live AI fail-safe")
        if str(max_cl) not in txt:
            errors.append(f"{doc_name}: missing max_consecutive_losses default ({max_cl})")

        if strat_name not in low:
            errors.append(f"{doc_name}: missing active strategy '{strat_name}'")
        if fidelity not in low:
            errors.append(f"{doc_name}: missing tpsl_fidelity '{fidelity}'")
        if not _contains_any(txt, trail_trig) or not _contains_any(txt, trail_lock):
            errors.append(
                f"{doc_name}: trailing trigger/lock ({trail_trig[0]}/{trail_lock[0]}) does not match config.yaml"
            )
        if not _contains_any(txt, be_trig):
            errors.append(f"{doc_name}: missing pre-strict breakeven note ({be_trig[0]})")

        if dl_usd is not None and dl_usd > 0:
            if not _contains_any(txt, dl_tokens):
                errors.append(f"{doc_name}: missing daily_loss_limit_usd ({dl_tokens[0]})")
            if re.search(r"daily\s+loss\s+limit[^.\n]{0,40}nahi\s+lagana", low):
                errors.append(f"{doc_name}: stale claim 'Daily loss limit: Nahi lagana' contradicts config.yaml (${dl_usd:.2f})")
            if "daily_loss_limit_pct" in low:
                errors.append(f"{doc_name}: stale key 'daily_loss_limit_pct' must be replaced with USD daily_loss_limit_usd")
        for stale_tok in ("cooldown_minutes", "post_lock_first_trade_lot", "post_lock_mode", "lock_duration", "lock_reset_mode"):
            if stale_tok in low:
                errors.append(f"{doc_name}: stale removed setting '{stale_tok}' still mentioned")

        if dd_pct > 0 and not _contains_any(txt, dd_tokens):
            errors.append(f"{doc_name}: missing equity_drawdown_lock_pct ({dd_tokens[0]})")

        if nf_curr.lower() not in low or nf_impact.lower() not in low or mb not in txt or ma not in txt:
            errors.append(f"{doc_name}: news_filter window ({nf_curr} {nf_impact} -{mb}/+{ma}m) mismatch")

        if nf_fail_closed and re.search(r"fail_closed\s*:\s*false", low):
            errors.append(f"{doc_name}: stale 'fail_closed: false' contradicts config.yaml (fail_closed: true)")

        if tts_voice not in txt:
            errors.append(f"{doc_name}: missing active TTS voice '{tts_voice}'")

        if mic_def == "off" and "off" not in low:
            errors.append(f"{doc_name}: missing mic_default 'off'")

        if adv_voice and "advisor voice" not in low and "advisor_voice_enabled" not in low:
            errors.append(f"{doc_name}: missing Advisor Voice speaker toggle documentation")

        if max_spread not in txt and doc_name == "DESIGN.md":
            errors.append(f"{doc_name}: missing max_spread '{max_spread}'")

        if doc_name == "README.md" and "learning_journal" not in low:
            errors.append("README.md: missing learning_journal memory documentation")

    return errors


def main() -> int:
    errs = check_docs_vs_config(PROJECT_ROOT)
    if errs:
        print("[FAIL] Docs vs config.yaml mismatch:")
        for err in errs:
            print(f"  - {err}")
        return 1
    print("OK - README.md and DESIGN.md match config.yaml")
    return 0


if __name__ == "__main__":
    sys.exit(main())
