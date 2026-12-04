"""Pronunciation dictionary, number-to-Urdu-words converter, & single-voice (Asad) text preprocessor."""

from __future__ import annotations

import json
from pathlib import Path
import re
import threading
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DICT_PATH = PROJECT_ROOT / "pronunciation_dict.json"

# Complete 0..99 Hindustani / Urdu table (Roman Urdu, Urdu script, Devanagari internal)
_URDU_0_TO_99: list[tuple[str, str, str]] = [
    ("zero", "زیرو", "ज़ीरो"),
    ("ek", "ایک", "एक"),
    ("do", "دو", "दो"),
    ("teen", "تین", "तीन"),
    ("chaar", "چار", "चार"),
    ("paanch", "پانچ", "पांच"),
    ("chhe", "چھ", "छह"),
    ("saat", "سات", "सात"),
    ("aath", "آٹھ", "आठ"),
    ("nau", "نو", "नौ"),
    ("das", "دس", "दस"),
    ("gyarah", "گیارہ", "ग्यारह"),
    ("barah", "بارہ", "बारह"),
    ("terah", "تیرہ", "तेरह"),
    ("chaudah", "چودہ", "चौदह"),
    ("pandrah", "پندرہ", "पंद्रह"),
    ("solah", "سولہ", "सोलह"),
    ("satrah", "سترہ", "सत्रह"),
    ("atharah", "اٹھارہ", "अठारह"),
    ("unnees", "انیس", "उन्नीस"),
    ("bees", "بیس", "बीस"),
    ("ikkees", "اکیس", "इक्कीस"),
    ("baees", "بائیس", "बाईस"),
    ("taees", "تئیس", "तेईस"),
    ("chaubees", "چوبیس", "चौबीस"),
    ("pachchees", "پچیس", "पच्चीस"),
    ("chhabbees", "چھبیس", "छब्बीस"),
    ("sattaees", "ستائیس", "सत्ताईस"),
    ("atthaees", "اٹھائیس", "अट्ठाईस"),
    ("untees", "انتیس", "उनतीस"),
    ("tees", "تیس", "तीस"),
    ("ikattees", "اکتیس", "इकतीस"),
    ("battees", "بتیس", "बत्तीस"),
    ("taintees", "تینتیس", "तैंतीस"),
    ("chauntees", "چونتیس", "चौंतीस"),
    ("paintees", "پینتیس", "पैंतीस"),
    ("chhattees", "چھتیس", "छत्तीस"),
    ("saintees", "سینتیس", "सैंतीस"),
    ("adtees", "اڑتیس", "अड़तीस"),
    ("untalis", "انتالیس", "उनतालीस"),
    ("chalis", "چالیس", "चालीस"),
    ("iktalis", "اکتالیس", "इकतालीस"),
    ("bayalis", "بیالیس", "बयालीस"),
    ("taintalis", "تینتالیس", "तैंतालीस"),
    ("chawalis", "چوالیس", "चवालीस"),
    ("paintalis", "پینتالیس", "पैंतालीस"),
    ("chhiyalis", "چھیالیس", "छियालीस"),
    ("saintalis", "سینتالیس", "सैंतालीस"),
    ("adtalis", "اڑتالیس", "अड़तालीस"),
    ("unchas", "انچاس", "उनचास"),
    ("pachaas", "پچاس", "पचास"),
    ("ikyawan", "اکیاون", "इक्यावन"),
    ("bawan", "باون", "बावन"),
    ("tirpan", "ترپن", "तिरपन"),
    ("chauwan", "چون", "चौवन"),
    ("pachpan", "پچپن", "पचपन"),
    ("chhappan", "چھپن", "छप्पन"),
    ("sattawan", "ستاون", "सत्तावन"),
    ("atthawan", "اٹھاون", "अट्ठावन"),
    ("unsath", "انسٹھ", "उनसठ"),
    ("saath", "ساٹھ", "साठ"),
    ("iksath", "اکسٹھ", "इकसठ"),
    ("basath", "باسٹھ", "बासठ"),
    ("tirsath", "ترسٹھ", "तिरसठ"),
    ("chausath", "چونسٹھ", "चौंसठ"),
    ("painsath", "پینسٹھ", "पैंसठ"),
    ("chhiyasath", "چھیاسٹھ", "छियासठ"),
    ("sadsath", "سڑسٹھ", "सड़सठ"),
    ("adsath", "اڑسٹھ", "अड़सठ"),
    ("unhattar", "انہتر", "उनहत्तर"),
    ("sattar", "ستر", "सत्तर"),
    ("ikhattar", "اکہتر", "इकहत्तर"),
    ("bahattar", "بہتر", "बहत्तर"),
    ("tihattar", "تہتر", "तिहत्तर"),
    ("chauhattar", "چوہتر", "चौहत्तर"),
    ("pachhattar", "پچتر", "पचहत्तर"),
    ("chhihattar", "چھہتر", "छिहत्तर"),
    ("satattar", "ستتر", "सतहत्तर"),
    ("athattar", "اٹھہتر", "अठहत्तर"),
    ("unasi", "اناسی", "उनासी"),
    ("assi", "اسی", "अस्सी"),
    ("ikyasi", "اکیاسی", "इक्यासी"),
    ("bayasi", "بیاسی", "बयासी"),
    ("tirasi", "تراسی", "तिरासी"),
    ("chaurasi", "چوراسی", "चौरासी"),
    ("pachasi", "پچاسی", "पचासी"),
    ("chhiyasi", "چھیاسی", "छियासी"),
    ("sattasi", "ستاسی", "सत्तासी"),
    ("athasi", "اٹھاسی", "अठासी"),
    ("naway", "نوے", "नब्बे"),
    ("ikyanway", "اکیانوے", "इक्यानवे"),
    ("banway", "بانوے", "बानवे"),
    ("tiranway", "تریانوے", "तिरानवे"),
    ("chauranway", "چورانوے", "चौरानवे"),
    ("pachanway", "پچانوے", "पचानवे"),
    ("chhiyanway", "چھیانوے", "छियानवे"),
    ("sattanway", "ستانوے", "सत्तानवे"),
    ("atthanway", "اٹھانوے", "अट्ठानवे"),
    ("ninnanway", "ننانوے", "निन्यानवे"),
]

