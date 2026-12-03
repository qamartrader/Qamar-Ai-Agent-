<p align="center">
  <img src="logo.png" alt="Qamar AI Agent FX Logo" width="140" />
</p>

<h1 align="center">Qamar AI agent FX</h1>

<p align="center">
  Local Windows Gold (<code>XAU/USD</code>) Trading Agent for Exness Web Terminal with 3D Liquid Glass Panel, Synced Live Chat, and Natural Pakistani Urdu Voice Call (Asad).
</p>

> **Demo First, Live Later:**  
> Always test on a **Demo** Exness account first. Qamar AI agent FX trades whichever Exness account is signed into **Qamar browser** (`qamar-browser/`). Switch to Live only after you have verified everything on Demo.

> [!IMPORTANT]
> **🔑 NVIDIA API Key Setup Guide (Highlighted Quick Start):**  
> Qamar AI Advisor aur Voice Chat chalane ke liye aap ko apni **free NVIDIA API Key** (`build.nvidia.com`) lagani hoti hai:  
> 1. **`https://build.nvidia.com`** khol kar free account sign in / verify karein.  
> 2. **Get API Key → Generate Key** par click karke apni private key (`nvapi-...` se shuru hoti hai) copy karein.  
> 3. **`run_agent.bat`** chalayein, panel par **`AI Key`** button dabaein, key paste karein aur **`Save Key`** par click karein *(ye local **`ai_key.txt`** mein save hoti hai — GitHub par kabhi upload nahi hoti)*.  
> *Full step-by-step setup neeche [Section 3](#3-first-time-login--nvidia-api-key-setup-highlighted) mein dekhein.*

---

## 1. Requirements

- **OS:** Windows 10 / 11 (64-bit)
- **Python:** Python 3.11 or 3.12 ([python.org](https://www.python.org/downloads/) — check **"Add python.exe to PATH"** during install)
- **Browser:** Google Chrome installed on Windows
- **Microphone & Speakers / Headset:** Required only when turning **Mic (Input)** ON for live voice calls
- **Internet Connection:** Required for Exness Web Terminal, ForexFactory USD news calendar, Microsoft Edge TTS (`ur-PK-AsadNeural`), and Qamar AI (Nemotron)

---

## 2. One-Click Installation (Fresh PC Setup)

1. **Download / Clone the repo:**
   ```bat
   git clone https://github.com/qamartrader/Qamar-Ai-Agent-.git
   cd Qamar-Ai-Agent-
   ```
   *(Or click **Code → Download ZIP**, extract the folder, and open it.)*

2. **Run the installer (`install.bat`):**
   - Double-click **`install.bat`** (creates `.venv`, installs all packages from `requirements.txt`, downloads Playwright Chromium, and verifies `config.yaml`).

   **OR install manually in Command Prompt / PowerShell:**
   ```bat
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install --upgrade pip
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   .venv\Scripts\playwright install chromium
   ```

3. **Create a Desktop Shortcut (Optional):**
   - Double-click **`make_desktop_icon.bat`** to place a **Trading Agent** icon (using `logo.ico`) on your Desktop.

---

## 3. First-Time Login & NVIDIA API Key Setup (Highlighted)

1. **Log into Exness inside Qamar browser:**
   - Double-click **`qamar_browser.bat`**.
   - Log into your Exness account manually and open the **XAU/USD** chart on **Exness Web Terminal**.
   - Close Qamar browser cleanly — your login session stays saved inside your local `qamar-browser/` folder (gitignored, never pushed to GitHub).

2. **🔑 Get & Add Your NVIDIA API Key (`build.nvidia.com`):**

   > [!TIP]
   > **Step-by-Step NVIDIA API Key Setup (`NVIDIA Nemotron` for Qamar AI & Live Voice Q&A):**
   > 1. **Open NVIDIA Build:** Go to [**https://build.nvidia.com**](https://build.nvidia.com) in Chrome and click **Login / Sign In** (you can sign in free with Google or an NVIDIA account).
   > 2. **Select Model & Generate Key:** Open any Nemotron model page (configured default: `nvidia/nemotron-3.5-super-vl-120b-a12b`), click **Get API Key** (or top-right profile → **API Keys**) → **Generate Key**.
   > 3. **Copy Your Key:** Copy the generated token immediately (it begins with `nvapi-...`). Keep it private!
   > 4. **Paste into Qamar Panel (`Recommended`):**
   >    - Double-click **`run_agent.bat`** to open the **Qamar AI agent FX** 3D Liquid Glass panel.
   >    - Click the **`AI Key`** button in the **`CONTROLS`** card.
   >    - Paste your `nvapi-...` key and click **`Save Key`**.
   >    - It writes securely to local **`ai_key.txt`** (automatically gitignored — never pushed to GitHub) and displays masked (`***...XXXX`).
   > 5. **Alternative (Windows Environment Variable):** Instead of the panel dialog, you may set `NVIDIA_API_KEY` (or `QAMAR_AI_API_KEY`) in Windows Environment Variables.
   > 6. **Without a Key (`ai.fail_open: false`):** When `ai_key.txt` is missing or Qamar AI is offline/unreachable, new entries pause in safe `WAIT` mode (`"Qamar AI offline hai — trade ruka hai"`), while local Voice (Asad Edge TTS + Whisper) and monitoring keep running safely.

   > [!CAUTION]
   > **Never share or upload `ai_key.txt`** (or paste your real key into GitHub, screenshots, or chat). Always regenerate a new key at **`build.nvidia.com`** if accidentally exposed.

---

## 4. Panel Guide, Live Chat & Asad Voice Call

- **Risk Level (`Applies to next trade`):** Choose `Normal` (`0.01 lot`), `Medium` (`0.02 lot`), `High` (`0.03 lot`), or `Low` (`0.005 lot • Safe`). Updates dynamically on the next trade without touching any open position.
- **Voice (Live Call) + Mic (Input):**
  - Speaks in a single clear Pakistani Urdu male voice: **Asad (`ur-PK-AsadNeural`)** via Edge TTS, with automatic number-to-Urdu-words (`3639.50` -> `"teen hazaar chhe sau untalis point paanch zero"`), trading pronunciation (`TP` -> `"take profit"`, `SL` -> `"stop loss"`, `XAU/USD` -> `"gold dollar"`), and [pronunciation_dict.json](pronunciation_dict.json).
  - **Mic is OFF by default (`mic_default: "off"`)** so the agent stays completely silent until you turn Mic ON using either the circular Mic icon in the header, the `Mic (Input)` toggle, or the **`Call`** button inside Chat.
  - Offline local **Whisper (`faster-whisper small`, fallback `base`)** listens with noise suppression, `1200ms` pause tolerance (survives mid-sentence breaths), and asks confirmation (`"Aap ne ye kaha tha ke '...'?"`) whenever speech confidence is low instead of guessing.
- **Header `Chat` Pill:** Opens/closes the synced Live Chat drawer without interrupting voice or trading. Typed questions and spoken voice turns share the same AI conversation, tools (live price, time, news, weather, web search, read-only project inspection), and history. Any user chat message immediately stops background commentary and enforces a `60s` quiet window before commentary resumes.
- **Trade Memory (`learning_journal`):** Records every opened and closed trade (`symbol`, `side`, `lot_size`, `entry_price`, `tp`, `sl`, `exit_price`, `pnl_usd`, `signal_reason`, `ai_confidence`, `news_status`, `spread`) isolated per Exness **`account_id`** (`learning_journal_<account>.jsonl`), warns with an advisory caution if the same setup lost 2+ times recently (without opening or blocking trades on its own), verifies every entry in the Exness panel (`verified_in_terminal` / `MISMATCH`), reconciles every `60s` (`reconcile_interval_seconds: 60`), checks account ID every `300s` (`5m`), marks `"unknown"` if the panel is unreadable, rescans DOM controls on layout updates (`dom_retry_wait_seconds: 1.0`), and uses Fail-Safe gates (`news_filter.fail_closed: true` with `30m` safe pause, missing spread/price/balance `WAIT`, corrupt config paused on `0.01` defaults).
- **Active Strategy (`strategy.name: "liquidity_trap"`, Unchanged):** Pure price action on `XAU/USD` (`M1`/`M5`/`M15`/`M30`/`1H` sweep, double trap, fake retest, break-and-retest, un-enticed reversal) with **customizable `1:3` TP/SL Ratio** (`rr_ratio: 3.0`, editable live `1.0..10.0` in panel `Risk` dialog) and `Decision Controller -> Risk Gate -> Execution` safety flow.
- **`News Filter (USD High -15/+30m)` & `Qamar AI Advisor`:** Automatically avoids trading during USD High-impact news windows (`fail_closed: true`: pauses `30m` if ForexFactory fails instead of guessing, with `max_spread: 0.60`), and uses `ai.fail_open: false` (offline AI / invalid JSON pauses entries instead of blind trading). Every trade opens with `10s` entry confirmation (`entry_confirm_timeout_seconds: 10`) and attached TP & SL verified on the broker row (`strict` `tpsl_fidelity`). Premature 25% pulls are removed; at `>=50%` profit (`breakeven_trigger_pct: 0.50`, `breakeven_offset: 0.0`), **cost-to-cost Breakeven (`SL = entry`, spread-safe) and `30%` trailing lock (`trailing_trigger_pct: 0.50`, `trailing_lock_pct: 0.30`)** activate after numeric confirmation on the Exness row.
- **Deterministic Risk Safety Gate (`Risk` button & Manual `Reset` button):**
  - Enforces **veto-only** protection (strategy/signals remain unchanged, and Qamar AI cannot override risk rules or pass invalid JSON):
    - **Daily Loss Limit (`3.0%` default, configurable):** Monitors realized + floating P/L, resets daily counters per `Asia/Karachi` midnight (`daily_reset_hour: 0`), blocks new entries when breached while leaving open TP/SL untouched.
    - **Equity Drawdown Lock (`5.0%` default, configurable):** Locks new entries if equity drops from peak while keeping open TP/SL intact.
    - **Custom Consecutive Loss Protection (`max_consecutive_losses: 3` default, `0=off`):** Counts only realized losses per account (win resets to `0`; breakeven closes keep count unchanged). Customizable lock duration (`day`, `cooldown`, `manual`), unlock mode (`manual` / `auto`), and post-lock first trade (`small_lot: 0.005`, `confirm` via button or `'haan'`, or `normal`).
    - **Manual Reset Required:** Safety locks persist in `risk_state.json` (corrupt state pauses locked) and unlock **only** when you click **`Reset`** on the panel.
    - **Additional Caps & Broker Guards:** Configurable `max_open_positions` (`1`), `max_total_exposure_lots`, duplicate-order cooldown/lock, TP/SL failure retry + emergency close/alert, fail-safe balance check (`WAIT` if unreadable), and open-position reconciliation after browser reconnect.
- **`? Guide` Button:** Opens the built-in quick guide dialog directly from the panel.

---

## 5. Stopping Safely (Kill Switch)

Stop trading and cut off all audio streams immediately (`<1s` shutdown) using any of:
- Red **`KILL SWITCH`** button on the panel
- Hotkey **`Ctrl+Shift+X`**
- **`Ctrl+C`** in the terminal window

Stopping does **not** force-close an open trade — your Stop Loss and Take Profit remain protected on Exness.

---

## 6. Verification & Diagnostics

Run the built-in system diagnostic or full logic test suite anytime:
```bat
diagnose.bat
```
or:
```bat
.venv\Scripts\python.exe tests/test_logic.py
```
and verify docs match `config.yaml`:
```bat
.venv\Scripts\python.exe check_docs_vs_config.py
```

---

## 7. Security Rules (Before Sharing or Pushing to GitHub)

- [`.gitignore`](.gitignore) automatically excludes `ai_key.txt`, `qamar-browser/`, `.venv/`, `models/`, runtime logs (`*.jsonl`, `*.log`), and `setup_done.txt`.
- **Never share or manually upload** `ai_key.txt` or `qamar-browser/` — they contain your private API key and active Exness session cookies.

---

## 8. Troubleshooting

| Issue | Fix |
|---|---|
| `Python not found` | Install Python 3.11 or 3.12 with **Add python.exe to PATH**, then re-run `install.bat`. |
| Missing module errors | Double-click `install.bat` or run `.venv\Scripts\python.exe -m pip install -r requirements.txt`. |
| `"Google Chrome not found"` | Install Google Chrome for Windows and press **START**. |
| `"Buy/Sell button not found"` | Run `qamar_browser.bat` and verify Exness is signed in on the **XAU/USD** tab. |
| `"Qamar browser is already running"` | Close the open Qamar Chrome window first and click **START** again. |
| No mic / speaker audio | Click the Mic/Call icon to turn Mic **ON** and check Windows default input/output audio devices. |
| Startup error in console | Check the last 25 lines of `launch_log.txt` or run `diagnose.bat`. |
