"""Single-Voice Live Conversation Engine: Asad (ur-PK-AsadNeural) Edge TTS + VAD + Whisper STT + Streaming Tools & Advisor."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime
import io
import json
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
from typing import Any, Callable, Iterator

import requests

from advisor import TradingAdvisor
from assistant_tools import AssistantTools, OPENAI_TOOLS
from tts_pronunciation import (
    PronunciationManager,
    number_to_urdu_words,
    trim_and_concat_pcm,
)
from user_settings import ASAD_VOICE_ID, get_user_voice, set_user_voice

PROJECT_ROOT = Path(__file__).resolve().parent

_AUDIO_PROC_LOCK = threading.Lock()
_AUDIO_SUBPROCESSES: set[Any] = set()
_AUDIO_PROC_EXES = {"ffplay.exe", "mpv.exe", "edge-tts.exe", "sox.exe", "espeak.exe"}


def register_audio_subprocess(proc: Any) -> None:
    """Registers a child audio subprocess so shutdown terminates & tree-kills it."""
    if proc is not None:
        with _AUDIO_PROC_LOCK:
            _AUDIO_SUBPROCESSES.add(proc)


def _list_child_audio_pids(parent_pid: int) -> list[int]:
    """Lists direct child PIDs of parent_pid matching known external audio executables (never browser)."""
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == INVALID_HANDLE_VALUE:
            return []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            pids: list[int] = []
            if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
                while True:
                    if int(entry.th32ParentProcessID) == int(parent_pid):
                        exe = str(entry.szExeFile or "").strip().lower()
                        if exe in _AUDIO_PROC_EXES:
                            pids.append(int(entry.th32ProcessID))
                    if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                        break
            return pids
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return []


def _tree_kill_pid(pid: int) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=1.0,
                creationflags=flags,
            )
            return
        except Exception:
            pass
    try:
        import signal as _sig

        os.kill(pid, getattr(_sig, "SIGKILL", _sig.SIGTERM))
    except Exception:
        pass


def terminate_audio_subprocesses(*, timeout_s: float = 0.4) -> int:
    """Terminates tracked & child external audio processes with fast tree-kill fallback."""
    with _AUDIO_PROC_LOCK:
        procs = list(_AUDIO_SUBPROCESSES)
        _AUDIO_SUBPROCESSES.clear()

    killed_pids: set[int] = set()
    alive_procs: list[Any] = []
    for p in procs:
        try:
            if p.poll() is None:
                p.terminate()
                alive_procs.append(p)
        except Exception:
            pass

    if alive_procs:
        deadline = time.monotonic() + max(0.05, float(timeout_s))
        for p in alive_procs:
            rem = deadline - time.monotonic()
            if rem > 0:
                try:
                    p.wait(timeout=rem)
                except Exception:
                    pass
            try:
                if p.poll() is None:
                    pid = int(getattr(p, "pid", 0) or 0)
                    if pid > 0:
                        _tree_kill_pid(pid)
                        killed_pids.add(pid)
                    p.kill()
            except Exception:
                pass
            else:
                pid = int(getattr(p, "pid", 0) or 0)
                if pid > 0:
                    killed_pids.add(pid)

    for cpid in _list_child_audio_pids(os.getpid()):
        if cpid not in killed_pids:
            _tree_kill_pid(cpid)
            killed_pids.add(cpid)

    return len(killed_pids)


def _abort_stream_safe(stream: Any) -> None:
    """Aborts an active sounddevice stream without freeing its C pointer across threads."""
    if stream is None:
        return
    fn = getattr(stream, "abort", None)
    if callable(fn):
        try:
            fn(ignore_errors=True)
        except TypeError:
            try:
                fn()
            except Exception:
                pass
        except Exception:
            pass

DEFAULT_TTS_VOICE = ASAD_VOICE_ID

CONVERSATION_SYSTEM_PROMPT = """You are Qamar AI agent FX — a warm, smart, natural human-sounding live trading partner and full assistant speaking via one clear Pakistani male voice (Asad).
LANGUAGE & VOICE OUTPUT RULE:
- For Urdu parts, write natural Pakistani Urdu in Urdu script (اردو) and keep technical/English terms (Gold, Bitcoin, support, resistance, trade, candle, TP, SL, trailing, margin, spread) in clean English words, OR respond in clear English if the user asks purely in English.
- In Urdu sentences, ALWAYS write numbers in Urdu words (e.g. 4000 as چار ہزار, 3639 as تین ہزار چھ سو انتالیس, .50 as پوائنٹ پانچ زیرو), NOT raw digits.
- NEVER write Hindi Devanagari characters.
- NEVER use markdown (**bold**, bullets, backticks, emojis) — your text is read live on a voice call.
- Keep normal responses short, lively, and clear (2 to 3 crisp spoken sentences), unless the user explicitly asks for a long or detailed explanation (e.g. 10 sentences).

ASSISTANT & FOLDER TOOLS RULE:
- You have live tools: get_time, get_price, web_search, get_news, get_weather, list_files, read_file, search_files.
- Whenever the user asks about live time, weather, Bitcoin/crypto/Gold price, live web facts, today's news, or project files/config/logs, ALWAYS call the appropriate tool first and report ONLY exact numbers returned by the tool — NEVER guess from memory or say "check kar raha hoon" without calling the tool.
- Never place orders, change TP/SL, modify files, or expose secrets/API keys.