_ROMAN_TO_URDU_NUM_LEX: dict[str, tuple[str, str]] = {
    row[0]: (row[1], row[2]) for row in _URDU_0_TO_99
}
_ROMAN_TO_URDU_NUM_LEX.update(
    {
        "sau": ("سو", "सौ"),
        "hazaar": ("ہزار", "हज़ार"),
        "lakh": ("لاکھ", "लाख"),
        "crore": ("کروڑ", "करोड़"),
        "arab": ("ارب", "अरब"),
        "point": ("پوائنٹ", "पॉइंट"),
    }
)

# High-accuracy single-voice Urdu / mixed text preprocessor (Asad ur-PK-AsadNeural)


def _int_to_words(n: int, *, mode: str = "roman") -> list[str]:
    """Converts non-negative integer to Urdu words in 'roman' (0), 'urdu' (1), or 'deva' (2)."""
    col = 0 if mode == "roman" else (1 if mode == "urdu" else 2)
    zero_w = _URDU_0_TO_99[0][col]
    sau_w = ("sau", "سو", "सौ")[col]
    hazaar_w = ("hazaar", "ہزار", "हज़ार")[col]
    lakh_w = ("lakh", "لاکھ", "लाख")[col]
    crore_w = ("crore", "کروڑ", "करोड़")[col]

    if n == 0:
        return [zero_w]
    if n == 100:
        return [sau_w]
    if n == 1000:
        return [hazaar_w]
    if n == 100000:
        return [lakh_w]
    if n == 10000000:
        return [crore_w]

    parts: list[str] = []
    if n >= 10000000:
        parts.extend(_int_to_words(n // 10000000, mode=mode))
        parts.append(crore_w)
        n %= 10000000
    if n >= 100000:
        parts.extend(_int_to_words(n // 100000, mode=mode))
        parts.append(lakh_w)
        n %= 100000
    if n >= 1000:
        parts.extend(_int_to_words(n // 1000, mode=mode))
        parts.append(hazaar_w)
        n %= 1000
    if n >= 100:
        parts.extend(_int_to_words(n // 100, mode=mode))
        parts.append(sau_w)
        n %= 100
    if n > 0:
        parts.append(_URDU_0_TO_99[n][col])
    return parts


def number_to_urdu_words(raw_num: str, *, mode: str = "roman") -> str:
    """Converts numbers like 4000, 3639.50, 3,639.04, 100, 1000, 100000 into natural Urdu words."""
    col = 0 if mode == "roman" else (1 if mode == "urdu" else 2)
    point_w = ("point", "پوائنٹ", "पॉइंट")[col]
    minus_w = ("minus", "منفی", "माइनस")[col]

    s = re.sub(r"(?<=\d),(?=\d)", "", str(raw_num or "").strip())
    if not s:
        return ""
    neg = False
    if s.startswith("-"):
        neg = True
        s = s[1:]
    elif s.startswith("+"):
        s = s[1:]

    if "." in s:
        int_s, frac_s = s.split(".", 1)
    else:
        int_s, frac_s = s, ""

    int_s = int_s or "0"
    if not int_s.isdigit():
        return raw_num
    n_int = int(int_s)
    words = ([minus_w] if neg else []) + _int_to_words(n_int, mode=mode)

    frac_clean = re.sub(r"\D", "", frac_s)
    if frac_s != "" and frac_clean != "":
        words.append(point_w)
        for ch in frac_clean:
            words.append(_URDU_0_TO_99[int(ch)][col])
    return " ".join(words)


class PronunciationManager:
    """Applies pronunciation_dict.json, abbreviations, number->Urdu conversion & Roman->Urdu normalization for Asad."""

    def __init__(self, dict_path: str | Path | None = None) -> None:
        self.dict_path = Path(dict_path) if dict_path is not None else DEFAULT_DICT_PATH
        self._lock = threading.RLock()
        self._mtime: float | None = None
        self._entries: dict[str, dict[str, Any]] = {}
        self.reload(force=True)

    def reload(self, *, force: bool = False) -> dict[str, dict[str, Any]]:
        with self._lock:
            if not self.dict_path.exists():
                self._entries = {}
                self._mtime = None
                return {}
            try:
                cur_mtime = self.dict_path.stat().st_mtime
                if not force and self._mtime == cur_mtime and self._entries:
                    return dict(self._entries)
                raw = json.loads(self.dict_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cleaned: dict[str, dict[str, Any]] = {}
                    for k, v in raw.items():
                        if isinstance(v, dict) and v.get("say_as") is not None:
                            cleaned[str(k)] = dict(v)
                    self._entries = cleaned
                    self._mtime = cur_mtime
            except Exception:
                pass
            return dict(self._entries)

    def add_entry(self, word: str, *, say_as: str, voice: str | None = None) -> None:
        with self._lock:
            cur = self.reload(force=True)
            entry: dict[str, Any] = {"say_as": say_as}
            if voice in ("en", "ur"):
                entry["voice"] = voice
            cur[word] = entry
            self.dict_path.write_text(json.dumps(cur, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            self._entries = cur
            try:
                self._mtime = self.dict_path.stat().st_mtime
            except Exception:
                pass

    def prepare_single_voice_text(
        self,
        text: str,
        *,
        roman_map: dict[str, str],
        roman_markers: set[str] | None = None,
    ) -> str:
        """
        Prepares unified Urdu+English text for single Edge voice (ur-PK-AsadNeural):
        - Expands trading abbreviations (TP -> take profit, SL -> stop loss, XAU/USD -> gold dollar, % -> percent)
        - Applies pronunciation_dict.json overrides
        - Converts numbers to Urdu words (digit-by-digit after decimal point)
        - Transliterates Roman Urdu words to Urdu script while preserving English terms inside ONE span
        """
        _ = roman_markers
        entries = self.reload()
        lower_entries = {k.lower(): v for k, v in entries.items()}
        s = str(text or "").strip()
        if not s:
            return ""

        # 1) Normalize XAU/USD, $amounts, %
        s = re.sub(r"\bXAU/USD\b", "gold dollar", s, flags=re.IGNORECASE)
        s = re.sub(r"\$(\d[\d,.]*)", r"\1 dollars", s)
        s = re.sub(r"%", " percent ", s)

        # 2) Expand TP / SL trading abbreviations cleanly
        s = re.sub(r"\bTP\b", "take profit", s)
        s = re.sub(r"\bSL\b", "stop loss", s)

        # 3) Apply exact multi-word / numeric dictionary keys first (e.g. "4000": {"say_as": "chaar hazaar"})
        for key in sorted(entries.keys(), key=len, reverse=True):
            if len(key) <= 1 or key.lower() in ("tp", "sl", "xau/usd"):
                continue
            spec = entries[key]
            rep = str(spec["say_as"]).strip()
            if not rep:
                continue
            pattern = rf"(?<![A-Za-z0-9\u0600-\u06FF]){re.escape(key)}(?![A-Za-z0-9\u0600-\u06FF])"
            if key in s:
                s = re.sub(pattern, rep, s)

        # 3b) Convert long 6+ digit account/order IDs concisely (last 4 digits) instead of 10-word crore strings
        def _acct_id_repl(match: re.Match[str]) -> str:
            raw_lbl = (match.group(1) or "").strip().rstrip("#").strip()
            digits = match.group(2)
            tail4 = " ".join(_URDU_0_TO_99[int(ch)][1] for ch in digits[-4:])
            return f"{raw_lbl} نمبر {tail4}".strip()

        s = re.sub(r"(?:(?<=^)|(?<=\s))(account\s*#?|id\s*#?|#)(\d{6,})(?=\b)", _acct_id_repl, s, flags=re.IGNORECASE)
        s = re.sub(r"(?<![A-Za-z0-9.])(\d{7,})(?![A-Za-z0-9.])", lambda m: " ".join(_URDU_0_TO_99[int(c)][1] for c in m.group(1)[-4:]), s)

        # 4) Convert remaining numeric literals (3639, 3639.50, 4000, .04) to Urdu script words
        def _num_repl(match: re.Match[str]) -> str:
            raw = match.group(0)
            converted = number_to_urdu_words(raw, mode="urdu")
            return f" {converted} "

        s = re.sub(r"(?<![A-Za-z])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![A-Za-z])", _num_repl, s)
        s = re.sub(r"(?<!\d)\.\d+(?!\d)", _num_repl, s)
        s = re.sub(r"\s+", " ", s).strip()

        # 5) Keep one unified text string for Asad (Roman Urdu -> Urdu script; English preserved cleanly)
        out_tokens: list[str] = []
        for raw_tok in s.split():
            m = re.match(
                r"^([^\w\u0620-\u064A\u066E-\u06D3\u06D5-\u06EF\u06FA-\u06FF]*)"
                r"(.*?)"
                r"([^\w\u0620-\u064A\u066E-\u06D3\u06D5-\u06EF\u06FA-\u06FF]*)$",
                raw_tok,
            )
            lead, core, trail = m.groups() if m else ("", raw_tok, "")
            if not core:
                if out_tokens:
                    out_tokens[-1] = out_tokens[-1] + raw_tok
                continue

            core_l = core.lower()
            dict_spec = entries.get(core) or lower_entries.get(core_l)

            if re.search(r"[\u0600-\u06FF]", core):
                out_tokens.append(raw_tok.replace(",", "،"))
            elif core_l in _ROMAN_TO_URDU_NUM_LEX:
                ur_num = _ROMAN_TO_URDU_NUM_LEX[core_l][0]
                out_tokens.append(f"{lead.replace(',', '،')}{ur_num}{trail.replace(',', '،')}")
            elif core_l in roman_map and not (dict_spec and str(dict_spec.get("say_as", "")).lower() == core_l):
                ur_word = roman_map[core_l]
                out_tokens.append(f"{lead.replace(',', '،')}{ur_word}{trail.replace(',', '،')}")
            else:
                say_tok = str(dict_spec.get("say_as", core)) if (dict_spec and dict_spec.get("say_as")) else core
                out_tokens.append(f"{lead}{say_tok}{trail}")

        joined = re.sub(r"\s+", " ", " ".join(out_tokens)).strip()
        # Normalize harsh exclamation punctuation to Urdu stop (prevents Edge ur-PK-AsadNeural 1006 / NoAudioReceived)
        joined = re.sub(r"!+", "۔", joined)
        return joined

    def route_word_spans(
        self,
        text: str,
        *,
        active_voice: str = "ur-PK-AsadNeural",
        roman_map: dict[str, str],
        roman_markers: set[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Always returns a single unified span for Asad (zero multi-voice splitting)."""
        _ = active_voice
        prepared = self.prepare_single_voice_text(
            text, roman_map=roman_map, roman_markers=roman_markers
        )
        return [("ur", prepared)] if prepared else []


def trim_and_concat_pcm(
    segments: list[tuple[Any, int]],
    *,
    target_sr: int = 24000,
    silence_thresh: float = 0.004,
    edge_pad_ms: int = 16,
    crossfade_ms: int = 12,
) -> tuple[Any, int]:
    """Resamples segments cleanly, trims TTS dead-air padding, and joins with smooth crossfade (zero gap)."""
    import numpy as np  # type: ignore

    processed: list[Any] = []
    pad_samples = max(0, int(target_sr * edge_pad_ms / 1000))
    for raw_samples, src_sr in segments:
        arr = np.asarray(raw_samples, dtype=np.float32).reshape(-1)
        if len(arr) == 0:
            continue
        if int(src_sr) != target_sr:
            n_out = max(1, int(len(arr) * target_sr / float(src_sr)))
            x_old = np.linspace(0.0, 1.0, len(arr), endpoint=False)
            x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
            arr = np.interp(x_new, x_old, arr).astype(np.float32)

        idx = np.where(np.abs(arr) > silence_thresh)[0]
        if len(idx) > 0:
            s_i = max(0, int(idx[0]) - pad_samples)
            e_i = min(len(arr), int(idx[-1]) + 1 + pad_samples)
            arr = arr[s_i:e_i]
        if len(arr) > 0:
            processed.append(arr)

    if not processed:
        return np.zeros(0, dtype=np.float32), target_sr
    if len(processed) == 1:
        return processed[0], target_sr

    fade_n = max(16, int(target_sr * crossfade_ms / 1000))
    out = processed[0]
    for nxt in processed[1:]:
        n_overlap = min(fade_n, len(out) // 3, len(nxt) // 3)
        if n_overlap >= 8:
            w_out = np.linspace(1.0, 0.0, n_overlap, dtype=np.float32)
            w_in = np.linspace(0.0, 1.0, n_overlap, dtype=np.float32)
            blended = out[-n_overlap:] * w_out + nxt[:n_overlap] * w_in
            out = np.concatenate([out[:-n_overlap], blended, nxt[n_overlap:]])
        else:
            out = np.concatenate([out, nxt])
    return out.astype(np.float32), target_sr