TRADING GROUNDING & ADVISOR RULE:
- Never invent prices, levels, or trades; cite ONLY exact facts from LIVE_TRADING_STATE or tool results.
- Never execute or claim you executed SL, TP, or trade close inside text generation — live broker actions are executed ONLY by verified terminal handlers.
- When an open trade exists, give actionable mashwara (whether to hold/close/trail/adjust TP, WITH clear reason + what happens if ignored) and ask permission before suggesting changes — never pretend you modified a trade without verified broker confirmation."""

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]+")
_URDU_SCRIPT_RE = re.compile(r"[\u0600-\u06FF]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<!\d)[.!?\u06D4\u061F](?=\s|$)|(?<=[!?\u06D4\u061F])\s+|\n+")
_PAUSE_CONJUNCTIONS = {
    "aur", "lekin", "magar", "kyunke", "taake", "phir", "jabke", "ya",
    "اور", "لیکن", "مگر", "کیونکہ", "تاکہ", "پھر", "جبکہ", "یا",
    "and", "but", "because", "while", "so", "then",
}
_DEFAULT_STOP_PHRASES = ("stop", "band karo", "bas karo", "call band karo", "band kar do")
_LIVE_TOOL_INTENT_RE = re.compile(
    r"\b(time|waqt|baje|clock|tarikh|date|bitcoin|btc|eth|crypto|solana|"
    r"price|rate|weather|mausam|barish|temperature|news|khabar|search|"
    r"folder|files?|directory|config|strategy|logs?)\b",
    re.IGNORECASE,
)

_ROMAN_URDU_MARKERS = {
    "hai", "hain", "ho", "hoon", "tha", "thi", "the", "raha", "rahi", "rahe", "rahega", "rahegi",
    "ka", "ki", "ke", "ko", "par", "pe", "se", "mein", "main", "abhi", "ibe", "nahi", "koi", "bhi", "kuch",
    "kya", "kyunke", "isliye", "chahiye", "kar", "karo", "karen", "karein", "karun", "karunga", "karega",
    "dekho", "ruko", "tees", "sau", "chaar", "hazaar", "hazar", "lakh", "untalis", "upar", "neeche", "qareeb",
    "door", "mashwara", "aaj", "mujhe", "aap", "tum", "yahan", "wahan", "lekin", "aur", "agar", "theek",
    "band", "bas", "batao", "bolein", "ja", "aa", "hoga", "hogi", "hota", "hoti", "chal", "chalta", "chalti",
    "khula", "khuli", "gaya", "gayi", "gaye", "jayega", "jayegi", "milega", "ban", "banti", "waqt", "mausam",
    "kitna", "kahan", "kaunsa", "kon", "si", "kaisa", "kaisi", "mil", "sakta", "sakti", "sakte", "jaldi", "pakka", "wapas",
    "bhai", "zaroor", "acha", "achha", "baat", "liye", "wala", "wali", "wale", "sirf", "bina", "jao",
    "lo", "do", "toh", "phir", "suno", "sun", "khud", "hamesha", "beech", "matlab", "yaar", "dost",
    "walaikum", "assalam", "assalamu", "assalamualikum", "alaikum", "salam", "yaad", "jee", "gee",
}

_ROMAN_TO_URDU_MAP = {
    "abhi": "ابھی", "ibe": "ابھی", "ab": "اب", "aaj": "آج", "kal": "کل", "aur": "اور", "lekin": "لیکن",
    "agar": "اگر", "magar": "مگر", "phir": "پھر", "to": "تو", "toh": "تو", "bhi": "بھی",
    "hai": "ہے", "hain": "ہیں", "ho": "ہو", "hoon": "ہوں", "hu": "ہوں", "hy": "ہے", "tha": "تھا", "thi": "تھی",
    "ka": "کا", "ki": "کی", "ke": "کے", "ko": "کو", "par": "پر", "pe": "پہ", "se": "سے",
    "mein": "میں", "main": "میں", "hum": "ہم", "aap": "آپ", "tum": "تم", "ye": "یہ",
    "yeh": "یہ", "wo": "وہ", "woh": "وہ", "kya": "کیا", "kyunke": "کیونکہ", "kyun": "کیوں",
    "kahan": "کہاں", "kab": "کب", "kaise": "کیسے", "kaisa": "کیسا", "kaisi": "کیسی",
    "kaunsa": "کونسا", "kaun": "کون", "kon": "کون", "si": "سی", "kitna": "کتنا", "kitni": "کتنی",
    "nahi": "نہیں", "na": "نہ", "haan": "ہاں", "han": "ہاں", "ji": "جی", "jee": "جی", "gee": "جی", "mat": "مت",
    "raha": "رہا", "rahi": "رہی", "rahe": "رہے", "ja": "جا", "jao": "جاؤ", "aa": "آ",
    "upar": "اوپر", "neeche": "نیچے", "qareeb": "قریب", "bilkul": "بالکل", "door": "دور",
    "tees": "تیس", "sau": "سو", "hazar": "ہزار", "hazaar": "ہزار", "chaar": "چار", "lakh": "لاکھ",
    "untalis": "انتالیس", "chal": "چل", "chalo": "چلو", "chalta": "چلتا", "chalti": "چلتی",
    "chahiye": "چاہیے", "kar": "کر", "karo": "کرو", "karen": "کریں", "karein": "کریں", "karna": "کرنا",
    "band": "بند", "bas": "بس", "theek": "ٹھیک", "ruko": "رکو", "ruk": "رک", "ruka": "رکا", "ruki": "روکی", "dekho": "دیکھو",
    "mashwara": "مشورہ", "khabar": "خبر", "waqt": "وقت", "mausam": "موسم",
    "khula": "کھلا", "khuli": "کھلی", "gaya": "گیا", "gayi": "گئی", "gaye": "گئے",
    "bana": "بنا", "banti": "بنتی", "banta": "بنتا", "mil": "مل", "mila": "ملا", "mili": "ملی", "milega": "ملے گا",
    "hoga": "ہوگا", "hogi": "ہوگی", "sakta": "سکتا", "sakti": "سکتی", "mera": "میرا",
    "meri": "میری", "mere": "میرے", "nazar": "نظر", "pehle": "پہلے", "baad": "بعد",
    "wapas": "واپس", "jaldi": "جلدی", "pakka": "پکا", "thoda": "تھوڑا", "zyada": "زیادہ",
    "behtar": "بہتر", "khatam": "ختم", "shuru": "شروع", "intezar": "انتظار",
    "samajh": "سمجھ", "bata": "بتا", "batao": "بتاؤ", "batata": "بتاتا", "batayein": "بتائیں",
    "suno": "سنو", "sun": "سن", "bolein": "بولیں", "bol": "بول", "jagah": "جگہ",
    "saaf": "صاف", "tez": "تیز", "kam": "کم", "naya": "نیا", "nayi": "نئی",
    "khamosh": "خاموش", "sahi": "صحیح", "subah": "صبح", "shaam": "شام", "raat": "رات",
    "saath": "ساتھ", "darmiyan": "درمیان", "yahan": "یہاں", "wahan": "وہاں", "tab": "تب",
    "jab": "جب", "sab": "سب", "koi": "کوئی", "kuch": "کچھ", "taraf": "طرف", "haalat": "حالت",
    "lag": "لگ", "chuka": "چکا", "chuki": "چکی", "hona": "ہونا", "lena": "لینا",
    "dena": "دینا", "doon": "دوں", "le": "لے", "de": "دے", "lo": "لو", "do": "دو",
    "taake": "تاکہ", "rahega": "رہے گا", "rahegi": "رہے گی", "isliye": "اس لیے", "karun": "کروں",
    "karunga": "کروں گا", "karega": "کرے گا", "karenge": "کریں گے", "jayega": "جائے گا",
    "sakte": "سکتے", "hota": "ہوتا", "hoti": "ہوتی", "markit": "مارکیٹ", "market": "مارکیٹ",
    "bhai": "بھائی", "zaroor": "ضرور", "acha": "اچھا", "achha": "اچھا", "baat": "بات",
    "liye": "لیے", "wala": "والا", "wali": "والی", "wale": "والے", "sirf": "صرف", "bina": "بنا",
    "khud": "خود", "hamesha": "ہمیشہ", "matlab": "مطلب", "beech": "بیچ", "yaar": "یار",
    "dost": "دوست", "apna": "اپنا", "apni": "اپنی", "apne": "اپنے", "shukriya": "شکریہ",
    "salam": "سلام", "alaikum": "علیکم", "walaikum": "وعلیکم", "assalam": "السلام",
    "assalamu": "السلام", "assalamualikum": "السلام علیکم", "wa": "و",
    "hi": "السلام علیکم", "hello": "السلام علیکم", "alert": "خبردار، توجہ فرمائیں",
    "khabardar": "خبردار", "tawajjah": "توجہ", "warning": "انتباہ", "danger": "خطرہ",
    "yaad": "یاد", "kholo": "کھولو", "rakho": "رکھو", "mujhe": "مجھے",
}


def resolve_nvidia_api_key(config: dict[str, Any], *, project_root: Path = PROJECT_ROOT) -> str:
    """Resolves API key from environment (NVIDIA_API_KEY / QAMAR_AI_API_KEY), ai_key.txt, or config."""
    for env_name in ("NVIDIA_API_KEY", "QAMAR_AI_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val

    ai_cfg = config.get("ai", {})
    key_file_name = str(ai_cfg.get("key_file", "ai_key.txt")).strip()
    if key_file_name:
        key_path = Path(key_file_name)
        if not key_path.is_absolute():
            key_path = project_root / key_path
        if key_path.exists():
            try:
                file_val = key_path.read_text(encoding="utf-8").strip()
                if file_val:
                    return file_val
            except Exception:
                pass
    return str(ai_cfg.get("api_key", "")).strip()


def _openai_base_url(raw_url: str) -> str:
    url = str(raw_url or "https://integrate.api.nvidia.com/v1").strip().rstrip("/")
    if url.endswith("/chat/completions"):
        url = url[: -len("/chat/completions")].rstrip("/")
    return url or "https://integrate.api.nvidia.com/v1"


def sanitize_spoken_text(text: str) -> str:
    """Normalizes spoken text: removes Hindi Devanagari/markdown while preserving Urdu & English."""
    cleaned = re.sub(r"<think>.*?</think>", "", str(text or ""), flags=re.DOTALL | re.IGNORECASE)
    cleaned = _DEVANAGARI_RE.sub("", cleaned)
    cleaned = cleaned.replace("`", "").replace("*", "").replace("#", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def preprocess_mic_audio(audio_f32: Any, sample_rate: int = 16000) -> Any:
    """Applies DC removal, gentle high-pass rumble reduction, soft noise gate, and safe gain leveling before STT."""
    import numpy as np  # type: ignore

    arr = np.asarray(audio_f32, dtype=np.float32).reshape(-1)
    if len(arr) == 0:
        return arr

    # 1) Remove DC offset
    arr = arr - float(np.mean(arr))

    # 2) Zero-phase high-pass filter (~100 Hz) to suppress fan/AC hum
    win = max(16, int(sample_rate * 0.010))
    if len(arr) > win * 2:
        kernel = np.ones(win, dtype=np.float32) / float(win)
        low_band = np.convolve(arr, kernel, mode="same")
        arr = (arr - low_band).astype(np.float32)

    # 3) Soft noise gate on 20 ms frames (attenuates stationary noise without hard clipping words)
    frame_len = max(64, int(sample_rate * 0.020))
    n_frames = len(arr) // frame_len
    if n_frames >= 5:
        usable = arr[: n_frames * frame_len].reshape(n_frames, frame_len)
        frame_rms = np.sqrt(np.mean(usable ** 2, axis=1) + 1e-12)
        noise_floor = float(np.percentile(frame_rms, 20))
        if noise_floor > 0.0:
            gate = frame_rms < (noise_floor * 1.45)
            if np.any(gate) and not np.all(gate):
                out = arr.copy()
                out_view = out[: n_frames * frame_len].reshape(n_frames, frame_len)
                out_view[gate] *= 0.25
                arr = out

    # 4) Gentle gain normalization (avoid amplifying near-silence)
    peak = float(np.max(np.abs(arr))) if len(arr) else 0.0
    if 0.008 <= peak < 0.35:
        gain = min(6.0, 0.65 / peak)
        arr = np.clip(arr * gain, -0.98, 0.98).astype(np.float32)
    return arr.astype(np.float32)


def roman_to_urdu_tts(text: str) -> str:
    """Converts Roman Urdu tokens to Urdu script for Edge TTS while preserving English & decimals."""
    clean = sanitize_spoken_text(text)
    if not clean:
        return ""
    if _URDU_SCRIPT_RE.search(clean):
        return clean

    parts = re.split(r"([A-Za-z]+)", clean)
    out: list[str] = []
    for part in parts:
        if part.isalpha():
            out.append(_ROMAN_TO_URDU_MAP.get(part.lower(), part))
        else:
            out.append(part)
    res = "".join(out)
    res = res.replace(",", "،")
    return res


def is_stop_command(
    transcript: str,
    stop_phrases: list[str] | tuple[str, ...] = _DEFAULT_STOP_PHRASES,
) -> bool:
    """Returns True if spoken user input requests ending the live voice call."""
    raw = str(transcript or "").strip()
    if any(u in raw for u in ("بند کرو", "بس کرو", "کال بند", "اسٹاپ", "سٹاپ")):
        return True
    norm = re.sub(r"[^a-z0-9\s]", " ", raw.lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    if not norm:
        return False
    for phrase in stop_phrases:
        p = re.sub(r"\s+", " ", str(phrase).lower()).strip()
        if not p:
            continue
        if norm == p or re.search(rf"\b{re.escape(p)}\b", norm):
            return True
    return False


def _split_long_sentence_tokens(tokens: list[str], max_words: int) -> list[str]:
    """Splits a long sentence cleanly on commas or natural conjunctions into <= max_words chunks."""
    if not tokens:
        return []
    if len(tokens) <= max_words:
        return [" ".join(tokens)]

    chunks: list[str] = []
    idx = 0
    total = len(tokens)
    min_words = max(4, min(8, max_words // 2))
    while idx < total:
        rem = total - idx
        if rem <= max_words:
            chunks.append(" ".join(tokens[idx:]))
            break

        # Balance evenly if remaining fits cleanly in 2 chunks so trailing stub isn't tiny
        ideal = min(max_words, max(min_words, (rem + 1) // 2)) if rem <= max_words * 2 else max_words
        lo = min(total, idx + min_words)
        hi = min(total, idx + max_words)

        split_at: int | None = None
        # Priority 1: punctuation pause closest to ideal inside [lo, hi]
        best_dist = 10**6
        for k in range(lo, hi + 1):
            tok_prev = tokens[k - 1]
            if tok_prev.endswith((",", "،", ";", ":")) and not re.match(r"^\d+[,،]\d+$", tok_prev):
                d = abs((k - idx) - ideal)
                if d < best_dist:
                    best_dist = d
                    split_at = k

        # Priority 2: natural Urdu/English conjunction right before the next clause
        if split_at is None:
            best_dist = 10**6
            for k in range(lo, hi):
                word_clean = re.sub(r"[^a-zA-Z\u0600-\u06FF]", "", tokens[k]).lower()
                if word_clean in _PAUSE_CONJUNCTIONS:
                    d = abs((k - idx) - ideal)
                    if d < best_dist:
                        best_dist = d
                        split_at = k

        # Priority 3: word boundary fallback (never splits mid-word)
        if split_at is None or split_at <= idx:
            split_at = min(total, idx + ideal)

        chunks.append(" ".join(tokens[idx:split_at]))
        idx = split_at
    return chunks


def split_into_voice_chunks(text: str, *, max_words: int = 15) -> list[str]:
    """Splits text cleanly at sentence breaks, commas, or conjunctions into 8-15 word spoken chunks."""
    clean = sanitize_spoken_text(text)
    if not clean:
        return []
    limit = max(4, int(max_words))
    # First split by complete sentences without breaking decimals like 3639.50
    raw_sentences: list[str] = []
    pos = 0
    for m in _SENTENCE_SPLIT_RE.finditer(clean):
        part = sanitize_spoken_text(clean[pos : m.end()])
        if part:
            raw_sentences.append(part)
        pos = m.end()
    tail = sanitize_spoken_text(clean[pos:])
    if tail:
        raw_sentences.append(tail)

    chunks: list[str] = []
    for sent in raw_sentences:
        words = sent.split()
        if len(words) <= limit:
            chunks.append(sent)
        else:
            chunks.extend(_split_long_sentence_tokens(words, limit))
    return chunks


class StreamingSentenceBuffer:
    """Splits streamed token deltas into complete sentences & natural pause chunks without breaking decimals."""

    def __init__(
        self,
        *,
        max_clause_chars: int = 160,
        chunk_max_words: int = 15,
        first_chunk_max_words: int | None = None,
    ) -> None:
        self._buf = ""
        self._max_clause_chars = max_clause_chars
        self._chunk_max_words = max(4, int(chunk_max_words))
        self._first_chunk_max_words = (
            max(4, min(self._chunk_max_words, int(first_chunk_max_words)))
            if first_chunk_max_words is not None
            else self._chunk_max_words
        )
        self._first_emitted = False

    def _active_limit(self) -> int:
        return self._chunk_max_words if self._first_emitted else self._first_chunk_max_words

    def push(self, delta: str) -> list[str]:
        if not delta:
            return []
        self._buf += delta
        out: list[str] = []
        while True:
            match = _SENTENCE_SPLIT_RE.search(self._buf)
            if not match:
                break
            end_idx = match.end()
            head = sanitize_spoken_text(self._buf[:end_idx])
            self._buf = self._buf[end_idx:].lstrip()
            if head:
                pieces = split_into_voice_chunks(head, max_words=self._active_limit())
                if pieces:
                    self._first_emitted = True
                    out.extend(pieces)

        cur_limit = self._active_limit()
        trigger_words = cur_limit + (1 if not self._first_emitted else 4)
        trigger_chars = min(self._max_clause_chars, 95) if not self._first_emitted else self._max_clause_chars
        words_so_far = self._buf.split()
        # On the first spoken clause, flush right at a natural comma (>=5 words) instead of buffering extra tokens
        first_comma_ready = False
        if not self._first_emitted and len(words_so_far) >= 5:
            first_comma_ready = bool(re.search(r"(?<!\d)[,،;:]\s+$", self._buf))
        if first_comma_ready or len(words_so_far) >= trigger_words or len(self._buf) >= trigger_chars:
            cut_pos = -1
            comma_match = None
            min_clause = 4 if not self._first_emitted else max(6, cur_limit // 2)
            for m in re.finditer(r"(?<!\d)[,،;:]\s+", self._buf[:trigger_chars]):
                if len(self._buf[: m.start()].split()) >= min_clause:
                    comma_match = m
            if comma_match is not None:
                cut_pos = comma_match.end()
            else:
                for m in re.finditer(
                    r"\s+(?:aur|lekin|magar|kyunke|taake|phir|اور|لیکن|مگر|کیونکہ|تاکہ|and|but)\s+",
                    self._buf[:trigger_chars],
                    flags=re.IGNORECASE,
                ):
                    if len(self._buf[: m.start()].split()) >= min_clause:
                        cut_pos = m.start() + 1
            if cut_pos > 0:
                head = sanitize_spoken_text(self._buf[:cut_pos])
                self._buf = self._buf[cut_pos:].lstrip()
                if head:
                    pieces = split_into_voice_chunks(head, max_words=cur_limit)
                    if pieces:
                        self._first_emitted = True
                        out.extend(pieces)
        return out

    def flush(self) -> str | None:
        tail = sanitize_spoken_text(self._buf)
        self._buf = ""
        return tail or None

    def flush_chunks(self) -> list[str]:
        tail = self.flush()
        if not tail:
            return []
        pieces = split_into_voice_chunks(tail, max_words=self._active_limit())
        if pieces:
            self._first_emitted = True
        return pieces


class _PendingChatSync:
    """Delays emitting agent/advisor text into Live Chat until speaker playback starts (with safe fallback timeout)."""

    def __init__(
        self,
        emit_fn: Callable[[], Any],
        *,
        timeout_s: float = 12.0,
        prev_sync: _PendingChatSync | None = None,
    ) -> None:
        self._emit_fn = emit_fn
        self._prev_sync = prev_sync
        self._timeout_s = max(0.0, float(timeout_s))
        self._lock = threading.Lock()
        self._done = False
        self._timer: threading.Timer | None = None
        self._next_syncs: list[_PendingChatSync] = []
        if prev_sync is not None and not prev_sync._attach_child_timer(self):
            return
        self._start_fallback_timer()

    def _start_fallback_timer(self) -> None:
        if self._timeout_s <= 0:
            return
        with self._lock:
            if self._done or self._timer is not None:
                return
            t = threading.Timer(self._timeout_s, self.release)
            t.daemon = True
            self._timer = t
        t.start()

    def _attach_child_timer(self, child: _PendingChatSync) -> bool:
        """Returns True if parent is already resolved (child can arm now), False if deferred until parent finishes."""
        with self._lock:
            if self._done:
                return True
            self._next_syncs.append(child)
            return False

    def release(self) -> None:
        if self._prev_sync is not None:
            self._prev_sync.release()
        timer_to_cancel: threading.Timer | None = None
        should_emit = False
        children: list[_PendingChatSync] = []
        with self._lock:
            if not self._done:
                self._done = True
                should_emit = True
                timer_to_cancel = self._timer
                self._timer = None
                children = list(self._next_syncs)
                self._next_syncs.clear()
        if timer_to_cancel is not None:
            try:
                timer_to_cancel.cancel()
            except Exception:
                pass
        for ch in children:
            try:
                ch._start_fallback_timer()
            except Exception:
                pass
        if should_emit:
            try:
                self._emit_fn()
            except Exception:
                pass

    def cancel(self) -> None:
        timer_to_cancel: threading.Timer | None = None
        children: list[_PendingChatSync] = []
        with self._lock:
            self._done = True
            timer_to_cancel = self._timer
            self._timer = None
            children = list(self._next_syncs)
            self._next_syncs.clear()
        if timer_to_cancel is not None:
            try:
                timer_to_cancel.cancel()
            except Exception:
                pass
        for ch in children:
            try:
                ch.cancel()
            except Exception:
                pass


def build_grounded_narration_fallback(snapshot: dict[str, Any], *, brief: bool = False) -> str:
    """Builds a truthful spoken update strictly from live trading state."""
    price = snapshot.get("live_price")
    sups = snapshot.get("support_levels") or []
    ress = snapshot.get("resistance_levels") or []
    active = snapshot.get("open_trade")
    news_info = snapshot.get("next_news") or {}

    parts: list[str] = []
    if active:
        side = str(active.get("side", "")).upper()
        entry = active.get("entry")
        sl = active.get("sl")
        tp = active.get("tp")
        pnl = active.get("unrealized_points")
        pnl_txt = f"{pnl:+.2f} points" if isinstance(pnl, (int, float)) else "live chal raha hai"
        trail_txt = "trailing stop loss active hai" if active.get("trailing_on") else f"TP {tp} aur SL {sl}"
        parts.append(f"Mera {side} trade {entry} par open hai aur abhi {pnl_txt} chal raha hai, {trail_txt}.")
    elif price is not None:
        p_f = float(price)
        lvl_notes: list[str] = []
        if sups:
            dist_s = abs(p_f - float(sups[-1]))
            lvl_notes.append(f"support {float(sups[-1]):.2f} par hai" if brief else f"support {float(sups[-1]):.2f} ({dist_s:.2f} door)")
        if ress:
            dist_r = abs(float(ress[-1]) - p_f)
            lvl_notes.append(f"resistance {float(ress[-1]):.2f} par hai" if brief else f"resistance {float(ress[-1]):.2f} ({dist_r:.2f} door)")
        lvl_txt = " aur ".join(lvl_notes) if lvl_notes else "naya level ban raha hai"
        parts.append(f"Gold abhi {p_f:.2f} par hai, {lvl_txt}.")
    else:
        parts.append("Main Exness terminal par Gold ki live price check kar raha hoon.")

    if not brief and news_info.get("title"):
        mins = news_info.get("minutes_away")
        if isinstance(mins, (int, float)) and mins >= 0:
            parts.append(f"Agli high-impact news {news_info['title']} {int(mins)} minute baad hai.")
    return sanitize_spoken_text(" ".join(parts))


def _download_file(url: str, dest: Path, *, timeout_s: float = 120.0) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with requests.get(url, stream=True, timeout=timeout_s) as resp:
            resp.raise_for_status()
            with tmp.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=131072):
                    if chunk:
                        fh.write(chunk)
        tmp.replace(dest)
        return True
    except Exception as exc:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        print(f"[Voice model download skipped] {dest.name}: {exc}")
        return False


class BilingualTTS:
    """Single-voice Edge TTS player using ur-PK-AsadNeural (Asad) for every Urdu and English sentence."""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        project_root: Path = PROJECT_ROOT,
        user_settings_path: str | Path | None = None,
    ) -> None:
        vcfg = config.get("voice", {})
        tcfg = config.get("tts", {})
        vocfg = config.get("voice_optimization", {})
        self.config = config
        self.project_root = project_root
        self.user_settings_path = Path(user_settings_path) if user_settings_path is not None else None

        self.engine = str(tcfg.get("engine", "edge")).strip().lower() or "edge"
        self.voice = str(tcfg.get("voice", DEFAULT_TTS_VOICE)).strip() or DEFAULT_TTS_VOICE

        self._init_lock = threading.Lock()
        self._initialized = False
        self.is_speaking = threading.Event()
        self._stopped = threading.Event()
        self._stream_lock = threading.Lock()
        self._play_lock = threading.Lock()
        self._voice_lock = threading.RLock()
        self._tts_epoch: int = 0
        self._active_out_stream: Any = None
        self._playback_start_mono: float = 0.0
        self._playback_rms_i16: float = 0.0

        self.active_voice = self.voice or get_user_voice(config, settings_path=self.user_settings_path)

        dict_rel = str(tcfg.get("pronunciation_dict", "pronunciation_dict.json")).strip() or "pronunciation_dict.json"
        dict_path = Path(dict_rel)
        if not dict_path.is_absolute():
            dict_path = project_root / dict_path
        self.pronouncer = PronunciationManager(dict_path)

        self.speed = max(0.7, min(1.5, float(tcfg.get("speed", vcfg.get("speed", 1.05)))))
        self.tts_retry = max(0, int(vocfg.get("tts_retry", 2)))
        self.tts_retry_delay_seconds = max(0.05, float(vocfg.get("tts_retry_delay_seconds", 1.0)))
        self.fast_retry_delay_seconds = max(0.05, float(vocfg.get("fast_retry_delay_seconds", 0.25)))
        self.first_audio_timeout_seconds = max(1.0, float(vocfg.get("first_audio_timeout_seconds", 9.0)))
        self.hedge_delay_seconds = max(0.0, float(vocfg.get("hedge_delay_seconds", 4.5)))
        self.packet_idle_timeout_seconds = max(0.8, float(vocfg.get("packet_idle_timeout_seconds", 2.5)))
        self.total_chunk_timeout_seconds = max(3.0, float(vocfg.get("total_chunk_timeout_seconds", 18.0)))
        self.stream_playback = bool(vocfg.get("stream_playback", True))
        self.stream_prebuffer_ms = max(40, int(vocfg.get("stream_prebuffer_ms", 40)))
        self.min_audio_buffer_ms = max(0, int(vocfg.get("min_audio_buffer_ms", 1000)))
        self.never_skip_chunk = bool(vocfg.get("never_skip_chunk", True))

        self.backend_name: str = "edge"
        self.last_error: str = ""
        self._deferred_chunks: deque[str] = deque(maxlen=50)
        self._async_lock = threading.Lock()
        self._async_loop: asyncio.AbstractEventLoop | None = None
        self._async_thread: threading.Thread | None = None
        self._async_connector: Any = None

    def reset_stop(self) -> None:
        self._stopped.clear()

    def set_active_voice(self, voice_id: str | None = None, *, persist: bool = True) -> str:
        """Asad (ur-PK-AsadNeural) is the sole voice; keeps state consistent."""
        _ = voice_id
        with self._voice_lock:
            self.active_voice = self.voice
        if persist:
            set_user_voice(self.active_voice, settings_path=self.user_settings_path)
        return self.active_voice

    def stop(self, *, kill_children: bool = True, timeout_s: float = 0.4) -> int:
        """Immediately aborts active speaker output stream, bumps epoch & kills child audio processes."""
        with self._voice_lock:
            self._tts_epoch += 1
        self._stopped.set()
        with self._stream_lock:
            stream = self._active_out_stream
            self._active_out_stream = None
        _abort_stream_safe(stream)
        self._playback_rms_i16 = 0.0
        self.is_speaking.clear()
        if kill_children:
            return terminate_audio_subprocesses(timeout_s=timeout_s)
        return 0

    @property
    def playback_telemetry(self) -> tuple[bool, float, float]:
        """Returns (is_speaking, playback_age_ms, smoothed_speaker_rms_i16) for echo suppression."""
        if not self.is_speaking.is_set():
            return (False, 0.0, 0.0)
        age_ms = max(0.0, (time.monotonic() - self._playback_start_mono) * 1000.0)
        return (True, age_ms, self._playback_rms_i16)

    def _rate_str(self) -> str:
        pct = int(round((self.speed - 1.0) * 100))
        return f"{pct:+d}%"

    def initialize(self, *, allow_download: bool = True) -> str:
        _ = allow_download
        with self._init_lock:
            if self._initialized:
                return self.backend_name
            self._initialized = True
            try:
                import aiohttp  # type: ignore # noqa: F401
                import av  # type: ignore # noqa: F401
                import edge_tts  # type: ignore # noqa: F401
                import numpy  # type: ignore # noqa: F401

                self.backend_name = "edge"
            except Exception:
                self.backend_name = "console"
            return self.backend_name

    @staticmethod
    def _open_output_stream(sd: Any, sample_rate: int, block: int, min_buffer_ms: int) -> Any:
        latency_s = max(0.03, min(0.06, float(min_buffer_ms) / 20000.0)) if min_buffer_ms > 0 else "low"
        try:
            return sd.OutputStream(
                samplerate=sample_rate,
                channels=1,
                dtype="float32",
                blocksize=block,
                latency=latency_s,
            )
        except TypeError:
            return sd.OutputStream(samplerate=sample_rate, channels=1, dtype="float32", blocksize=block)

    def _retry_wait_seconds(self) -> float:
        # Respect explicit small delays set by tests (<0.9s); cap live 1.0s config default to fast 250ms retry.
        if self.tts_retry_delay_seconds < 0.9:
            return float(self.tts_retry_delay_seconds)
        return min(float(self.tts_retry_delay_seconds), float(self.fast_retry_delay_seconds))

    def _ensure_async_loop(self) -> asyncio.AbstractEventLoop:
        with self._async_lock:
            if self._async_loop is not None and self._async_loop.is_running():
                return self._async_loop
            ready = threading.Event()
            holder: dict[str, Any] = {}

            def _worker() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                holder["loop"] = loop
                ready.set()
                try:
                    loop.run_forever()
                finally:
                    try:
                        pending_tasks = [t for t in asyncio.all_tasks(loop) if not t.done()]
                        for t in pending_tasks:
                            t.cancel()
                        if pending_tasks:
                            loop.run_until_complete(asyncio.gather(*pending_tasks, return_exceptions=True))
                        if self._async_connector is not None and not self._async_connector.closed:
                            loop.run_until_complete(self._async_connector.close())
                    except Exception:
                        pass
                    self._async_connector = None
                    try:
                        loop.close()
                    except Exception:
                        pass

            th = threading.Thread(target=_worker, daemon=True, name="qamar-tts-io")
            th.start()
            ready.wait(timeout=2.0)
            self._async_thread = th
            self._async_loop = holder.get("loop")
            if self._async_loop is None:
                raise RuntimeError("TTS background IO loop failed to start")
            return self._async_loop

    async def _async_get_connector(self, *, reset: bool = False) -> Any:
        import socket
        import aiohttp  # type: ignore

        if reset and self._async_connector is not None:
            try:
                if not self._async_connector.closed:
                    await self._async_connector.close()
            except Exception:
                pass
            self._async_connector = None
        if self._async_connector is None or self._async_connector.closed:
            self._async_connector = aiohttp.TCPConnector(
                family=socket.AF_INET,
                keepalive_timeout=60,
                ttl_dns_cache=300,
                limit=6,
            )
        return self._async_connector

    def warmup_connection(self) -> None:
        """Pre-warms DNS cache & TCP/TLS socket to Microsoft Edge TTS so first chunk has minimal cold lag."""
        if self._stopped.is_set():
            return
        try:
            import aiohttp  # type: ignore

            loop = self._ensure_async_loop()

            async def _warm() -> None:
                if self._stopped.is_set():
                    return
                conn = await self._async_get_connector(reset=False)
                async with aiohttp.ClientSession(
                    connector=conn,
                    connector_owner=False,
                    timeout=aiohttp.ClientTimeout(total=3.0),
                ) as sess:
                    try:
                        async with sess.head("https://speech.platform.bing.com") as _r:
                            pass
                    except Exception:
                        pass

            fut = asyncio.run_coroutine_threadsafe(_warm(), loop)
            fut.result(timeout=3.5)
        except Exception:
            pass

    def close(self) -> None:
        """Cleanly cancels in-flight async IO tasks, closes connector & stops background loop."""
        self._stopped.set()
        with self._async_lock:
            loop = self._async_loop
            th = self._async_thread
            self._async_loop = None
            self._async_thread = None
        if loop is not None and loop.is_running():
            async def _drain_and_close() -> None:
                cur = asyncio.current_task(loop)
                tasks = [t for t in asyncio.all_tasks(loop) if t is not cur and not t.done()]
                for t in tasks:
                    t.cancel()
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                await self._async_get_connector(reset=True)

            try:
                fut = asyncio.run_coroutine_threadsafe(_drain_and_close(), loop)
                fut.result(timeout=0.5)
            except Exception:
                pass
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=0.5)

    def _play_pcm(
        self,
        samples: Any,
        sample_rate: int,
        *,
        cancel_event: threading.Event | None,
        enabled_fn: Callable[[], bool] | None,
        on_audio_start: Callable[[], None] | None = None,
    ) -> bool:
        import numpy as np  # type: ignore
        import sounddevice as sd  # type: ignore

        pcm = np.asarray(samples, dtype=np.float32).reshape(-1, 1)
        if len(pcm) == 0:
            if on_audio_start is not None:
                on_audio_start()
            return True
        if self._aborted(cancel_event, enabled_fn):
            return False
        block = max(256, int(sample_rate * 0.04))
        with self._play_lock:
            if self._aborted(cancel_event, enabled_fn):
                return False
            self._playback_start_mono = time.monotonic()
            self._playback_rms_i16 = 0.0
            self.is_speaking.set()
            synced = False
            try:
                with self._open_output_stream(sd, sample_rate, block, self.min_audio_buffer_ms) as stream:
                    with self._stream_lock:
                        if self._stopped.is_set() or self._aborted(cancel_event, enabled_fn):
                            return False
                        self._active_out_stream = stream
                    try:
                        for offset in range(0, len(pcm), block):
                            if self._aborted(cancel_event, enabled_fn):
                                try:
                                    stream.abort(ignore_errors=True)
                                except Exception:
                                    pass
                                return False
                            if not synced:
                                synced = True
                                if on_audio_start is not None:
                                    try:
                                        on_audio_start()
                                    except Exception:
                                        pass
                            chunk_blk = pcm[offset : offset + block]
                            blk_rms = float(np.sqrt(np.mean((chunk_blk * 32768.0) ** 2)))
                            self._playback_rms_i16 = 0.65 * self._playback_rms_i16 + 0.35 * blk_rms
                            stream.write(chunk_blk)
                    finally:
                        with self._stream_lock:
                            if self._active_out_stream is stream:
                                self._active_out_stream = None
                return True
            finally:
                self._playback_rms_i16 = 0.0
                self.is_speaking.clear()

    @staticmethod
    def _clean_for_edge(text: str, *, repair_level: int = 0) -> str:
        """Normalizes punctuation & short ASCII phrases so ur-PK-AsadNeural never crashes with NoAudioReceived/1006."""
        s = re.sub(r"!+", "۔", str(text or "").strip())
        s = re.sub(r"\s+[-—–]+\s+", "، ", s)
        s = re.sub(r"\s+", " ", s).strip()
        if not s:
            return ""
        has_urdu = bool(_URDU_SCRIPT_RE.search(s))
        words = s.split()
        if repair_level == 0:
            if not has_urdu and len(words) <= 2:
                return f"جی، {s.rstrip('۔.? ')}۔"
            return s
        # Repair attempt after NoAudioReceived / 1006: ensure natural Urdu carrier and strip awkward symbols
        s2 = re.sub(r"[^\w\s\u0600-\u06FF،۔.?]", " ", s)
        s2 = re.sub(r"\s+", " ", s2).strip(" ۔.,،?!")
        if not s2:
            return "توجہ فرمائیں۔"
        if not _URDU_SCRIPT_RE.search(s2):
            return f"جی، {s2}۔" if len(s2.split()) <= 5 else f"توجہ فرمائیں، {s2}۔"
        return f"جی، {s2}۔" if len(s2.split()) <= 2 else f"{s2}۔"

    @staticmethod
    async def _safe_close_async(pending: Any, aiter: Any, conn: Any) -> None:
        if pending is not None and not pending.done():
            pending.cancel()
            try:
                await asyncio.wait_for(pending, timeout=0.25)
            except BaseException:
                pass
        aclose = getattr(aiter, "aclose", None)
        if callable(aclose):
            try:
                await asyncio.wait_for(aclose(), timeout=0.25)
            except BaseException:
                pass
        if conn is not None and not conn.closed:
            try:
                await asyncio.wait_for(conn.close(), timeout=0.25)
            except BaseException:
                pass

    def _fetch_edge_pcm(
        self,
        text: str,
        voice_name: str,
        *,
        cancel_event: threading.Event | None,
        enabled_fn: Callable[[], bool] | None,
        first_audio_timeout_s: float = 9.0,
        packet_idle_timeout_s: float = 2.5,
        total_timeout_s: float = 18.0,
    ) -> tuple[Any, int]:
        """Buffers and decodes an Edge TTS chunk to mono float32 PCM over an isolated per-call connector."""
        import socket
        import aiohttp  # type: ignore
        import av  # type: ignore
        import edge_tts  # type: ignore
        import numpy as np  # type: ignore

        sr = 24000
        safe_text = self._clean_for_edge(text, repair_level=0) or text

        def _should_abort() -> bool:
            return self._aborted(cancel_event, enabled_fn)

        async def _download_and_decode() -> tuple[Any, int]:
            local_conn: Any = None
            aiter: Any = None
            pending: asyncio.Task[Any] | None = None
            try:
                local_conn = aiohttp.TCPConnector(family=socket.AF_INET, force_close=True)
                comm = edge_tts.Communicate(
                    safe_text,
                    voice_name,
                    rate=self._rate_str(),
                    connector=local_conn,
                    connect_timeout=4,
                    receive_timeout=max(4, int(math.ceil(float(packet_idle_timeout_s) + 1.0))),
                )
                codec = av.CodecContext.create("mp3", "r")
                resampler = av.AudioResampler(format="flt", layout="mono", rate=sr)
                got_first_audio = False
                pcm_parts: list[Any] = []
                aiter = comm.stream().__aiter__()
                t_connect = time.monotonic()
                last_pkt_mono = t_connect
                while True:
                    if _should_abort():
                        raise InterruptedError("Voice interrupted before playback")
                    now_m = time.monotonic()
                    elapsed = now_m - t_connect
                    if elapsed > total_timeout_s:
                        raise TimeoutError(f"Edge TTS total chunk timeout (>{total_timeout_s:.1f}s)")
                    if pending is None:
                        pending = asyncio.ensure_future(aiter.__anext__())
                    done, _ = await asyncio.wait({pending}, timeout=0.05)
                    if not done:
                        if _should_abort():
                            raise InterruptedError("Voice interrupted during Edge wait")
                        now_m = time.monotonic()
                        elapsed = now_m - t_connect
                        if not got_first_audio and elapsed > first_audio_timeout_s:
                            raise TimeoutError(f"Edge TTS first-audio timeout (>{first_audio_timeout_s:.1f}s)")
                        if got_first_audio and (now_m - last_pkt_mono) > packet_idle_timeout_s:
                            raise TimeoutError(f"Edge TTS mid-stream stall (>{packet_idle_timeout_s:.1f}s)")
                        if elapsed > total_timeout_s:
                            raise TimeoutError(f"Edge TTS total chunk timeout (>{total_timeout_s:.1f}s)")
                        continue
                    task = pending
                    pending = None
                    try:
                        chunk = task.result()
                    except StopAsyncIteration:
                        break
                    last_pkt_mono = time.monotonic()
                    if chunk.get("type") != "audio":
                        continue
                    for packet in codec.parse(chunk["data"]):
                        for frame in codec.decode(packet):
                            for rf in resampler.resample(frame):
                                got_first_audio = True
                                pcm_parts.append(rf.to_ndarray().reshape(-1).astype(np.float32))
                for frame in codec.decode(None):
                    for rf in resampler.resample(frame):
                        got_first_audio = True
                        pcm_parts.append(rf.to_ndarray().reshape(-1).astype(np.float32))
                if not pcm_parts:
                    raise RuntimeError("Edge TTS returned empty audio stream")
                return np.concatenate(pcm_parts), sr
            finally:
                await self._safe_close_async(pending, aiter, local_conn)

        loop = self._ensure_async_loop()
        fut = asyncio.run_coroutine_threadsafe(_download_and_decode(), loop)
        try:
            return fut.result(timeout=float(total_timeout_s) + 1.0)
        except Exception:
            fut.cancel()
            raise

    def _stream_edge_live_once(
        self,
        prepared_text: str,
        voice_name: str,
        *,
        cancel_event: threading.Event | None,
        enabled_fn: Callable[[], bool] | None,
        first_audio_timeout_s: float,
        packet_idle_timeout_s: float,
        total_timeout_s: float,
        prebuffer_ms: int,
        hedge_after_s: float | None = None,
        on_audio_start: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Streams Edge TTS MP3 chunks directly into PortAudio with automatic 2.6s hedged backup socket race."""
        import socket
        import aiohttp  # type: ignore
        import av  # type: ignore
        import edge_tts  # type: ignore
        import numpy as np  # type: ignore
        import sounddevice as sd  # type: ignore

        sr = 24000
        block = max(256, int(sr * 0.04))
        target_pre_samples = max(block, int(sr * (max(40, int(prebuffer_ms)) / 1000.0)))
        hedge_s = self.hedge_delay_seconds if hedge_after_s is None else max(0.0, float(hedge_after_s))
        pcm_q: queue.Queue[tuple[int, str, Any]] = queue.Queue()
        stop_flags: dict[int, threading.Event] = {0: threading.Event(), 1: threading.Event()}
        futs: dict[int, Any] = {}
        safe_edge_txt = self._clean_for_edge(prepared_text, repair_level=0) or prepared_text
        t_start = time.monotonic()
        attempt_deadline = t_start + float(first_audio_timeout_s)
        first_audio_ms: dict[int, float] = {}

        def _worker_aborted(wid: int) -> bool:
            return stop_flags[wid].is_set() or self._aborted(cancel_event, enabled_fn)

        async def _produce_pcm(wid: int) -> None:
            local_conn: Any = None
            aiter: Any = None
            pending: asyncio.Task[Any] | None = None
            try:
                local_conn = aiohttp.TCPConnector(family=socket.AF_INET, force_close=True)
                comm = edge_tts.Communicate(
                    safe_edge_txt,
                    voice_name,
                    rate=self._rate_str(),
                    connector=local_conn,
                    connect_timeout=4,
                    receive_timeout=max(4, int(math.ceil(float(packet_idle_timeout_s) + 1.0))),
                )
                codec = av.CodecContext.create("mp3", "r")
                resampler = av.AudioResampler(format="flt", layout="mono", rate=sr)
                got_first_audio = False
                aiter = comm.stream().__aiter__()
                t_conn = time.monotonic()
                last_pkt_mono = t_conn
                while True:
                    if _worker_aborted(wid):
                        pcm_q.put((wid, "ABORT", None))
                        return
                    now_m = time.monotonic()
                    if (now_m - t_conn) > total_timeout_s:
                        raise TimeoutError(f"Edge TTS total chunk timeout (>{total_timeout_s:.1f}s)")
                    if not got_first_audio and now_m > attempt_deadline:
                        raise TimeoutError(f"Edge TTS first-audio timeout (>{first_audio_timeout_s:.1f}s)")
                    if pending is None:
                        pending = asyncio.ensure_future(aiter.__anext__())
                    done, _ = await asyncio.wait({pending}, timeout=0.05)
                    if not done:
                        if _worker_aborted(wid):
                            pcm_q.put((wid, "ABORT", None))
                            return
                        now_m = time.monotonic()
                        if not got_first_audio and now_m > attempt_deadline:
                            raise TimeoutError(f"Edge TTS first-audio timeout (>{first_audio_timeout_s:.1f}s)")
                        if got_first_audio and (now_m - last_pkt_mono) > packet_idle_timeout_s:
                            raise TimeoutError(f"Edge TTS mid-stream stall (>{packet_idle_timeout_s:.1f}s)")
                        if (now_m - t_conn) > total_timeout_s:
                            raise TimeoutError(f"Edge TTS total chunk timeout (>{total_timeout_s:.1f}s)")
                        continue
                    task = pending
                    pending = None
                    try:
                        chunk = task.result()
                    except StopAsyncIteration:
                        break
                    last_pkt_mono = time.monotonic()
                    if chunk.get("type") != "audio":
                        continue
                    for packet in codec.parse(chunk["data"]):
                        for frame in codec.decode(packet):
                            for rf in resampler.resample(frame):
                                arr = rf.to_ndarray().reshape(-1).astype(np.float32)
                                if len(arr):
                                    if not got_first_audio:
                                        got_first_audio = True
                                        first_audio_ms[wid] = (time.monotonic() - t_start) * 1000.0
                                    pcm_q.put((wid, "PCM", arr))
                for frame in codec.decode(None):
                    for rf in resampler.resample(frame):
                        arr = rf.to_ndarray().reshape(-1).astype(np.float32)
                        if len(arr):
                            if not got_first_audio:
                                got_first_audio = True
                                first_audio_ms[wid] = (time.monotonic() - t_start) * 1000.0
                            pcm_q.put((wid, "PCM", arr))
                if not got_first_audio:
                    raise RuntimeError("Edge TTS returned empty audio stream")
                pcm_q.put((wid, "EOF", None))
            except Exception as exc:
                pcm_q.put((wid, "ERR", exc))
            finally:
                await self._safe_close_async(pending, aiter, local_conn)

        loop = self._ensure_async_loop()
        futs[0] = asyncio.run_coroutine_threadsafe(_produce_pcm(0), loop)
        hedged_started = False
        winner_id: int | None = None
        err_by_worker: dict[int, Exception] = {}

        def _start_hedge() -> None:
            nonlocal hedged_started
            if hedged_started or winner_id is not None or self._aborted(cancel_event, enabled_fn):
                return
            hedged_started = True
            futs[1] = asyncio.run_coroutine_threadsafe(_produce_pcm(1), loop)

        def _claim_winner(wid: int) -> None:
            nonlocal winner_id
            winner_id = wid
            other = 1 - wid
            stop_flags[other].set()
            ofut = futs.get(other)
            if ofut is not None and not ofut.done():
                ofut.cancel()

        pre_parts: list[Any] = []
        pre_samples = 0
        eof_reached = False
        started_playing = False
        synced = False
        total_samples = 0

        try:
            while pre_samples < target_pre_samples and not eof_reached:
                if self._aborted(cancel_event, enabled_fn):
                    stop_flags[0].set()
                    stop_flags[1].set()
                    return {"status": "INTERRUPTED", "buffer_ms": 0.0, "first_audio_ms": 0.0}
                if winner_id is None and not hedged_started and hedge_s > 0 and (time.monotonic() - t_start) >= hedge_s:
                    _start_hedge()
                try:
                    wid, tag, payload = pcm_q.get(timeout=0.05)
                except queue.Empty:
                    continue
                if winner_id is not None and wid != winner_id:
                    continue
                if tag == "PCM":
                    if winner_id is None:
                        _claim_winner(wid)
                    pre_parts.append(payload)
                    pre_samples += int(len(payload))
                elif tag == "EOF":
                    if wid == winner_id:
                        eof_reached = True
                elif tag == "ABORT":
                    if winner_id is None or wid == winner_id:
                        return {"status": "INTERRUPTED", "buffer_ms": 0.0, "first_audio_ms": 0.0}
                elif tag == "ERR":
                    err_by_worker[wid] = payload
                    if winner_id == wid:
                        raise payload
                    if not hedged_started and hedge_s > 0:
                        _start_hedge()
                        continue
                    needed = 2 if hedged_started else 1
                    if len(err_by_worker) >= needed:
                        raise payload

            if not pre_parts:
                raise RuntimeError("Edge TTS returned empty audio stream")

            with self._play_lock:
                if self._aborted(cancel_event, enabled_fn):
                    stop_flags[0].set()
                    stop_flags[1].set()
                    return {"status": "INTERRUPTED", "buffer_ms": 0.0, "first_audio_ms": 0.0}
                self._playback_start_mono = time.monotonic()
                self._playback_rms_i16 = 0.0
                self.is_speaking.set()
                try:
                    with self._open_output_stream(sd, sr, block, self.min_audio_buffer_ms) as stream:
                        with self._stream_lock:
                            if self._stopped.is_set() or self._aborted(cancel_event, enabled_fn):
                                stop_flags[0].set()
                                stop_flags[1].set()
                                return {"status": "INTERRUPTED", "buffer_ms": 0.0, "first_audio_ms": 0.0}
                            self._active_out_stream = stream
                        try:
                            rem_buf = np.zeros(0, dtype=np.float32)

                            def _flush_blocks(arr_1d: Any, *, flush_tail: bool = False) -> bool:
                                nonlocal synced, started_playing, total_samples, rem_buf
                                if len(rem_buf):
                                    work = np.concatenate((rem_buf, arr_1d)) if len(arr_1d) else rem_buf
                                else:
                                    work = arr_1d
                                off = 0
                                n = len(work)
                                while off + block <= n or (flush_tail and off < n):
                                    if self._aborted(cancel_event, enabled_fn):
                                        stop_flags[0].set()
                                        stop_flags[1].set()
                                        try:
                                            stream.abort(ignore_errors=True)
                                        except Exception:
                                            pass
                                        return False
                                    if not synced:
                                        synced = True
                                        if on_audio_start is not None:
                                            try:
                                                on_audio_start()
                                            except Exception:
                                                pass
                                    end = min(n, off + block)
                                    blk = work[off:end].reshape(-1, 1)
                                    blk_rms = float(np.sqrt(np.mean((blk * 32768.0) ** 2)))
                                    self._playback_rms_i16 = 0.65 * self._playback_rms_i16 + 0.35 * blk_rms
                                    stream.write(blk)
                                    started_playing = True
                                    total_samples += int(end - off)
                                    off = end
                                rem_buf = work[off:] if off < n else np.zeros(0, dtype=np.float32)
                                return True

                            init_pcm = np.concatenate(pre_parts)
                            win_fa = first_audio_ms.get(winner_id or 0, 0.0)
                            if not _flush_blocks(init_pcm, flush_tail=eof_reached):
                                return {"status": "INTERRUPTED", "buffer_ms": 0.0, "first_audio_ms": win_fa}

                            while not eof_reached:
                                if self._aborted(cancel_event, enabled_fn):
                                    stop_flags[0].set()
                                    stop_flags[1].set()
                                    try:
                                        stream.abort(ignore_errors=True)
                                    except Exception:
                                        pass
                                    return {"status": "INTERRUPTED", "buffer_ms": 0.0, "first_audio_ms": win_fa}
                                try:
                                    wid, tag, payload = pcm_q.get(timeout=0.05)
                                except queue.Empty:
                                    continue
                                if wid != winner_id:
                                    continue
                                if tag == "PCM":
                                    if not _flush_blocks(payload, flush_tail=False):
                                        return {"status": "INTERRUPTED", "buffer_ms": 0.0, "first_audio_ms": win_fa}
                                elif tag == "EOF":
                                    eof_reached = True
                                    if not _flush_blocks(np.zeros(0, dtype=np.float32), flush_tail=True):
                                        return {"status": "INTERRUPTED", "buffer_ms": 0.0, "first_audio_ms": win_fa}
                                elif tag == "ABORT":
                                    return {"status": "INTERRUPTED", "buffer_ms": 0.0, "first_audio_ms": win_fa}
                                elif tag == "ERR":
                                    if started_playing:
                                        _flush_blocks(np.zeros(0, dtype=np.float32), flush_tail=True)
                                        break
                                    raise payload
                        finally:
                            with self._stream_lock:
                                if self._active_out_stream is stream:
                                    self._active_out_stream = None
                    dur_ms = round(total_samples / float(sr) * 1000.0, 1)
                    win_fa = first_audio_ms.get(winner_id or 0, dur_ms)
                    return {
                        "status": "SPOKEN",
                        "buffer_ms": dur_ms,
                        "first_audio_ms": round(win_fa, 1),
                        "error": "",
                        "prepared_text": prepared_text,
                    }
                finally:
                    self._playback_rms_i16 = 0.0
                    self.is_speaking.clear()
        finally:
            stop_flags[0].set()
            stop_flags[1].set()
            for ft in futs.values():
                if ft is not None and not ft.done():
                    ft.cancel()

    def speak_streaming(
        self,
        text: str,
        *,
        cancel_event: threading.Event | None = None,
        enabled_fn: Callable[[], bool] | None = None,
        retry_limit: int | None = None,
        on_audio_start: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Streams Edge Asad TTS live with fast pre-first-audio retry and instant synced text hook."""
        clean = sanitize_spoken_text(text)
        if not clean or self._aborted(cancel_event, enabled_fn):
            return {"status": "INTERRUPTED", "engine": f"edge:{self.active_voice}", "retries": 0, "buffer_ms": 0.0, "error": ""}
        if not self._initialized:
            self.initialize(allow_download=False)
        prepared = self.pronouncer.prepare_single_voice_text(
            clean, roman_map=_ROMAN_TO_URDU_MAP, roman_markers=_ROMAN_URDU_MARKERS
        )
        if not prepared or self._aborted(cancel_event, enabled_fn):
            return {"status": "INTERRUPTED", "engine": f"edge:{self.active_voice}", "retries": 0, "buffer_ms": 0.0, "error": ""}

        max_retries = self.tts_retry if retry_limit is None else max(0, int(retry_limit))
        last_err = ""
        cur_text = prepared
        repair_lvl = 0
        for attempt in range(max_retries + 1):
            if self._aborted(cancel_event, enabled_fn):
                return {"status": "INTERRUPTED", "engine": f"edge:{self.active_voice}", "retries": attempt, "buffer_ms": 0.0, "error": ""}
            try:
                res = self._stream_edge_live_once(
                    cur_text,
                    self.active_voice,
                    cancel_event=cancel_event,
                    enabled_fn=enabled_fn,
                    first_audio_timeout_s=self.first_audio_timeout_seconds if attempt == 0 else min(15.0, self.first_audio_timeout_seconds + (2.5 * attempt)),
                    packet_idle_timeout_s=self.packet_idle_timeout_seconds,
                    total_timeout_s=self.total_chunk_timeout_seconds,
                    prebuffer_ms=self.stream_prebuffer_ms,
                    hedge_after_s=self.hedge_delay_seconds,
                    on_audio_start=on_audio_start,
                )
                if res.get("status") == "INTERRUPTED":
                    return {
                        "status": "INTERRUPTED",
                        "engine": f"edge:{self.active_voice}",
                        "retries": attempt,
                        "buffer_ms": float(res.get("buffer_ms", 0.0)),
                        "error": "",
                    }
                self.last_error = ""
                return {
                    "status": "SPOKEN" if attempt == 0 else "RETRY_SPOKEN",
                    "engine": f"edge:{self.active_voice}",
                    "retries": attempt,
                    "buffer_ms": float(res.get("buffer_ms", 0.0)),
                    "first_audio_ms": float(res.get("first_audio_ms", 0.0)),
                    "error": "",
                }
            except InterruptedError:
                return {"status": "INTERRUPTED", "engine": f"edge:{self.active_voice}", "retries": attempt, "buffer_ms": 0.0, "error": ""}
            except Exception as exc:
                if self._aborted(cancel_event, enabled_fn):
                    return {"status": "INTERRUPTED", "engine": f"edge:{self.active_voice}", "retries": attempt, "buffer_ms": 0.0, "error": ""}
                last_err = str(exc)
                low_err = last_err.lower()
                if any(tok in low_err for tok in ("noaudio", "without sending any audio", "1006", "empty audio")):
                    repair_lvl += 1
                    cur_text = self._clean_for_edge(cur_text, repair_level=repair_lvl)
                if attempt < max_retries:
                    delay_s = self._retry_wait_seconds()
                    print(
                        f"[Voice retry {attempt + 1}/{max_retries}] "
                        f"Edge {self.active_voice} hiccup ({exc}); retrying in {delay_s:.2f}s..."
                    )
                    if self._wait_retry(delay_s, cancel_event):
                        return {"status": "INTERRUPTED", "engine": f"edge:{self.active_voice}", "retries": attempt, "buffer_ms": 0.0, "error": ""}
                    continue
                print(
                    f"[Voice warning] Edge {self.active_voice} failed after {max_retries} retries "
                    f"(kept in queue, never switching voice): {last_err}"
                )

        self.last_error = last_err or "Edge Asad TTS unavailable after retries"
        self._deferred_chunks.append(clean)
        return {
            "status": "MISSED",
            "engine": f"edge:{self.active_voice}",
            "retries": max_retries,
            "buffer_ms": 0.0,
            "error": self.last_error,
        }

    def _stream_edge_tts(
        self,
        text: str,
        voice_name: str,
        *,
        cancel_event: threading.Event | None,
        enabled_fn: Callable[[], bool] | None,
    ) -> bool:
        samples, sr = self._fetch_edge_pcm(
            text, voice_name or self.active_voice, cancel_event=cancel_event, enabled_fn=enabled_fn
        )
        if self._aborted(cancel_event, enabled_fn):
            return False
        return self._play_pcm(samples, sr, cancel_event=cancel_event, enabled_fn=enabled_fn)

    def _aborted(self, cancel_event: threading.Event | None, enabled_fn: Callable[[], bool] | None) -> bool:
        return (
            self._stopped.is_set()
            or (cancel_event is not None and cancel_event.is_set())
            or (enabled_fn is not None and not enabled_fn())
        )

    def _wait_retry(self, delay_s: float, cancel_event: threading.Event | None) -> bool:
        """Waits retry gap without blocking instant kill/interrupt. Returns True if aborted."""
        if cancel_event is not None:
            if cancel_event.wait(delay_s):
                return True
            return self._stopped.is_set()
        return self._stopped.wait(delay_s)

    def _synthesize_asad_chunk(
        self,
        clean_text: str,
        *,
        cancel_event: threading.Event | None,
        enabled_fn: Callable[[], bool] | None,
        max_retries: int,
    ) -> dict[str, Any] | None:
        prepared = self.pronouncer.prepare_single_voice_text(
            clean_text,
            roman_map=_ROMAN_TO_URDU_MAP,
            roman_markers=_ROMAN_URDU_MARKERS,
        )
        if not prepared or self._aborted(cancel_event, enabled_fn):
            return None

        last_err = ""
        cur_text = prepared
        repair_lvl = 0
        for attempt in range(max_retries + 1):
            if self._aborted(cancel_event, enabled_fn):
                return None
            try:
                fetch_kw: dict[str, Any] = {"cancel_event": cancel_event, "enabled_fn": enabled_fn}
                if "_fetch_edge_pcm" not in self.__dict__:
                    fetch_kw["first_audio_timeout_s"] = (
                        self.first_audio_timeout_seconds if attempt == 0 else min(15.0, self.first_audio_timeout_seconds + (2.5 * attempt))
                    )
                    fetch_kw["packet_idle_timeout_s"] = self.packet_idle_timeout_seconds
                    fetch_kw["total_timeout_s"] = self.total_chunk_timeout_seconds
                samples, sr = self._fetch_edge_pcm(cur_text, self.active_voice, **fetch_kw)
                dur_ms = round(len(samples) / float(sr) * 1000.0, 1) if len(samples) else 0.0
                self.last_error = ""
                return {
                    "samples": samples,
                    "sr": sr,
                    "voice": self.active_voice,
                    "lang": "ur",
                    "engine": f"edge:{self.active_voice}",
                    "status": "SPOKEN" if attempt == 0 else "RETRY_SPOKEN",
                    "retries": attempt,
                    "buffer_ms": dur_ms,
                    "error": "",
                    "prepared_text": cur_text,
                }
            except InterruptedError:
                return None
            except Exception as exc:
                if self._aborted(cancel_event, enabled_fn):
                    return None
                last_err = str(exc)
                low_err = last_err.lower()
                if "_fetch_edge_pcm" not in self.__dict__ and any(
                    tok in low_err for tok in ("noaudio", "without sending any audio", "1006", "empty audio")
                ):
                    repair_lvl += 1
                    cur_text = self._clean_for_edge(cur_text, repair_level=repair_lvl)
                if attempt < max_retries:
                    delay_s = self._retry_wait_seconds()
                    print(
                        f"[Voice retry {attempt + 1}/{max_retries}] "
                        f"Edge {self.active_voice} hiccup ({exc}); retrying in {delay_s:.2f}s..."
                    )
                    if self._wait_retry(delay_s, cancel_event):
                        return None
                    continue
                print(
                    f"[Voice warning] Edge {self.active_voice} failed after {max_retries} retries "
                    f"(kept in queue, never switching voice): {last_err}"
                )

        # Never switch to any other voice: keep failed chunk in bounded deferred queue for later retry
        self.last_error = last_err or "Edge Asad TTS unavailable after retries"
        self._deferred_chunks.append(clean_text)
        return None

    def pop_deferred_chunks(self) -> list[str]:
        items = list(self._deferred_chunks)
        self._deferred_chunks.clear()
        return items

    def synthesize_chunk(
        self,
        text: str,
        *,
        cancel_event: threading.Event | None = None,
        enabled_fn: Callable[[], bool] | None = None,
        retry_limit: int | None = None,
    ) -> dict[str, Any] | None:
        """Synthesizes one chunk via Edge TTS Asad (ur-PK-AsadNeural) ONLY."""
        clean = sanitize_spoken_text(text)
        if not clean or self._aborted(cancel_event, enabled_fn):
            return None
        if not self._initialized:
            self.initialize(allow_download=False)
        with self._voice_lock:
            start_epoch = self._tts_epoch
        max_retries = self.tts_retry if retry_limit is None else max(0, int(retry_limit))
        res = self._synthesize_asad_chunk(
            clean,
            cancel_event=cancel_event,
            enabled_fn=enabled_fn,
            max_retries=max_retries,
        )
        if res is not None and self._tts_epoch != start_epoch:
            return None
        return res

    def speak(
        self,
        text: str,
        *,
        cancel_event: threading.Event | None = None,
        enabled_fn: Callable[[], bool] | None = None,
    ) -> bool:
        """Speaks text with Asad (ur-PK-AsadNeural) + numbers-to-Urdu + pronunciation dictionary."""
        clean = sanitize_spoken_text(text)
        if not clean:
            return True
        if enabled_fn is not None and not enabled_fn():
            return False
        if cancel_event is not None and cancel_event.is_set():
            return False
        if not self._initialized:
            self.initialize(allow_download=False)

        if "_stream_edge_tts" in self.__dict__:
            prepared = self.pronouncer.prepare_single_voice_text(
                clean, roman_map=_ROMAN_TO_URDU_MAP, roman_markers=_ROMAN_URDU_MARKERS
            )
            if not prepared:
                return True
            try:
                return self._stream_edge_tts(
                    prepared, self.active_voice, cancel_event=cancel_event, enabled_fn=enabled_fn
                )
            except Exception as exc:
                print(f"[Qamar Voice] {clean} ({exc})")
                return False

        chunk = self.synthesize_chunk(clean, cancel_event=cancel_event, enabled_fn=enabled_fn)
        if chunk is not None and chunk.get("samples") is not None:
            try:
                return self._play_pcm(
                    chunk["samples"],
                    int(chunk["sr"]),
                    cancel_event=cancel_event,
                    enabled_fn=enabled_fn,
                )
            except Exception as exc:
                print(f"[Qamar Voice] {clean} ({exc})")
                return True
        if self._aborted(cancel_event, enabled_fn):
            return False
        print(f"[Qamar Voice] {clean}")
        return False


AsadTTS = BilingualTTS
NeuralTTS = BilingualTTS


class LocalVADMic:
    """Always-listening microphone stream using WebRTC VAD + 400ms+ anti-echo barge-in."""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        on_utterance: Callable[[Any], None],
        on_barge_in: Callable[[], None],
        speaker_active: threading.Event,
        active_fn: Callable[[], bool],
        tts_telemetry_fn: Callable[[], tuple[bool, float, float]] | None = None,
    ) -> None:
        vcfg = config.get("voice", {})
        vocfg = config.get("voice_optimization", {})
        self.sample_rate = int(vcfg.get("sample_rate", 16000))
        if self.sample_rate not in (8000, 16000, 32000, 48000):
            self.sample_rate = 16000
        self.frame_ms = 30
        self.frame_samples = int(self.sample_rate * self.frame_ms / 1000)
        self.aggressiveness = max(0, min(3, int(vcfg.get("vad_aggressiveness", 2))))
        self.silence_end_ms = max(800, int(vocfg.get("silence_end_ms", vcfg.get("silence_end_ms", 1200))))
        self.silence_end_frames = max(6, int(self.silence_end_ms / self.frame_ms))
        self.max_speech_frames = max(
            30,
            int(float(vocfg.get("max_utterance_seconds", vcfg.get("max_utterance_seconds", 14.0))) * 1000 / self.frame_ms),
        )
        self.rms_floor = float(vcfg.get("vad_rms_floor", 180.0))

        self.barge_in_min_voice_ms = max(120, int(vocfg.get("barge_in_min_voice_ms", 400)))
        self.barge_in_min_frames = max(2, (self.barge_in_min_voice_ms + self.frame_ms - 1) // self.frame_ms)
        thresh_mode = str(vocfg.get("barge_in_threshold_while_playing", "high")).strip().lower()
        self.playback_mult = {"normal": 2.0, "high": 3.2, "strict": 4.2}.get(thresh_mode, 3.2)
        self.echo_guard_ms = max(0, int(vocfg.get("echo_guard_ms", 300)))

        self.on_utterance = on_utterance
        self.on_barge_in = on_barge_in
        self.speaker_active = speaker_active
        self.active_fn = active_fn
        self.tts_telemetry_fn = tts_telemetry_fn

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._stream_lock = threading.Lock()
        self._active_in_stream: Any = None
        self._daemon_thread = bool(config.get("safety", {}).get("audio_threads_daemon", True))
        self.mic_error: str | None = None
        self._ambient_rms: float = 120.0
        self._echo_env: float = 0.0
        self._ptt_active = threading.Event()
        self._ptt_lock = threading.Lock()
        self._ptt_frames: list[bytes] = []
        self.on_ptt_utterance: Callable[[Any], None] | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=self._daemon_thread, name="qamar-mic")
        self._thread.start()

    def stop(self) -> None:
        self._ptt_active.clear()
        self._stop.set()
        with self._stream_lock:
            stream = self._active_in_stream
            self._active_in_stream = None
        _abort_stream_safe(stream)

    def start_push_to_talk(self) -> None:
        """Starts holding push-to-talk capture (overrides muted mic while held)."""
        with self._ptt_lock:
            self._ptt_frames.clear()
        self._ptt_active.set()
        if self._thread is None or not self._thread.is_alive():
            self.start()

    def stop_push_to_talk(self) -> None:
        """Stops push-to-talk capture and submits recorded PCM for STT + response."""
        self._ptt_active.clear()
        with self._ptt_lock:
            if not self._ptt_frames:
                return
            pcm_bytes = b"".join(self._ptt_frames)
            self._ptt_frames.clear()
        try:
            import numpy as np  # type: ignore

            audio_i16 = np.frombuffer(pcm_bytes, dtype=np.int16)
            if len(audio_i16) >= int(self.sample_rate * 0.25):
                cb = self.on_ptt_utterance or self.on_utterance
                cb(audio_i16.astype(np.float32) / 32768.0)
        except Exception:
            pass

    @staticmethod
    def _init_vad(aggressiveness: int) -> Any:
        try:
            import webrtcvad  # type: ignore

            return webrtcvad.Vad(aggressiveness)
        except Exception:
            return None

    def _is_speech_frame(
        self,
        vad: Any,
        raw_bytes: bytes,
        rms: float,
        speaking_out: bool,
        *,
        playback_age_ms: float = 9999.0,
        speaker_rms_i16: float = 0.0,
        barge_run: int = 0,
    ) -> bool:
        base_thresh = max(self.rms_floor, self._ambient_rms * 1.7)
        if speaking_out:
            self._echo_env = max(self._echo_env * 0.85, float(speaker_rms_i16))
            echo_floor = self._echo_env * 0.25
            min_rms = max(base_thresh * self.playback_mult, echo_floor)
            if playback_age_ms < self.echo_guard_ms and barge_run == 0:
                min_rms = max(min_rms, base_thresh * 4.5, self._echo_env * 0.45)
        else:
            self._echo_env *= 0.70
            min_rms = base_thresh

        if rms < min_rms:
            return False
        if vad is None:
            return True
        try:
            return bool(vad.is_speech(raw_bytes, self.sample_rate))
        except Exception:
            return True

    def _process_vad_frame(
        self,
        vad: Any,
        frame_i16: Any,
        state_box: dict[str, Any],
    ) -> None:
        """Advances VAD utterance state machine on one 30ms int16 PCM frame (>=silence_end_ms end)."""
        import numpy as np  # type: ignore

        arr = np.asarray(frame_i16, dtype=np.int16).reshape(-1)
        rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))
        raw_bytes = arr.tobytes()

        if self._ptt_active.is_set():
            with self._ptt_lock:
                if len(self._ptt_frames) < self.max_speech_frames * 2:
                    self._ptt_frames.append(raw_bytes)
            return

        if self.tts_telemetry_fn is not None:
            tel_spk, playback_age_ms, speaker_rms_i16 = self.tts_telemetry_fn()
            speaking_out = bool(tel_spk or self.speaker_active.is_set())
        else:
            speaking_out = self.speaker_active.is_set()
            playback_age_ms = 9999.0
            speaker_rms_i16 = 0.0

        barge_run = int(state_box.get("barge_run", 0))
        in_speech = bool(state_box.get("in_speech", False))
        silence_run = int(state_box.get("silence_run", 0))
        preroll: deque[bytes] = state_box["preroll"]
        voiced_frames: list[bytes] = state_box["voiced_frames"]

        speech_now = self._is_speech_frame(
            vad,
            raw_bytes,
            rms,
            speaking_out,
            playback_age_ms=playback_age_ms,
            speaker_rms_i16=speaker_rms_i16,
            barge_run=barge_run,
        )

        if not speaking_out and not speech_now:
            self._ambient_rms = 0.94 * self._ambient_rms + 0.06 * rms

        if speaking_out:
            if speech_now:
                barge_run += 1
                if barge_run >= self.barge_in_min_frames and not in_speech:
                    self.on_barge_in()
            else:
                barge_run = 0
        else:
            barge_run = 0

        if not in_speech:
            preroll.append(raw_bytes)
            if speech_now and (not speaking_out or barge_run >= self.barge_in_min_frames):
                in_speech = True
                voiced_frames.extend(list(preroll))
                silence_run = 0
        else:
            voiced_frames.append(raw_bytes)
            if speech_now:
                silence_run = 0
            else:
                silence_run += 1

            if silence_run >= self.silence_end_frames or len(voiced_frames) >= self.max_speech_frames:
                pcm_bytes = b"".join(voiced_frames)
                voiced_frames.clear()
                in_speech = False
                silence_run = 0
                barge_run = 0
                audio_i16 = np.frombuffer(pcm_bytes, dtype=np.int16)
                if len(audio_i16) >= int(self.sample_rate * 0.30):
                    self.on_utterance(audio_i16.astype(np.float32) / 32768.0)

        state_box["barge_run"] = barge_run
        state_box["in_speech"] = in_speech
        state_box["silence_run"] = silence_run

    def _run(self) -> None:
        try:
            import sounddevice as sd  # type: ignore
        except Exception as exc:
            self.mic_error = f"Audio input unavailable: {exc}"
            print(f"[Voice warning] {self.mic_error}")
            return

        vad = self._init_vad(self.aggressiveness)
        state_box: dict[str, Any] = {
            "preroll": deque(maxlen=10),
            "voiced_frames": [],
            "in_speech": False,
            "silence_run": 0,
            "barge_run": 0,
        }

        def _reset_box() -> None:
            state_box["preroll"].clear()
            state_box["voiced_frames"].clear()
            state_box["in_speech"] = False
            state_box["silence_run"] = 0
            state_box["barge_run"] = 0

        try:
            while not self._stop.is_set():
                if not self.active_fn() and not self._ptt_active.is_set():
                    _reset_box()
                    self._stop.wait(0.08)
                    continue

                with sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=self.frame_samples,
                ) as stream:
                    with self._stream_lock:
                        self._active_in_stream = stream
                    try:
                        while not self._stop.is_set() and (self.active_fn() or self._ptt_active.is_set()):
                            data, _overflow = stream.read(self.frame_samples)
                            if self._stop.is_set():
                                break
                            if not self._ptt_active.is_set() and not self.active_fn():
                                break
                            self._process_vad_frame(vad, data.reshape(-1), state_box)
                    finally:
                        with self._stream_lock:
                            if self._active_in_stream is stream:
                                self._active_in_stream = None
                _reset_box()
        except Exception as exc:
            self.mic_error = f"Mic stream stopped: {exc}"
            print(f"[Voice warning] {self.mic_error}")


class LocalSTT:
    """Offline CPU speech-to-text using faster-whisper small (fallback base) with noise suppression & confidence."""

    _DEFAULT_PROMPT = (
        "Qamar AI agent FX, Exness, gold, XAU USD, market, support, resistance, "
        "buy, sell, take profit, stop loss, TP, SL, chaar hazaar, trade, candle, level, news"
    )

    def __init__(self, config: dict[str, Any]) -> None:
        vcfg = config.get("voice", {})
        vocfg = config.get("voice_optimization", {})
        self.model_name = str(vocfg.get("stt_model", vcfg.get("stt_model", "small"))).strip() or "small"
        self.fallback_model_name = str(vocfg.get("stt_fallback_model", "base")).strip() or "base"
        self.compute_type = str(vcfg.get("stt_compute_type", "int8")).strip() or "int8"
        self.beam_size = max(1, int(vocfg.get("stt_beam_size", 5)))
        self.best_of = max(1, int(vocfg.get("stt_best_of", 5)))
        self.temperature = float(vocfg.get("stt_temperature", 0.0))
        self.confirm_threshold = max(0.0, min(1.0, float(vocfg.get("stt_confirm_threshold", 0.45))))
        self.initial_prompt = str(vocfg.get("stt_initial_prompt", self._DEFAULT_PROMPT)).strip() or self._DEFAULT_PROMPT
        raw_lang = str(vcfg.get("stt_language", "auto")).strip()
        self.language: str | None = raw_lang if raw_lang and raw_lang.lower() != "auto" else None
        self._model: Any = None
        self.loaded_model_name: str = ""
        self._lock = threading.Lock()

    @staticmethod
    def _load_whisper(whisper_cls: Any, model_name: str, compute_type: str, threads: int) -> Any:
        try:
            return whisper_cls(
                model_name,
                device="cpu",
                compute_type=compute_type,
                cpu_threads=threads,
                local_files_only=True,
            )
        except Exception:
            return whisper_cls(
                model_name,
                device="cpu",
                compute_type=compute_type,
                cpu_threads=threads,
            )

    def _ensure_model(self) -> Any:
        with self._lock:
            if self._model is not None:
                return self._model
            from faster_whisper import WhisperModel  # type: ignore

            threads = max(4, min(6, (os.cpu_count() or 4)))
            try:
                self._model = self._load_whisper(WhisperModel, self.model_name, self.compute_type, threads)
                self.loaded_model_name = self.model_name
            except Exception as exc:
                if self.fallback_model_name and self.fallback_model_name != self.model_name:
                    print(f"[Voice warning] STT '{self.model_name}' unavailable ({exc}); falling back to '{self.fallback_model_name}'")
                    self._model = self._load_whisper(WhisperModel, self.fallback_model_name, self.compute_type, threads)
                    self.loaded_model_name = self.fallback_model_name
                else:
                    raise
            return self._model

    def warmup(self) -> None:
        try:
            import numpy as np  # type: ignore

            model = self._ensure_model()
            segs, _ = model.transcribe(
                np.zeros(8000, dtype=np.float32),
                beam_size=1,
                best_of=1,
                temperature=self.temperature,
                language=self.language or "en",
                vad_filter=False,
            )
            list(segs)
        except Exception:
            pass

    def transcribe_with_confidence(self, audio_f32: Any) -> tuple[str, float]:
        """Denoises mic PCM, runs beam=5/best_of=5/temp=0 Whisper STT, and returns (transcript, confidence 0..1)."""
        try:
            cleaned_audio = preprocess_mic_audio(audio_f32)
            model = self._ensure_model()
            segments, _info = model.transcribe(
                cleaned_audio,
                beam_size=self.beam_size,
                best_of=self.best_of,
                temperature=self.temperature,
                language=self.language,
                vad_filter=False,
                condition_on_previous_text=False,
                initial_prompt=self.initial_prompt,
            )
            parts: list[str] = []
            confs: list[float] = []
            for seg in segments:
                nsp = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
                if nsp > 0.85:
                    continue
                txt = str(getattr(seg, "text", "")).strip()
                if not txt:
                    continue
                parts.append(txt)
                explicit_conf = getattr(seg, "confidence", None)
                if explicit_conf is not None:
                    c = max(0.0, min(1.0, float(explicit_conf)))
                else:
                    raw_lp = getattr(seg, "avg_logprob", None)
                    lp_prob = math.exp(max(-5.0, min(0.0, float(raw_lp)))) if raw_lp is not None else 0.90
                    c = min(lp_prob, 1.0 - min(0.99, nsp))
                confs.append(c)
            transcript = re.sub(r"\s+", " ", " ".join(parts)).strip()
            if not transcript:
                return ("", 0.0)
            avg_conf = sum(confs) / float(len(confs)) if confs else 0.90
            return (transcript, round(avg_conf, 4))
        except Exception as exc:
            print(f"[Voice warning] STT error: {exc}")
            return ("", 0.0)

    def transcribe(self, audio_f32: Any) -> str:
        text, _conf = self.transcribe_with_confidence(audio_f32)
        return text


class StreamingConversationClient:
    """Streams sentence-by-sentence bilingual replies from Nemotron with function-calling tools."""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        tools: AssistantTools | None = None,
        project_root: Path = PROJECT_ROOT,
    ) -> None:
        self.config = config
        self.project_root = project_root
        self.tools = tools or AssistantTools(config, project_root=project_root)
        ai_cfg = config.get("ai", {})
        self.base_url = _openai_base_url(str(ai_cfg.get("base_url", "https://integrate.api.nvidia.com/v1")))
        self.model = str(ai_cfg.get("model", "nvidia/nemotron-3.5-super-vl-120b-a12b")).strip()
        self.alt_model = str(ai_cfg.get("alt_model", "nvidia/nemotron-3.5-bolt-e4b")).strip()
        self.timeout_seconds = float(ai_cfg.get("timeout_seconds", 10))
        vocfg = config.get("voice_optimization", {})
        self.chunk_max_words = max(4, int(vocfg.get("chunk_max_words", 15)))
        self.first_chunk_max_words = max(4, min(self.chunk_max_words, int(vocfg.get("first_chunk_max_words", 8))))
        self._history: deque[dict[str, str]] = deque(maxlen=10)
        self._history_lock = threading.Lock()
        self._client: Any = None
        self._cached_key: str = ""
        self._voice_ai_lock = threading.Lock()
        self.last_llm_error: str | None = None
        self.last_llm_latency_ms: float | None = None
        self.llm_error_count: int = 0
        self.llm_success_count: int = 0

    def _get_client(self) -> Any:
        key = resolve_nvidia_api_key(self.config, project_root=self.project_root)
        if not key:
            return None
        if self._client is None or key != self._cached_key:
            from openai import OpenAI  # type: ignore

            self._client = OpenAI(
                base_url=self.base_url,
                api_key=key,
                timeout=min(self.timeout_seconds, 8.0),
                max_retries=0,
            )
            self._cached_key = key
        return self._client

    def record_spoken(self, text: str) -> None:
        clean = sanitize_spoken_text(text)
        if clean:
            with self._history_lock:
                self._history.append({"role": "assistant", "content": clean})

    def _stream_completion(
        self,
        client: Any,
        model_name: str,
        messages: list[dict[str, Any]],
        *,
        use_tools: bool,
        require_tool_first: bool = False,
        cancel_event: threading.Event,
    ) -> Iterator[str]:
        """Executes streaming completion; runs any tool_calls and yields final spoken sentences."""
        cur_messages = list(messages)
        for _hop in range(3):
            kwargs: dict[str, Any] = {
                "model": model_name,
                "messages": cur_messages,
                "temperature": 0.15 if use_tools else 0.35,
                "top_p": 0.9,
                "max_tokens": 900,
                "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
                "stream": True,
            }
            if use_tools and self.tools.enabled:
                kwargs["tools"] = OPENAI_TOOLS
                kwargs["tool_choice"] = "required" if (_hop == 0 and require_tool_first) else "auto"

            stream = client.chat.completions.create(**kwargs)
            buf = StreamingSentenceBuffer(
                chunk_max_words=self.chunk_max_words,
                first_chunk_max_words=self.first_chunk_max_words,
            )
            collected_text: list[str] = []
            tool_calls_map: dict[int, dict[str, str]] = {}

            for chunk in stream:
                if cancel_event.is_set():
                    return
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                if delta is None:
                    continue

                tcs = getattr(delta, "tool_calls", None)
                if tcs:
                    for tc in tcs:
                        idx = int(getattr(tc, "index", 0) or 0)
                        entry = tool_calls_map.setdefault(
                            idx,
                            {"id": f"call_{idx}", "name": "", "arguments": ""},
                        )
                        if getattr(tc, "id", None):
                            entry["id"] = str(tc.id)
                        fn_obj = getattr(tc, "function", None)
                        if fn_obj is not None:
                            if getattr(fn_obj, "name", None):
                                entry["name"] += str(fn_obj.name)
                            if getattr(fn_obj, "arguments", None):
                                entry["arguments"] += str(fn_obj.arguments)
                    continue

                content_delta = getattr(delta, "content", None)
                if content_delta:
                    for sent in buf.push(str(content_delta)):
                        if cancel_event.is_set():
                            return
                        collected_text.append(sent)
                        yield sent

            if tool_calls_map and not cancel_event.is_set():
                ordered_calls = [tool_calls_map[k] for k in sorted(tool_calls_map)]
                cur_messages.append(
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": c["id"],
                                "type": "function",
                                "function": {"name": c["name"], "arguments": c["arguments"] or "{}"},
                            }
                            for c in ordered_calls
                        ],
                    }
                )
                for c in ordered_calls:
                    if cancel_event.is_set():
                        return
                    result_json = self.tools.execute(c["name"], c["arguments"] or "{}")
                    cur_messages.append(
                        {"role": "tool", "tool_call_id": c["id"], "content": result_json}
                    )
                continue

            for tail in buf.flush_chunks():
                if cancel_event.is_set():
                    return
                collected_text.append(tail)
                yield tail
            if collected_text:
                with self._history_lock:
                    self._history.append({"role": "assistant", "content": " ".join(collected_text)})
            return

    def stream_reply(
        self,
        *,
        user_text: str | None,
        snapshot: dict[str, Any],
        cancel_event: threading.Event,
        prompt_kind: str = "chat",
        event_note: str = "",
    ) -> Iterator[str]:
        """Yields cleaned spoken sentences as tokens stream in from Nemotron."""
        client = self._get_client()
        if client is None:
            yield build_grounded_narration_fallback(snapshot, brief=(prompt_kind == "narration"))
            return

        state_blob = json.dumps(snapshot, separators=(",", ":"), default=str)
        folder_blob = json.dumps(self.tools.folder_map, separators=(",", ":"), default=str)
        if prompt_kind == "narration":
            instruction = (
                f"LIVE_TRADING_STATE={state_blob}\n"
                "Give ONE very short natural Pakistani Urdu commentary sentence (maximum 15 words) about live Gold price and nearest support/resistance or setup. Write numbers in Urdu words, NOT digits."
            )
            use_tools = False
        elif prompt_kind == "event":
            instruction = (
                f"LIVE_TRADING_STATE={state_blob}\n"
                f"Live market event: {event_note}. Explain briefly in ONE natural sentence (numbers in Urdu words)."
            )
            use_tools = False
        else:
            instruction = (
                f"LIVE_TRADING_STATE={state_blob}\n"
                f"STARTUP_FOLDER_MAP={folder_blob}\n"
                f"User on live call said: {user_text}"
            )
            use_tools = True

        messages: list[dict[str, Any]] = [{"role": "system", "content": CONVERSATION_SYSTEM_PROMPT}]
        with self._history_lock:
            messages.extend(list(self._history))
            if user_text:
                self._history.append({"role": "user", "content": user_text})
        messages.append({"role": "user", "content": instruction})

        require_tool_first = bool(use_tools and user_text and _LIVE_TOOL_INTENT_RE.search(user_text))
        models_to_try = [self.model] + ([self.alt_model] if self.alt_model and self.alt_model != self.model else [])
        for m_name in models_to_try:
            t_req0 = time.perf_counter()
            try:
                yielded = False
                for sent in self._stream_completion(
                    client,
                    m_name,
                    messages,
                    use_tools=use_tools,
                    require_tool_first=require_tool_first,
                    cancel_event=cancel_event,
                ):
                    yielded = True
                    yield sent
                if yielded or cancel_event.is_set():
                    with self._voice_ai_lock:
                        self.last_llm_latency_ms = round((time.perf_counter() - t_req0) * 1000.0, 1)
                        self.last_llm_error = None
                        self.llm_success_count += 1
                    return
            except Exception as exc:
                with self._voice_ai_lock:
                    self.last_llm_latency_ms = round((time.perf_counter() - t_req0) * 1000.0, 1)
                    self.last_llm_error = f"{type(exc).__name__}: {exc}"
                    self.llm_error_count += 1
                print(f"[Voice warning] Streaming LLM error on {m_name}: {exc}")

        fallback = build_grounded_narration_fallback(snapshot, brief=(prompt_kind == "narration"))
        if not cancel_event.is_set():
            yield fallback


class LiveVoiceEngine:
    """Single-voice (Asad) conversation engine with strict IDLE/CHAT/COMMENTARY states, STT confidence & instant stop."""

    def __init__(
        self,
        config: dict[str, Any],
        state: Any,
        *,
        state_provider: Callable[[], dict[str, Any]] | None = None,
        trade_engine: Any = None,
        project_root: Path = PROJECT_ROOT,
        enable_audio_io: bool = True,
        user_settings_path: str | Path | None = None,
        on_chat_message: Callable[[dict[str, Any]], None] | None = None,
        journal: Any = None,
    ) -> None:
        self.config = config
        self.state = state
        self.state_provider = state_provider
        self.trade_engine = trade_engine
        self.project_root = project_root
        self.enable_audio_io = enable_audio_io
        self.user_settings_path = Path(user_settings_path) if user_settings_path is not None else None
        self.journal = journal

        vcfg = config.get("voice", {})
        vocfg = config.get("voice_optimization", {})
        scfg = config.get("safety", {})
        self.narration_enabled = bool(vcfg.get("narration_enabled", True))
        self.advisor_voice_enabled = bool(
            vcfg.get("advisor_voice_enabled", getattr(state, "advisor_voice_on", True))
        )
        if hasattr(self.state, "set_advisor_voice"):
            self.state.set_advisor_voice(self.advisor_voice_enabled)
        self.narration_interval = max(
            10.0,
            float(vocfg.get("narration_interval_seconds", vcfg.get("narration_interval_seconds", 60))),
        )
        self.commentary_silence_seconds = max(
            5.0,
            float(vocfg.get("commentary_silence_seconds", vcfg.get("commentary_silence_seconds", 60))),
        )
        self.call_enabled = bool(vcfg.get("call_enabled", True))
        self.auto_commentary = bool(vcfg.get("auto_commentary", False))
        self.single_speech_lock = bool(vcfg.get("single_speech_lock", True))
        self.chat_and_voice_same_history = bool(vcfg.get("chat_and_voice_same_history", True))
        self.auto_start_call = bool(vcfg.get("auto_start_call", True))
        self.stop_phrases = tuple(vcfg.get("stop_phrases", list(_DEFAULT_STOP_PHRASES)))

        self.chunk_max_words = max(4, int(vocfg.get("chunk_max_words", 15)))
        self.first_chunk_max_words = max(4, min(self.chunk_max_words, int(vocfg.get("first_chunk_max_words", 8))))
        self.prefetch_next_chunk = bool(vocfg.get("prefetch_next_chunk", True))
        self.tts_retry = max(0, int(vocfg.get("tts_retry", 2)))
        self.never_skip_chunk = bool(vocfg.get("never_skip_chunk", True))
        self.min_audio_buffer_ms = max(0, int(vocfg.get("min_audio_buffer_ms", 1000)))
        self.post_chunk_wait_ms = max(20, int(vocfg.get("post_chunk_wait_ms", 150)))
        self.chat_voice_sync = bool(vocfg.get("chat_voice_sync", True))
        self.chat_voice_sync_timeout_seconds = max(0.5, float(vocfg.get("chat_voice_sync_timeout_seconds", 12.0)))

        self.shutdown_timeout_seconds = max(0.2, float(scfg.get("shutdown_timeout_seconds", 1.0)))
        self.kill_audio_first = bool(scfg.get("kill_audio_first", True))
        self.audio_threads_daemon = bool(scfg.get("audio_threads_daemon", True))
        self.clear_tts_queue_on_stop = bool(scfg.get("clear_tts_queue_on_stop", True))
        self.kill_child_audio_processes = bool(scfg.get("kill_child_audio_processes", True))

        self.tts = BilingualTTS(config, project_root=project_root, user_settings_path=self.user_settings_path)
        self.stt = LocalSTT(config)
        self.tools = AssistantTools(config, project_root=project_root, live_price_provider=self._snapshot)
        self.advisor = TradingAdvisor(config)
        self.llm = StreamingConversationClient(config, tools=self.tools, project_root=project_root)

        self._speak_queue: queue.Queue[Any] = queue.Queue()
        self._pcm_queue: queue.Queue[Any] = queue.Queue(
            maxsize=4 if self.prefetch_next_chunk else 1
        )
        self._synth_work_queue: queue.Queue[Any] = queue.Queue()
        self._utterance_queue: queue.Queue[Any] = queue.Queue()
        self._cancel_speech = threading.Event()
        self._stop_all = threading.Event()
        self._stopped_once = threading.Event()
        self._speech_busy = threading.Event()
        self._prefetch_busy = threading.Event()
        self._playing_now = threading.Event()
        self._user_turn_busy = threading.Event()
        self._turn_lock = threading.Lock()
        self._speaking_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self.speech_state: str = "IDLE"
        self._chat_queued_count: int = 0
        self._last_chat_activity_mono: float = 0.0
        self._pending_confirm_text: str | None = None
        self._last_commentary_key: Any = None
        self._last_commentary_text: str = ""
        self._last_commentary_spoken_mono: float = 0.0
        self._last_spoken_sentence: str = ""
        self._chat_lock = threading.RLock()
        self._chat_history: deque[dict[str, Any]] = deque(maxlen=200)
        self._chat_seq: int = 0
        self._chat_listeners: list[Callable[[dict[str, Any]], None]] = []
        if on_chat_message is not None:
            self._chat_listeners.append(on_chat_message)

        self._gen_lock = threading.RLock()
        self._generation_id: int = 0
        self._voice_log_lock = threading.Lock()
        self.voice_log_path = self.project_root / str(vocfg.get("voice_log_file", "voice_log.jsonl"))
        self.voice_log: deque[dict[str, Any]] = deque(maxlen=500)
        self._last_play_finished_mono: float = 0.0

        self._last_spoke_mono = time.monotonic() - max(0.0, self.narration_interval - 5.0)
        self._last_event_mono: dict[str, float] = {}
        self._last_level_touch: dict[tuple[str, float], float] = {}
        self._last_tts_error_mono: float = 0.0

        self._mic: LocalVADMic | None = None
        if self.enable_audio_io and self.call_enabled:
            self._mic = LocalVADMic(
                config,
                on_utterance=self._enqueue_utterance,
                on_barge_in=self.interrupt,
                speaker_active=self.tts.is_speaking,
                active_fn=self.can_listen_mic,
                tts_telemetry_fn=lambda: self.tts.playback_telemetry,
            )
            self._mic.on_ptt_utterance = self._enqueue_ptt_utterance

        d_flag = self.audio_threads_daemon
        self._prefetch_thread = threading.Thread(target=self._prefetch_loop, daemon=d_flag, name="qamar-tts-prefetch")
        self._speak_thread = threading.Thread(target=self._speak_loop, daemon=d_flag, name="qamar-tts")
        self._call_thread = threading.Thread(target=self._call_loop, daemon=d_flag, name="qamar-call")
        self._narrator_thread = threading.Thread(target=self._narrator_loop, daemon=d_flag, name="qamar-narrator")
        self._prefetch_thread.start()
        self._speak_thread.start()
        self._call_thread.start()
        self._narrator_thread.start()
        if self.enable_audio_io and self.can_speak_audio():
            threading.Thread(target=self.tts.warmup_connection, daemon=True, name="qamar-tts-warmup").start()

    def set_state_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        self.state_provider = provider

    def set_trade_engine(self, engine: Any) -> None:
        self.trade_engine = engine

    def add_chat_listener(self, callback: Callable[[dict[str, Any]], None]) -> None:
        with self._chat_lock:
            if callback not in self._chat_listeners:
                self._chat_listeners.append(callback)

    def get_chat_history(self) -> list[dict[str, Any]]:
        with self._chat_lock:
            return [dict(item) for item in self._chat_history]

    def _next_turn_id(self, prefix: str = "msg") -> str:
        with self._chat_lock:
            self._chat_seq += 1
            return f"{prefix}_{self._chat_seq}"

    def _emit_chat(
        self,
        role: str,
        text: str,
        *,
        source: str = "voice",
        turn_id: str | None = None,
        append: bool = False,
    ) -> dict[str, Any] | None:
        clean = sanitize_spoken_text(text)
        if not clean:
            return None
        with self._chat_lock:
            tid = turn_id or self._next_turn_id(role)
            if append and self._chat_history and self._chat_history[-1].get("id") == tid:
                prev_txt = str(self._chat_history[-1].get("text", "")).strip()
                combined = f"{prev_txt} {clean}".strip() if prev_txt else clean
                self._chat_history[-1]["text"] = combined
                entry = dict(self._chat_history[-1])
                entry["append"] = True
                entry["delta"] = clean
            else:
                entry = {
                    "id": tid,
                    "role": role,
                    "text": clean,
                    "source": source,
                    "timestamp": datetime.now().strftime("%H:%M:%S"),
                    "append": False,
                    "delta": clean,
                }
                self._chat_history.append(entry)
            listeners = list(self._chat_listeners)
        for cb in listeners:
            try:
                cb(dict(entry))
            except Exception:
                pass
        return entry

    def can_listen_mic(self) -> bool:
        """True only when agent is active AND user turned Mic input ON (decoupled from speakers)."""
        return bool(not self._stop_all.is_set() and getattr(self.state, "mic_on", False))

    def can_speak_audio(self) -> bool:
        """True when agent is active AND Voice output switch is ON (independent of Mic input)."""
        return bool(not self._stop_all.is_set() and getattr(self.state, "voice_on", True))

    def can_speak_advisor(self) -> bool:
        """True when Voice output AND Advisor Voice switch are both ON (independent of Mic input)."""
        return bool(
            self.can_speak_audio()
            and self.advisor_voice_enabled
            and getattr(self.state, "advisor_voice_on", True)
        )

    def can_speak_for_kind(self, kind: str) -> bool:
        if str(kind or "chat").strip().lower() in ("commentary", "advisor"):
            return self.can_speak_advisor()
        return self.can_speak_audio()

    def _can_allow_commentary_locked(self) -> bool:
        """Assumes caller holds self._state_lock."""
        if self._stop_all.is_set() or not self.can_speak_advisor():
            return False
        if self.speech_state == "SPEAKING_CHAT":
            return False
        if self._user_turn_busy.is_set() or self._chat_queued_count > 0:
            return False
        if self._last_chat_activity_mono > 0.0:
            if (time.monotonic() - self._last_chat_activity_mono) < self.commentary_silence_seconds:
                return False
        return True

    def can_start_commentary(self) -> bool:
        """True ONLY when state is IDLE, no chat is pending, Advisor Voice ON, and >=60s elapsed since last chat."""
        with self._state_lock:
            return self.speech_state == "IDLE" and self._can_allow_commentary_locked()

    def transition_speech_state(self, new_state: str) -> bool:
        """Enforces IDLE <-> SPEAKING_CHAT / SPEAKING_ADVISOR / SPEAKING_COMMENTARY."""
        target = str(new_state or "").strip().upper()
        if target not in ("IDLE", "SPEAKING_CHAT", "SPEAKING_COMMENTARY", "SPEAKING_ADVISOR"):
            raise ValueError(f"Invalid speech_state: {new_state}")
        with self._state_lock:
            if target == "IDLE":
                if self.speech_state == "SPEAKING_CHAT":
                    self._last_chat_activity_mono = time.monotonic()
                self.speech_state = "IDLE"
                return True
            if target == "SPEAKING_CHAT":
                self._last_chat_activity_mono = time.monotonic()
                self.speech_state = "SPEAKING_CHAT"
                return True
            if target == "SPEAKING_ADVISOR":
                if self.speech_state == "SPEAKING_CHAT" or not self.can_speak_advisor():
                    return False
                self.speech_state = "SPEAKING_ADVISOR"
                return True
            # SPEAKING_COMMENTARY
            if self.speech_state == "SPEAKING_CHAT":
                return False
            if self.speech_state == "IDLE" and not self._can_allow_commentary_locked():
                return False
            if self.speech_state == "SPEAKING_COMMENTARY" and not self._can_allow_commentary_locked():
                return False
            self.speech_state = "SPEAKING_COMMENTARY"
            return True

    def _abort_commentary_for_chat(self) -> None:
        """Immediately halts any running/queued commentary or proactive advisor audio when user interacts."""
        with self._state_lock:
            self._last_chat_activity_mono = time.monotonic()
            need_abort = (
                self.speech_state in ("SPEAKING_COMMENTARY", "SPEAKING_ADVISOR")
                or (
                    not self._user_turn_busy.is_set()
                    and (
                        self._speech_busy.is_set()
                        or self.tts.is_speaking.is_set()
                        or not self._speak_queue.empty()
                        or not self._pcm_queue.empty()
                    )
                )
            )
        if need_abort:
            self.stop_all_speech(kill_children=False)
            if not self._stop_all.is_set():
                self._cancel_speech.clear()
                self.tts.reset_stop()

    @staticmethod
    def _run_sync_cb(cb: Any) -> None:
        if cb is None:
            return
        rel = getattr(cb, "release", None)
        if callable(rel):
            rel()
        elif callable(cb):
            try:
                cb()
            except Exception:
                pass

    @staticmethod
    def _cancel_sync_cb(cb: Any) -> None:
        if cb is None:
            return
        canc = getattr(cb, "cancel", None)
        if callable(canc):
            canc()

    def _should_sync_chat_with_voice(self, norm_kind: str) -> bool:
        return bool(
            self.chat_voice_sync
            and self.enable_audio_io
            and self.can_speak_for_kind(norm_kind)
            and "speak" not in self.tts.__dict__
            and "_play_pcm" not in self.tts.__dict__
        )

    def stop_all_speech(self, *, kill_children: bool = False) -> None:
        """Single unified stop: halts active audio stream, resets speech_state to IDLE & discards pending queues."""
        with self._gen_lock:
            self._generation_id += 1
        self._cancel_speech.set()
        self._drain_queue(self._speak_queue, stop_all=self._stop_all.is_set())
        self._drain_queue(self._pcm_queue, stop_all=self._stop_all.is_set())
        self._drain_queue(self._synth_work_queue, stop_all=self._stop_all.is_set())
        with self._state_lock:
            self._chat_queued_count = 0
            if self.speech_state == "SPEAKING_CHAT":
                self._last_chat_activity_mono = time.monotonic()
            self.speech_state = "IDLE"
        self.tts.stop(kill_children=kill_children, timeout_s=0.18)
        self._speech_busy.clear()
        self._last_play_finished_mono = 0.0

    def set_mic_enabled(self, enabled: bool) -> bool:
        """Controls Mic listening ONLY — never mutes Voice or Advisor speaker output."""
        flag = bool(enabled)
        self.state.set_mic(flag)
        if not flag:
            if self._mic is not None:
                self._mic.stop()
            self._drain_queue(self._utterance_queue)
            return False
        if not self._stop_all.is_set():
            self.start_call()
        return True

    def set_voice_enabled(self, enabled: bool) -> bool:
        flag = bool(enabled)
        self.state.set_voice(flag)
        if not flag:
            self.stop_all_speech(kill_children=False)
        elif not self._stop_all.is_set():
            self._cancel_speech.clear()
            self.tts.reset_stop()
        return flag

    def set_advisor_voice_enabled(self, enabled: bool) -> bool:
        flag = bool(enabled)
        self.advisor_voice_enabled = flag
        if hasattr(self.state, "set_advisor_voice"):
            self.state.set_advisor_voice(flag)
        if not flag:
            with self._state_lock:
                halting_advisor = self.speech_state in ("SPEAKING_COMMENTARY", "SPEAKING_ADVISOR")
            if halting_advisor:
                self.stop_all_speech(kill_children=False)
                if not self._stop_all.is_set() and getattr(self.state, "voice_on", True):
                    self._cancel_speech.clear()
                    self.tts.reset_stop()
        elif not self._stop_all.is_set() and getattr(self.state, "voice_on", True):
            self._cancel_speech.clear()
            self.tts.reset_stop()
        return flag

    def _report_tts_error(self, error_msg: str, chunk_text: str = "") -> None:
        """Surfaces Edge TTS failures cleanly to panel alert, chat, and trades_log journal."""
        raw_err = str(error_msg or "").strip() or "Edge Asad TTS unavailable"
        short_err = raw_err[:120]
        now = time.monotonic()
        with self._state_lock:
            should_alert = (now - self._last_tts_error_mono) >= 15.0
            if should_alert:
                self._last_tts_error_mono = now
        if should_alert:
            alert_text = f"Advisor voice audio failed (Edge TTS): {short_err}"
            if self.journal is not None and hasattr(self.journal, "record"):
                try:
                    self.journal.record(
                        "voice_tts_error",
                        error=raw_err[:240],
                        text=str(chunk_text or "")[:160],
                    )
                except Exception:
                    pass
            try:
                self._emit_chat("agent", alert_text, source="voice_error")
            except Exception:
                pass
            if hasattr(self.state, "set_status"):
                try:
                    self.state.set_status(alert_text, is_alert=True)
                except Exception:
                    pass

    def get_active_voice(self) -> str:
        return self.tts.active_voice

    def set_active_voice(self, voice_id: str | None = None, *, persist: bool = True, resume_if_speaking: bool = True) -> str:
        """Single-voice mode (Asad only): keeps state synced to ur-PK-AsadNeural."""
        _ = resume_if_speaking
        vid = self.tts.set_active_voice(voice_id, persist=persist)
        if hasattr(self.state, "set_selected_voice"):
            self.state.set_selected_voice(vid)
        return vid

    def submit_typed_message(self, text: str) -> bool:
        """Handles typed user chat text: aborts commentary immediately and answers via Nemotron."""
        clean = str(text or "").strip()
        if not clean or self._stop_all.is_set():
            return False
        self._abort_commentary_for_chat()
        threading.Thread(
            target=self.handle_user_transcript,
            args=(clean,),
            kwargs={"source": "chat"},
            daemon=True,
            name="qamar-typed-chat",
        ).start()
        return True

    def start_push_to_talk(self) -> None:
        """Starts holding push-to-talk capture (aborts commentary/playback immediately)."""
        if self._stop_all.is_set():
            return
        self._abort_commentary_for_chat()
        self.interrupt()
        if self._mic is not None:
            self._mic.start_push_to_talk()

    def stop_push_to_talk(self) -> None:
        """Ends push-to-talk capture and submits recorded audio for STT + response."""
        if self._mic is not None:
            self._mic.stop_push_to_talk()

    def _snapshot(self) -> dict[str, Any]:
        if self.state_provider is None:
            return {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "symbol": self.config.get("terminal", {}).get("symbol", "XAU/USD"),
                "agent_status": getattr(self.state, "status", ""),
            }
        try:
            return dict(self.state_provider() or {})
        except Exception:
            return {"symbol": "XAU/USD", "agent_status": getattr(self.state, "status", "")}

    def _warmup_engines(self) -> None:
        try:
            self.tts.initialize(allow_download=True)
            self.tts.warmup_connection()
        except Exception:
            pass
        try:
            self.stt.warmup()
        except Exception:
            pass
        try:
            self.llm._get_client()
        except Exception:
            pass

    def start_call(self) -> None:
        if self._stop_all.is_set():
            return
        if self.can_speak_audio():
            threading.Thread(target=self._warmup_engines, daemon=True, name="qamar-voice-warmup").start()
        if self._mic is not None and self.call_enabled and self.auto_start_call:
            self._mic.start()

    def stop_call(self) -> None:
        self.stop_all_speech(kill_children=False)
        if self._mic is not None:
            self._mic.stop()

    @staticmethod
    def _drain_queue(q: queue.Queue[Any], *, drop_none: bool = False, stop_all: bool = False) -> None:
        while True:
            try:
                item = q.get_nowait()
                try:
                    q.task_done()
                except ValueError:
                    pass
                if isinstance(item, tuple) and item:
                    cb = item[-1] if callable(item[-1]) or hasattr(item[-1], "release") else None
                    knd = str(item[1] if len(item) >= 4 else item[0]) if len(item) >= 2 else "chat"
                    if cb is not None:
                        if stop_all or knd == "commentary":
                            LiveVoiceEngine._cancel_sync_cb(cb)
                        else:
                            LiveVoiceEngine._run_sync_cb(cb)
                if item is None and not drop_none:
                    q.put(None)
                    break
            except queue.Empty:
                break

    def _log_voice_chunk(
        self,
        text: str,
        *,
        status: str,
        engine: str,
        retries: int = 0,
        buffer_ms: float = 0.0,
        play_ms: float = 0.0,
        gap_ms: float = 0.0,
        error: str = "",
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "status": status,
            "engine": engine,
            "retries": retries,
            "buffer_ms": round(float(buffer_ms), 1),
            "play_ms": round(float(play_ms), 1),
            "gap_ms": round(float(gap_ms), 1),
            "text": text,
        }
        if error:
            entry["error"] = error
        with self._voice_log_lock:
            self.voice_log.append(entry)
            try:
                self.voice_log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.voice_log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except Exception:
                pass
        if status == "MISSED":
            print(f"[Voice MISSED] chunk={text!r} err={error}")
        return entry

    def get_voice_ai_telemetry(self) -> dict[str, Any]:
        """Returns thread-safe Voice AI & TTS health metrics for SelfAuditEngine."""
        with self.llm._voice_ai_lock:
            llm_err = self.llm.last_llm_error
            llm_lat = self.llm.last_llm_latency_ms
            llm_ok = self.llm.llm_success_count
            llm_fail = self.llm.llm_error_count
        with self._voice_log_lock:
            recent_logs = list(self.voice_log)[-25:]
        missed_cnt = sum(1 for r in recent_logs if r.get("status") == "MISSED")
        spoken_cnt = sum(1 for r in recent_logs if r.get("status") in ("SPOKEN", "RETRY_SPOKEN"))
        last_tts_err = next((str(r.get("error") or "") for r in reversed(recent_logs) if r.get("status") == "MISSED"), "")
        return {
            "voice_enabled": self.can_speak_audio(),
            "active_voice": self.tts.active_voice,
            "voice_ai_status": "ERROR" if llm_err else ("OK" if llm_ok > 0 else "IDLE"),
            "last_llm_error": llm_err,
            "last_llm_latency_ms": llm_lat,
            "llm_success_count": llm_ok,
            "llm_error_count": llm_fail,
            "tts_recent_spoken": spoken_cnt,
            "tts_recent_missed": missed_cnt,
            "last_tts_error": last_tts_err,
        }

    def interrupt(self) -> None:
        """Stops current agent speech immediately on user barge-in and clears pending chunks."""
        with self._state_lock:
            self._last_chat_activity_mono = time.monotonic()
        self.stop_all_speech(kill_children=False)

    def _enqueue_chunks(
        self,
        text: str,
        *,
        kind: str = "chat",
        on_audio_start: Any = None,
    ) -> int:
        raw_kind = str(kind or "chat").strip().lower()
        norm_kind = raw_kind if raw_kind in ("commentary", "advisor") else "chat"
        if norm_kind == "commentary" and not self._can_allow_commentary_enqueue():
            return 0
        if norm_kind == "advisor" and not self.can_speak_advisor():
            return 0
        chunks = split_into_voice_chunks(text, max_words=self.chunk_max_words)
        added_chat = 0
        enqueued = 0
        for idx, ch in enumerate(chunks):
            if not self.can_speak_for_kind(norm_kind):
                break
            cb = on_audio_start if idx == 0 else None
            self._speak_queue.put((norm_kind, ch, cb) if cb is not None else (norm_kind, ch))
            enqueued += 1
            if norm_kind == "chat":
                added_chat += 1
        if added_chat:
            with self._state_lock:
                self._chat_queued_count += added_chat
                self._last_chat_activity_mono = time.monotonic()
        return enqueued

    def _can_allow_commentary_enqueue(self) -> bool:
        with self._state_lock:
            return self.speech_state != "SPEAKING_CHAT" and self._can_allow_commentary_locked()

    def _prepare_speech_turn(self, *, kind: str = "chat") -> None:
        self._cancel_speech.clear()
        if not self._stop_all.is_set():
            self.tts.reset_stop()
        if kind == "chat":
            with self._state_lock:
                self._last_chat_activity_mono = time.monotonic()
        if (
            self._speak_queue.empty()
            and self._pcm_queue.empty()
            and not self._prefetch_busy.is_set()
            and not self.tts.is_speaking.is_set()
        ):
            self._last_play_finished_mono = 0.0

    @staticmethod
    def _first_sentence_only(text: str) -> str:
        clean = sanitize_spoken_text(text)
        if not clean:
            return ""
        parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(clean) if p.strip()]
        return parts[0] if parts else clean

    @staticmethod
    def _commentary_signature(snapshot: dict[str, Any]) -> Any:
        price = snapshot.get("live_price")
        sups = snapshot.get("support_levels") or []
        ress = snapshot.get("resistance_levels") or []
        active = snapshot.get("open_trade") or {}
        news = snapshot.get("next_news") or {}
        return (
            round(float(price), 1) if isinstance(price, (int, float)) else None,
            round(float(sups[-1]), 1) if sups else None,
            round(float(ress[-1]), 1) if ress else None,
            str(active.get("side", "")) if active else "",
            bool(active.get("trailing_on", False)) if active else False,
            str(news.get("title", "")),
        )

    def say(self, text: str, *, kind: str = "chat") -> None:
        if not text or self._stop_all.is_set():
            return
        clean = sanitize_spoken_text(text)
        if not clean:
            return
        raw_kind = str(kind or "chat").strip().lower()
        norm_kind = raw_kind if raw_kind in ("commentary", "advisor") else "chat"
        if norm_kind == "commentary":
            clean = self._first_sentence_only(clean)
            if not clean:
                return
        with self._speaking_lock:
            if norm_kind == "commentary":
                if not self.can_start_commentary():
                    return
                with self._state_lock:
                    if clean == self._last_commentary_text and (
                        time.monotonic() - self._last_commentary_spoken_mono
                    ) < 180.0:
                        return
                    self._last_commentary_text = clean
                    self._last_commentary_spoken_mono = time.monotonic()
            elif norm_kind == "chat":
                with self._state_lock:
                    self._last_chat_activity_mono = time.monotonic()
            chat_src = "advisor" if norm_kind == "advisor" else "voice"
            emit_fn = lambda txt=clean, src=chat_src: self._emit_chat("agent", txt, source=src)
            self.llm.record_spoken(clean)
            self._last_spoken_sentence = clean
            if not self.can_speak_for_kind(norm_kind):
                emit_fn()
                return
            sync_obj: _PendingChatSync | None = None
            if self._should_sync_chat_with_voice(norm_kind):
                sync_obj = _PendingChatSync(emit_fn, timeout_s=self.chat_voice_sync_timeout_seconds)
            else:
                emit_fn()
            self._prepare_speech_turn(kind=norm_kind)
            self._last_spoke_mono = time.monotonic()
            queued = self._enqueue_chunks(clean, kind=norm_kind, on_audio_start=sync_obj)
            if sync_obj is not None and queued == 0:
                sync_obj.release()

    def notify_event(self, event_type: str, summary: str, payload: dict[str, Any] | None = None) -> None:
        """Receives real trading events asynchronously; advisor alerts speak whenever Voice & Advisor Voice are ON."""
        if self._stop_all.is_set():
            return
        now = time.monotonic()
        advisor_events = ("signal", "trade_opened", "trade_closed", "alert", "advisor")

        if not self.can_speak_audio():
            if event_type in advisor_events or event_type == "level_touch":
                if now - self._last_event_mono.get(event_type, 0.0) >= 5.0:
                    self._last_event_mono[event_type] = now
                    self._emit_chat("agent", summary, source="voice")
            return

        if event_type in advisor_events:
            if now - self._last_event_mono.get(event_type, 0.0) < 5.0:
                return
            self._last_event_mono[event_type] = now
            self.say(summary, kind="advisor")
            return

        if not self.narration_enabled or not self.can_start_commentary():
            return

        if event_type == "candle_closed":
            if now - self._last_spoke_mono < max(30.0, self.narration_interval * 0.8):
                return
            self._last_event_mono[event_type] = now
            threading.Thread(
                target=self._speak_streaming_prompt,
                kwargs={"prompt_kind": "event", "event_note": summary},
                daemon=True,
                name="qamar-event-voice",
            ).start()
            return

        if event_type == "level_touch" and payload:
            lvl_key = (str(payload.get("kind", "")), round(float(payload.get("level", 0.0)), 1))
            if now - self._last_level_touch.get(lvl_key, 0.0) < 60.0:
                return
            self._last_level_touch[lvl_key] = now
            self.say(summary, kind="commentary")
            return

        if now - self._last_event_mono.get(event_type, 0.0) < 5.0:
            return
        self._last_event_mono[event_type] = now
        self.say(summary, kind="commentary")

    def stop(self) -> None:
        if self._stopped_once.is_set():
            self.tts.stop(kill_children=self.kill_child_audio_processes, timeout_s=0.3)
            return
        self._stopped_once.set()

        # 1) Set global stop flag + unified stop_all_speech() (stops audio stream, previews, queues & children)
        self._stop_all.set()
        self.stop_all_speech(kill_children=self.kill_child_audio_processes)
        if self.clear_tts_queue_on_stop:
            self._drain_queue(self._utterance_queue)

        # 4) Stop mic & unblock worker loops with sentinels
        if self._mic is not None:
            self._mic.stop()
        for q in (self._speak_queue, self._pcm_queue, self._utterance_queue):
            try:
                q.put_nowait(None)
            except Exception:
                pass
        for _ in range(4):
            try:
                self._synth_work_queue.put_nowait(None)
            except Exception:
                pass

        # 5) Required shutdown audit log
        msg = "voice stopped, queue cleared, audio processes terminated"
        print(f"[Shutdown] {msg}")
        self._log_voice_chunk(msg, status="SHUTDOWN", engine="system")

        # 6) Fast bounded join within shutdown_timeout_seconds
        deadline = time.monotonic() + self.shutdown_timeout_seconds
        to_join = [
            t
            for t in (
                self._speak_thread,
                self._prefetch_thread,
                self._call_thread,
                self._narrator_thread,
                getattr(self._mic, "_thread", None),
            )
            if t is not None and t.is_alive() and t is not threading.current_thread()
        ]
        for t in to_join:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            t.join(timeout=min(0.2, rem))

        # 7) Final queue sweep after workers stop so zero queued chunks or sentinels remain
        if self.clear_tts_queue_on_stop:
            for q in (self._speak_queue, self._pcm_queue, self._synth_work_queue, self._utterance_queue):
                self._drain_queue(q, drop_none=True, stop_all=True)
        try:
            self.tts.close()
        except Exception:
            pass

    def _enqueue_utterance(self, audio_f32: Any) -> None:
        if self.can_listen_mic():
            self._abort_commentary_for_chat()
            self._utterance_queue.put(("mic", audio_f32))

    def _enqueue_ptt_utterance(self, audio_f32: Any) -> None:
        if not self._stop_all.is_set():
            self._abort_commentary_for_chat()
            self._utterance_queue.put(("ptt", audio_f32))

    def _speak_streaming_prompt(
        self,
        *,
        user_text: str | None = None,
        prompt_kind: str = "chat",
        event_note: str = "",
        source: str = "voice",
    ) -> None:
        if self._stop_all.is_set():
            return
        norm_kind = "chat" if prompt_kind == "chat" else "commentary"
        if norm_kind != "chat" and not self.can_start_commentary():
            return
        with self._speaking_lock:
            if norm_kind != "chat" and not self.can_start_commentary():
                return
            if norm_kind == "chat":
                with self._state_lock:
                    self._last_chat_activity_mono = time.monotonic()
            if self.can_speak_audio():
                self._prepare_speech_turn(kind=norm_kind)
            else:
                self._cancel_speech.clear()
            self._speech_busy.set()
            turn_id = self._next_turn_id("agent")
            try:
                snap = self._snapshot()
                sentences: list[str] = []
                for sent in self.llm.stream_reply(
                    user_text=user_text,
                    snapshot=snap,
                    cancel_event=self._cancel_speech,
                    prompt_kind=prompt_kind,
                    event_note=event_note,
                ):
                    if self._cancel_speech.is_set() or self._stop_all.is_set():
                        break
                    if norm_kind != "chat" and not self._can_allow_commentary_enqueue():
                        break
                    spoken_sent = self._first_sentence_only(sent) if norm_kind == "commentary" else sanitize_spoken_text(sent)
                    if not spoken_sent:
                        continue
                    sentences.append(spoken_sent)
                    if norm_kind == "commentary":
                        break

                full_reply = sanitize_spoken_text(" ".join(sentences))
                if not full_reply or self._cancel_speech.is_set() or self._stop_all.is_set():
                    return
                if norm_kind == "commentary":
                    with self._state_lock:
                        if full_reply == self._last_commentary_text and (
                            time.monotonic() - self._last_commentary_spoken_mono
                        ) < 180.0:
                            return
                        self._last_commentary_text = full_reply
                        self._last_commentary_spoken_mono = time.monotonic()
                        self._last_commentary_key = self._commentary_signature(snap)

                emit_fn = (
                    lambda txt=full_reply, src=source, tid=turn_id: self._emit_chat(
                        "agent",
                        txt,
                        source=src,
                        turn_id=tid,
                        append=False,
                    )
                )
                self._last_spoken_sentence = full_reply
                if self.can_speak_for_kind(norm_kind):
                    sync_obj: _PendingChatSync | None = None
                    if self._should_sync_chat_with_voice(norm_kind):
                        sync_obj = _PendingChatSync(
                            emit_fn,
                            timeout_s=self.chat_voice_sync_timeout_seconds,
                        )
                    else:
                        emit_fn()
                    self._last_spoke_mono = time.monotonic()
                    queued_total = 0
                    for s_idx, spoken_part in enumerate(sentences):
                        hook = sync_obj if (s_idx == 0 and queued_total == 0) else None
                        queued_total += self._enqueue_chunks(spoken_part, kind=norm_kind, on_audio_start=hook)
                    if sync_obj is not None and queued_total == 0:
                        sync_obj.release()
                else:
                    emit_fn()
            finally:
                self._speech_busy.clear()
                if norm_kind == "chat":
                    with self._state_lock:
                        self._last_chat_activity_mono = time.monotonic()

    def _emit_and_speak_chat_reply(self, reply: str, *, source: str) -> None:
        clean_rep = sanitize_spoken_text(reply)
        if not clean_rep:
            return
        with self._speaking_lock:
            emit_fn = lambda txt=clean_rep, src=source: self._emit_chat("agent", txt, source=src)
            self.llm.record_spoken(clean_rep)
            self._last_spoken_sentence = clean_rep
            if self.can_speak_audio():
                self._prepare_speech_turn(kind="chat")
                sync_obj: _PendingChatSync | None = None
                if self._should_sync_chat_with_voice("chat"):
                    sync_obj = _PendingChatSync(emit_fn, timeout_s=self.chat_voice_sync_timeout_seconds)
                else:
                    emit_fn()
                self._last_spoke_mono = time.monotonic()
                queued = self._enqueue_chunks(clean_rep, kind="chat", on_audio_start=sync_obj)
                if sync_obj is not None and queued == 0:
                    sync_obj.release()
            else:
                emit_fn()

    def handle_user_transcript(
        self,
        transcript: str,
        *,
        source: str = "voice",
        confidence: float = 1.0,
    ) -> bool:
        """Handles spoken/PTT/typed user input: aborts commentary, confirms low-conf STT, runs Nemotron/tools."""
        clean = sanitize_spoken_text(str(transcript or "").strip())
        if not clean:
            return True
        tag = "Chat" if source == "chat" else ("PTT" if source == "ptt" else "You")
        print(f"[{tag}] {clean}")

        self._abort_commentary_for_chat()

        if source in ("voice", "ptt") and is_stop_command(clean, self.stop_phrases):
            self._emit_chat("user", clean, source=source)
            self.stop_all_speech(kill_children=False)
            self._cancel_speech.clear()
            bye = "ٹھیک ہے، میں live call بند کر رہا ہوں۔ Trading background میں چلتی رہے گی۔"
            self._emit_chat("agent", bye, source=source)
            try:
                if self.can_speak_audio():
                    self.tts.reset_stop()
                    self.tts.speak(
                        bye,
                        cancel_event=self._stop_all,
                        enabled_fn=lambda: not self._stop_all.is_set(),
                    )
            finally:
                self.state.set_mic(False)
                self.state.set_voice(False)
            return False

        with self._turn_lock:
            if self._stop_all.is_set():
                return False
            self._user_turn_busy.set()
            with self._state_lock:
                self._last_chat_activity_mono = time.monotonic()
            try:
                self._emit_chat("user", clean, source=source)

                if source in ("voice", "ptt") and confidence < self.stt.confirm_threshold:
                    with self._state_lock:
                        self._pending_confirm_text = clean
                    self._emit_and_speak_chat_reply(f"Aap ne ye kaha tha ke '{clean}'?", source=source)
                    return True

                with self._state_lock:
                    pending_txt = self._pending_confirm_text
                if pending_txt:
                    low = re.sub(r"[^\w\s\u0600-\u06FF]", " ", clean.lower()).strip()
                    aff_words = {"haan", "han", "ji", "jee", "yes", "bilkul", "theek", "ok", "okay", "sahi", "correct", "ہاں", "جی"}
                    neg_words = {"no", "nahi", "nahin", "nope", "galat", "غلط", "نہیں"}
                    toks = low.split()
                    with self._state_lock:
                        self._pending_confirm_text = None
                    if toks and (toks[0] in aff_words or low in aff_words):
                        clean = pending_txt
                    elif toks and len(toks) <= 2 and all(t in neg_words for t in toks):
                        self._emit_and_speak_chat_reply("Theek hai, dobara saaf lafzon mein bol dein.", source=source)
                        return True

                if self.trade_engine is not None:
                    snap = self._snapshot()
                    direct_cmd = self.advisor.parse_direct_trade_command(clean)
                    if direct_cmd is not None and (direct_cmd[1] is not None or self.advisor.pending_advice is None):
                        reply = self.advisor.execute_direct_command(clean, self.trade_engine, snapshot=snap)
                        if reply:
                            self._emit_and_speak_chat_reply(reply, source=source)
                            return True
                    if self.advisor.pending_advice is not None:
                        reply = self.advisor.execute_confirmed_advice(
                            clean, self.trade_engine, live_price=snap.get("live_price")
                        )
                        if reply:
                            self._emit_and_speak_chat_reply(reply, source=source)
                            return True
                    if direct_cmd is not None:
                        reply = self.advisor.execute_direct_command(clean, self.trade_engine, snapshot=snap)
                        if reply:
                            self._emit_and_speak_chat_reply(reply, source=source)
                            return True
                self._speak_streaming_prompt(user_text=clean, prompt_kind="chat", source=source)
            finally:
                with self._state_lock:
                    self._last_chat_activity_mono = time.monotonic()
                self._user_turn_busy.clear()
        return True

    def _release_chat_slot(self, kind: str) -> None:
        if kind == "chat":
            with self._state_lock:
                self._chat_queued_count = max(0, self._chat_queued_count - 1)
                self._last_chat_activity_mono = time.monotonic()

    def _prefetch_loop(self) -> None:
        """Pre-fetches & decodes up to 2 chunks concurrently via strictly daemon workers."""
        max_workers = 2 if self.prefetch_next_chunk else 1
        inflight: deque[tuple[threading.Event, dict[str, Any], int, str, str, bool, Any]] = deque()
        saw_eof = False

        def _synth_worker(chunk_text: str, chunk_kind: str) -> dict[str, Any]:
            if self._cancel_speech.is_set() or not self.can_speak_for_kind(chunk_kind):
                return {"status": "INTERRUPTED", "engine": "synth", "samples": None}
            synth_dict = self.tts.synthesize_chunk(
                chunk_text,
                cancel_event=self._cancel_speech,
                enabled_fn=lambda: self.can_speak_for_kind(chunk_kind),
                retry_limit=self.tts_retry,
            )
            if synth_dict is not None:
                return synth_dict
            if self._cancel_speech.is_set() or not self.can_speak_for_kind(chunk_kind):
                return {"status": "INTERRUPTED", "engine": "synth", "samples": None}
            err_detail = str(getattr(self.tts, "last_error", "") or "").strip() or "Edge Asad TTS unavailable after retries"
            return {
                "samples": None,
                "sr": 24000,
                "engine": f"edge:{self.tts.active_voice}",
                "status": "MISSED",
                "retries": self.tts_retry,
                "buffer_ms": 0.0,
                "error": err_detail,
            }

        def _worker_thread() -> None:
            while not self._stop_all.is_set():
                job = self._synth_work_queue.get()
                try:
                    if job is None or self._stop_all.is_set():
                        return
                    chunk_text, chunk_kind, done_ev, box = job
                    try:
                        box["res"] = _synth_worker(chunk_text, chunk_kind)
                    except Exception as exc:
                        box["err"] = exc
                    finally:
                        done_ev.set()
                finally:
                    self._synth_work_queue.task_done()

        workers = [
            threading.Thread(target=_worker_thread, daemon=self.audio_threads_daemon, name=f"qamar-synth-{i}")
            for i in range(max_workers)
        ]
        for w in workers:
            w.start()

        try:
            while not self._stop_all.is_set():
                while not saw_eof and not self._stop_all.is_set() and len(inflight) < max_workers:
                    timeout_s = 0.02 if inflight else 0.20
                    try:
                        raw_item = self._speak_queue.get(timeout=timeout_s)
                    except queue.Empty:
                        break
                    if raw_item is None:
                        saw_eof = True
                        self._speak_queue.task_done()
                        break
                    if isinstance(raw_item, tuple) and len(raw_item) == 3 and raw_item[0] in ("chat", "commentary", "advisor"):
                        kind, item, sync_cb = str(raw_item[0]), str(raw_item[1]), raw_item[2]
                    elif isinstance(raw_item, tuple) and len(raw_item) == 2 and raw_item[0] in ("chat", "commentary", "advisor"):
                        kind, item, sync_cb = str(raw_item[0]), str(raw_item[1]), None
                    else:
                        kind, item, sync_cb = ("chat", str(raw_item), None)
                    with self._gen_lock:
                        gen_id = self._generation_id
                    if self._stop_all.is_set():
                        self._cancel_sync_cb(sync_cb)
                        self._release_chat_slot(kind)
                        self._speak_queue.task_done()
                        break
                    if not self.can_speak_for_kind(kind) or self._cancel_speech.is_set() or (
                        kind == "commentary" and not self._can_allow_commentary_enqueue()
                    ):
                        if kind == "chat":
                            self._run_sync_cb(sync_cb)
                        else:
                            self._cancel_sync_cb(sync_cb)
                        self._release_chat_slot(kind)
                        self._log_voice_chunk(item, status="INTERRUPTED", engine="prefetch")
                        self._speak_queue.task_done()
                        continue
                    # Fast live stream path for first chunk when speaker is idle: zero wait for whole-chunk download!
                    can_stream_first = (
                        not inflight
                        and self._pcm_queue.empty()
                        and not self.tts.is_speaking.is_set()
                        and not self._playing_now.is_set()
                        and getattr(self.tts, "stream_playback", True)
                        and "_fetch_edge_pcm" not in self.tts.__dict__
                        and "_play_pcm" not in self.tts.__dict__
                        and "speak" not in self.tts.__dict__
                    )
                    if can_stream_first:
                        self._pcm_queue.put(
                            (
                                gen_id,
                                kind,
                                item,
                                {"stream_live": True, "engine": f"edge:{self.tts.active_voice}", "status": "SPOKEN"},
                                sync_cb,
                            )
                        )
                        self._speak_queue.task_done()
                        continue
                    self._prefetch_busy.set()
                    done_ev = threading.Event()
                    box: dict[str, Any] = {}
                    if "speak" in self.tts.__dict__:
                        done_ev.set()
                        inflight.append((done_ev, box, gen_id, kind, item, True, sync_cb))
                    else:
                        self._synth_work_queue.put((item, kind, done_ev, box))
                        inflight.append((done_ev, box, gen_id, kind, item, False, sync_cb))

                if self._stop_all.is_set():
                    while inflight:
                        _ev, _bx, _gid, knd, _txt, _cust, scb = inflight.popleft()
                        self._cancel_sync_cb(scb)
                        self._release_chat_slot(knd)
                        self._speak_queue.task_done()
                    break

                if inflight:
                    done_ev, box, gen_id, kind, item, is_custom, sync_cb = inflight[0]
                    if not done_ev.is_set():
                        self._stop_all.wait(0.01)
                        continue
                    inflight.popleft()
                    forwarded_to_pcm = False
                    try:
                        if is_custom:
                            synth_dict: dict[str, Any] | None = None
                        elif "err" in box:
                            raise box["err"]
                        else:
                            synth_dict = box.get("res")
                            if synth_dict and synth_dict.get("status") == "INTERRUPTED" and synth_dict.get("samples") is None:
                                if kind == "chat":
                                    self._run_sync_cb(sync_cb)
                                else:
                                    self._cancel_sync_cb(sync_cb)
                                self._log_voice_chunk(item, status="INTERRUPTED", engine="synth")
                                continue
                            if synth_dict and synth_dict.get("status") == "MISSED" and not self.never_skip_chunk:
                                self._run_sync_cb(sync_cb)
                                err_txt = str(synth_dict.get("error", "") or "synth returned None")
                                self._log_voice_chunk(item, status="MISSED", engine=f"edge:{self.tts.active_voice}", error=err_txt)
                                self._report_tts_error(err_txt, item)
                                continue

                        while not self._stop_all.is_set():
                            with self._gen_lock:
                                cur_gen = self._generation_id
                            if cur_gen != gen_id or self._cancel_speech.is_set() or not self.can_speak_for_kind(kind) or (
                                kind == "commentary" and not self._can_allow_commentary_enqueue()
                            ):
                                if kind == "chat":
                                    self._run_sync_cb(sync_cb)
                                else:
                                    self._cancel_sync_cb(sync_cb)
                                self._log_voice_chunk(item, status="INTERRUPTED", engine="prefetch")
                                break
                            try:
                                self._pcm_queue.put((gen_id, kind, item, synth_dict, sync_cb), timeout=0.06)
                                forwarded_to_pcm = True
                                break
                            except queue.Full:
                                continue
                    except Exception as exc:
                        self._run_sync_cb(sync_cb)
                        print(f"[Voice warning] Prefetch error: {exc}")
                        self._report_tts_error(str(exc), item)
                    finally:
                        if not forwarded_to_pcm:
                            self._release_chat_slot(kind)
                        self._speak_queue.task_done()
                    if not inflight:
                        self._prefetch_busy.clear()
                elif saw_eof:
                    self._prefetch_busy.clear()
                    try:
                        self._pcm_queue.put_nowait(None)
                    except queue.Full:
                        pass
                    break
                else:
                    self._prefetch_busy.clear()
        finally:
            self._prefetch_busy.clear()
            for _ in workers:
                try:
                    self._synth_work_queue.put_nowait(None)
                except Exception:
                    pass

    def _speak_loop(self) -> None:
        while not self._stop_all.is_set():
            raw_pcm = self._pcm_queue.get()
            kind = "chat"
            sync_cb: Any = None
            try:
                if raw_pcm is None or self._stop_all.is_set():
                    break
                if len(raw_pcm) == 5:
                    gen_id, kind, chunk_text, synth_dict, sync_cb = raw_pcm
                elif len(raw_pcm) == 4:
                    gen_id, kind, chunk_text, synth_dict = raw_pcm
                else:
                    gen_id, chunk_text, synth_dict = raw_pcm
                    kind = "chat"
                with self._gen_lock:
                    cur_gen = self._generation_id
                if cur_gen != gen_id or not self.can_speak_for_kind(kind) or self._cancel_speech.is_set():
                    if kind == "chat":
                        self._run_sync_cb(sync_cb)
                    else:
                        self._cancel_sync_cb(sync_cb)
                    self._log_voice_chunk(chunk_text, status="INTERRUPTED", engine="play")
                    continue

                target_state = (
                    "SPEAKING_COMMENTARY"
                    if kind == "commentary"
                    else ("SPEAKING_ADVISOR" if kind == "advisor" else "SPEAKING_CHAT")
                )
                if not self.transition_speech_state(target_state):
                    if kind == "chat":
                        self._run_sync_cb(sync_cb)
                    else:
                        self._cancel_sync_cb(sync_cb)
                    self._log_voice_chunk(chunk_text, status="INTERRUPTED", engine="state_gate")
                    continue

                now_start = time.monotonic()
                gap_ms = (
                    (now_start - self._last_play_finished_mono) * 1000.0
                    if self._last_play_finished_mono > 0
                    else 0.0
                )
                self._playing_now.set()
                try:
                    enabled_fn = lambda: bool(
                        self.can_speak_for_kind(kind)
                        and not self._cancel_speech.is_set()
                        and (kind == "chat" or self.speech_state in ("SPEAKING_COMMENTARY", "SPEAKING_ADVISOR"))
                    )
                    start_hook = (lambda cb=sync_cb: self._run_sync_cb(cb)) if sync_cb is not None else None

                    if synth_dict is None:
                        self._run_sync_cb(sync_cb)
                        played = self.tts.speak(
                            chunk_text,
                            cancel_event=self._cancel_speech,
                            enabled_fn=enabled_fn,
                        )
                        play_ms = (time.monotonic() - now_start) * 1000.0
                        self._last_play_finished_mono = time.monotonic()
                        self._last_spoke_mono = self._last_play_finished_mono
                        self._log_voice_chunk(
                            chunk_text,
                            status="SPOKEN" if played else "INTERRUPTED",
                            engine=f"edge:{self.tts.active_voice}",
                            play_ms=play_ms,
                            gap_ms=gap_ms,
                        )
                        continue

                    if synth_dict.get("stream_live"):
                        s_res = self.tts.speak_streaming(
                            chunk_text,
                            cancel_event=self._cancel_speech,
                            enabled_fn=enabled_fn,
                            retry_limit=self.tts_retry,
                            on_audio_start=start_hook,
                        )
                        play_ms = (time.monotonic() - now_start) * 1000.0
                        st_lbl = str(s_res.get("status", "MISSED"))
                        err_txt = str(s_res.get("error", "") or "")
                        if st_lbl in ("SPOKEN", "RETRY_SPOKEN"):
                            self._last_play_finished_mono = time.monotonic()
                            self._last_spoke_mono = self._last_play_finished_mono
                            self._run_sync_cb(sync_cb)
                        elif st_lbl == "INTERRUPTED":
                            if kind == "chat":
                                self._run_sync_cb(sync_cb)
                            else:
                                self._cancel_sync_cb(sync_cb)
                        else:
                            self._run_sync_cb(sync_cb)
                            self._report_tts_error(err_txt or "Edge Asad TTS unavailable", chunk_text)
                        self._log_voice_chunk(
                            chunk_text,
                            status=st_lbl,
                            engine=str(s_res.get("engine", f"edge:{self.tts.active_voice}")),
                            retries=int(s_res.get("retries", 0)),
                            buffer_ms=float(s_res.get("buffer_ms", 0.0)),
                            play_ms=play_ms,
                            gap_ms=gap_ms,
                            error=err_txt,
                        )
                        continue

                    if synth_dict.get("samples") is None:
                        self._run_sync_cb(sync_cb)
                        err_txt = str(synth_dict.get("error", "") or "Edge Asad TTS returned empty audio")
                        self._log_voice_chunk(
                            chunk_text,
                            status="MISSED",
                            engine=str(synth_dict.get("engine", f"edge:{self.tts.active_voice}")),
                            retries=int(synth_dict.get("retries", 0)),
                            error=err_txt,
                        )
                        self._report_tts_error(err_txt, chunk_text)
                        continue

                    played = False
                    play_err = ""
                    custom_play = "_play_pcm" in self.tts.__dict__
                    for play_try in range(2 if self.never_skip_chunk else 1):
                        try:
                            if custom_play:
                                self._run_sync_cb(sync_cb)
                                played = self.tts._play_pcm(
                                    synth_dict["samples"],
                                    int(synth_dict["sr"]),
                                    cancel_event=self._cancel_speech,
                                    enabled_fn=enabled_fn,
                                )
                            else:
                                played = self.tts._play_pcm(
                                    synth_dict["samples"],
                                    int(synth_dict["sr"]),
                                    cancel_event=self._cancel_speech,
                                    enabled_fn=enabled_fn,
                                    on_audio_start=start_hook,
                                )
                            play_err = ""
                            break
                        except Exception as exc:
                            play_err = str(exc)
                            if self._cancel_speech.is_set() or not self.can_speak_for_kind(kind) or play_try > 0:
                                break
                            time.sleep(0.10)

                    play_ms = (time.monotonic() - now_start) * 1000.0
                    if played:
                        self._last_play_finished_mono = time.monotonic()
                        self._last_spoke_mono = self._last_play_finished_mono
                        self._run_sync_cb(sync_cb)
                        status = str(synth_dict.get("status", "SPOKEN"))
                    elif self._cancel_speech.is_set() or not self.can_speak_for_kind(kind):
                        if kind == "chat":
                            self._run_sync_cb(sync_cb)
                        else:
                            self._cancel_sync_cb(sync_cb)
                        status = "INTERRUPTED"
                    else:
                        self._run_sync_cb(sync_cb)
                        status = "MISSED"
                        if play_err:
                            self._report_tts_error(play_err, chunk_text)
                    self._log_voice_chunk(
                        chunk_text,
                        status=status,
                        engine=str(synth_dict.get("engine", f"edge:{self.tts.active_voice}")),
                        retries=int(synth_dict.get("retries", 0)),
                        buffer_ms=float(synth_dict.get("buffer_ms", 0.0)),
                        play_ms=play_ms,
                        gap_ms=gap_ms,
                        error=play_err or str(synth_dict.get("error", "")),
                    )
                finally:
                    self._playing_now.clear()
            except Exception as exc:
                self._run_sync_cb(sync_cb)
                print(f"[Voice warning] Playback error: {exc}")
            finally:
                if raw_pcm is not None:
                    self._release_chat_slot(kind)
                self._pcm_queue.task_done()
                if (
                    self._speak_queue.empty()
                    and self._pcm_queue.empty()
                    and not self._prefetch_busy.is_set()
                    and not self._playing_now.is_set()
                    and not self.tts.is_speaking.is_set()
                ):
                    self.transition_speech_state("IDLE")

    def _call_loop(self) -> None:
        while not self._stop_all.is_set():
            item = self._utterance_queue.get()
            try:
                if item is None:
                    break
                if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str):
                    src, audio_f32 = item
                else:
                    src, audio_f32 = "voice", item
                if src != "ptt" and not self.can_listen_mic():
                    continue
                if "transcribe" in self.stt.__dict__:
                    transcript, conf = self.stt.transcribe(audio_f32), 1.0
                else:
                    transcript, conf = self.stt.transcribe_with_confidence(audio_f32)
                if transcript:
                    self.handle_user_transcript(transcript, source=src, confidence=conf)
            except Exception as exc:
                print(f"[Voice warning] Call loop error: {exc}")
            finally:
                self._utterance_queue.task_done()

    def _narrator_loop(self) -> None:
        while not self._stop_all.is_set():
            if self._stop_all.wait(0.5):
                break
            if not getattr(self.state, "running", False) or not self.can_speak_advisor():
                continue
            with self._state_lock:
                idle_ok = self.speech_state == "IDLE" and self._chat_queued_count == 0
            if (
                not idle_ok
                or self._user_turn_busy.is_set()
                or self._speech_busy.is_set()
                or self._prefetch_busy.is_set()
                or self._playing_now.is_set()
                or self.tts.is_speaking.is_set()
                or not self._speak_queue.empty()
                or not self._pcm_queue.empty()
            ):
                continue

            snap = self._snapshot()
            advice = self.advisor.maybe_proactive_advice(snap)
            if advice is not None:
                self.say(advice.message, kind="advisor")
                continue

            if not self.narration_enabled or not self.can_start_commentary():
                continue

            if (time.monotonic() - self._last_spoke_mono) < self.narration_interval:
                continue
            sig = self._commentary_signature(snap)
            with self._state_lock:
                if (
                    sig == self._last_commentary_key
                    and self._last_commentary_spoken_mono > 0.0
                    and (time.monotonic() - self._last_commentary_spoken_mono) < max(180.0, self.narration_interval * 3.0)
                ):
                    continue
            self._speak_streaming_prompt(prompt_kind="narration")
