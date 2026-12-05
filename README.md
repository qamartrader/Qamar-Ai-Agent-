<p align="center">
  <img src="logo.png" alt="Qamar AI Agent FX Logo" width="140" />
</p>

<h1 align="center">Qamar AI agent FX</h1>

<p align="center">
  Local Windows &amp; Linux Gold (<code>XAU/USD</code>) Trading Agent for Exness Web Terminal with 3D Liquid Glass Panel, Synced Live Chat, Self-Audit Engine, and Natural Pakistani Urdu Voice Call (Asad).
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

- **OS:** Windows 10 / 11 (64-bit) **or** Linux Desktop (Ubuntu / Debian / Mint / Pop!_OS / Fedora / Arch with X11 or Wayland)
- **Python:** Python 3.11 or 3.12 (Windows: [python.org](https://www.python.org/downloads/) with **"Add python.exe to PATH"**; Linux: `python3`, `python3-venv`, `python3-tk`)
- **Browser:** Google Chrome installed (`chrome.exe` on Windows; `google-chrome-stable` on Linux)
- **Microphone & Speakers / Headset:** Required only when turning **Mic (Input)** ON for live voice calls (on Linux: `portaudio19-dev` / `portaudio` + `ffmpeg`, auto-checked by `install.sh`)
- **Internet Connection:** Required for Exness Web Terminal, ForexFactory USD news calendar, Microsoft Edge TTS (`ur-PK-AsadNeural`), and Qamar AI (Nemotron)

---

## 2. One-Click Installation (Fresh Windows / Linux Setup)

### Option A — Windows Setup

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

### Option B — Linux Setup (Ubuntu / Debian / Mint / Fedora / Arch)

1. **Clone the repository and run the Linux installer (`install.sh`):**
   ```bash
   git clone https://github.com/qamartrader/Qamar-Ai-Agent-.git
   cd Qamar-Ai-Agent-
   chmod +x *.sh
   ./install.sh
   ```
   `install.sh` automatically checks Python `3.10+` (`3.11`/`3.12` recommended), installs missing native Linux packages via `apt` / `dnf` / `pacman` / `zypper` (`python3-tk`, `python3-venv`, `portaudio`, `ffmpeg`), builds `.venv`, installs `requirements.txt` + Playwright runtime, checks Google Chrome, and verifies `config.yaml`.

   **OR install manually on Linux (Ubuntu/Debian example):**
   ```bash
   sudo apt update && sudo apt install -y python3 python3-venv python3-tk portaudio19-dev libportaudio2 ffmpeg
   python3 -m venv .venv
   .venv/bin/python -m pip install --upgrade pip
   .venv/bin/python -m pip install -r requirements.txt
   .venv/bin/playwright install chromium
   ```

   **Install Official Google Chrome on Linux (if not installed yet):**
   ```bash
   wget -qO /tmp/google-chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
   sudo apt install -y /tmp/google-chrome.deb && rm -f /tmp/google-chrome.deb
   ```
   *(Fedora/RHEL: `sudo dnf install -y https://dl.google.com/linux/direct/google-chrome-stable_current_x86_64.rpm`)*

2. **Create a Linux Desktop & App Menu Icon (Optional):**
   ```bash
   ./make_desktop_icon.sh
   ```

3. **Launch on Linux:**
   ```bash
   ./qamar_browser.sh   # First-time Exness login
   ./run_agent.sh       # Start Qamar AI Agent FX Panel
   ```

---

## 3. First-Time Login & NVIDIA API Key Setup (Highlighted)

1. **Log into Exness inside Qamar browser:**
   - **Windows:** Double-click **`qamar_browser.bat`** — **Linux:** run **`./qamar_browser.sh`**.
   - Log into your Exness account manually and open the **XAU/USD** chart on **Exness Web Terminal**.
   - Close Qamar browser cleanly — your login session stays saved inside your local `qamar-browser/` folder (gitignored, never pushed to GitHub).

2. **🔑 Get & Add Your NVIDIA API Key (`build.nvidia.com`):**

   > [!TIP]
   > **Step-by-Step NVIDIA API Key Setup (`NVIDIA Nemotron` for Qamar AI & Live Voice Q&A):**
   > 1. **Open NVIDIA Build:** Go to [**https://build.nvidia.com**](https://build.nvidia.com) in Chrome and click **Login / Sign In** (you can sign in free with Google or an NVIDIA account).
   > 2. **Select Model & Generate Key:** Open any Nemotron model page (configured default: `nvidia/nemotron-3.5-super-vl-120b-a12b`), click **Get API Key** (or top-right profile → **API Keys**) → **Generate Key**.
   > 3. **Copy Your Key:** Copy the generated token immediately (it begins with `nvapi-...`). Keep it private!
   > 4. **Paste into Qamar Panel (`Recommended`):**
   >    - Launch the panel (**Windows:** double-click **`run_agent.bat`** | **Linux:** run **`./run_agent.sh`**).
   >    - Click the **`AI Key`** button in the **`CONTROLS`** card.
   >    - Paste your `nvapi-...` key and click **`Save Key`**.
   >    - It writes securely to local **`ai_key.txt`** (automatically gitignored — never pushed to GitHub) and displays masked (`***...XXXX`).
   > 5. **Alternative (Environment Variable):** Set `NVIDIA_API_KEY` (or `QAMAR_AI_API_KEY`) in Windows Environment Variables or Linux shell (`export NVIDIA_API_KEY="nvapi-..."`).
   > 6. **Without a Key (`ai.fail_open: false`):** When `ai_key.txt` is missing or Qamar AI is offline/unreachable, new entries pause in safe `WAIT` mode (`"Qamar AI offline hai — trade ruka hai"`), while local Voice (Asad Edge TTS + Whisper) and monitoring keep running safely.

   > [!CAUTION]
   > **Never share or upload `ai_key.txt`** (or paste your real key into GitHub, screenshots, or chat). Always regenerate a new key at **`build.nvidia.com`** if accidentally exposed.

---

## 4. Panel Guide, Live Chat & Asad Voice Call

- **Risk Level (`Applies to next trade`):** Choose `Normal` (`0.01 lot`), `Medium` (`0.02 lot`), `High` (`0.03 lot`), or `Low` (`0.005 lot • Safe`). Updates dynamically on the next trade without touching any open position.
- **Voice + Advisor Voice + Mic (Input):**
  - Speaks in a single clear Pakistani Urdu male voice: **Asad (`ur-PK-AsadNeural`)** via Edge TTS, with automatic number-to-Urdu-words (`3639.50` -> `"teen hazaar chhe sau untalis point paanch zero"`), trading pronunciation (`TP` -> `"take profit"`, `SL` -> `"stop loss"`, `XAU/USD` -> `"gold dollar"`), and [pronunciation_dict.json](pronunciation_dict.json).
  - **`Voice` & `Advisor Voice` (`advisor_voice_enabled: true`, ON by default) are separated from `Mic (Input)` (`mic_default: "off"`, OFF by default):** Proactive trade advisor alerts and market narration speak aloud whenever **`Voice`** and **`Advisor Voice`** are ON — **even with `Mic` turned OFF**. Turning `Mic` OFF stops listening only and never mutes advisor or chat voice output. If Edge TTS fails, the panel alert banner, live chat, and `trades_log.jsonl` immediately report the error.
  - Offline local **Whisper (`faster-whisper small`, fallback `base`)** listens when Mic/Call or PTT is active, with noise suppression, `1200ms` pause tolerance, and confirmation (`"Aap ne ye kaha tha ke '...'?"`) whenever speech confidence is low instead of guessing.
- **Header `Chat` Pill:** Opens/closes the synced Live Chat drawer without interrupting voice or trading. Typed questions and spoken voice turns share the same AI conversation, tools (live price, time, news, weather, web search, read-only project inspection), and history. Any user chat message immediately stops background commentary and enforces a `60s` quiet window before routine commentary resumes.
- **Account Sync, Multi-Position & Trade Memory (`learning_journal`):**
  - Reads **all** open Exness positions (agent + manual). Bot trades resume cleanly from `learning_journal_<account>.jsonl` (`source="agent"`), while user manual trades are adopted veto-only: visible on the panel banner, included in total exposure/drawdown/floating checks, **never** modified (TP/SL untouched) or auto-closed by the agent, and recorded in `RiskGate` with broker-verified realized P/L upon close.
  - Verifies Exness `account_id` at startup and every `300s` (`5m`); if account ID cannot be read, pauses safely with **`Account UNKNOWN`** instead of guessing `"default"`. Reconciles open positions every `60s` (`reconcile_interval_seconds: 60`) and records warnings/cautions from prior trade outcomes per account.
- **Active Strategy (`strategy.name: "liquidity_trap"`, Unchanged):** Pure price action on `XAU/USD` (`M1`/`M5`/`M15`/`M30`/`1H` sweep, double trap, fake retest, break-and-retest, un-enticed reversal) with **customizable `1:3` TP/SL Ratio** (`rr_ratio: 3.0`, editable live `1.0..10.0` in panel `Risk` dialog) and `Decision Controller -> Risk Gate -> Execution` safety flow.
- **`News Filter (USD High -15/+30m)` & `Qamar AI Advisor`:** Automatically avoids trading during USD High-impact news windows (`fail_closed: true`: pauses `30m` if ForexFactory fails instead of guessing, with `max_spread: 0.60`), and uses `ai.fail_open: false` (offline AI / invalid JSON pauses entries instead of blind trading). Every trade opens with `10s` entry confirmation (`entry_confirm_timeout_seconds: 10`) and attached TP & SL verified on the broker row (`strict` `tpsl_fidelity`). Premature 25% pulls are removed; at `>=50%` profit (`breakeven_trigger_pct: 0.50`, `breakeven_offset: 0.0`), **cost-to-cost Breakeven (`SL = entry`, spread-safe) and `30%` trailing lock (`trailing_trigger_pct: 0.50`, `trailing_lock_pct: 0.30`)** activate after numeric confirmation on the Exness row.
- **Deterministic Risk Safety Gate (`Risk` button & Manual `Reset` button):**
  - Enforces **veto-only** protection (strategy/signals remain unchanged, and Qamar AI cannot override risk rules or pass invalid JSON):
    - **Daily Loss Limit (`$14.01` default in USD, `0=off`, live-editable):** Configured via `risk.daily_loss_limit_usd` (replaces `%` limit). Compares realized + floating daily P/L against the dollar limit, resets daily realized counters per `Asia/Karachi` midnight (`daily_reset_hour: 0`), and enforces a **Zero-Balance Guard** (if balance/equity is `0` or unreadable, pauses entries with panel alert `"Balance unknown — trading paused"`).
    - **Equity Drawdown Lock (`5.0%` default from peak equity, `0=off`):** Locks new entries if equity drops from peak while keeping open TP/SL intact.
    - **Consecutive Loss Protection (`max_consecutive_losses: 3` default, `0=off`):** Counts only realized losses per account (win resets to `0`; breakeven closes keep count unchanged) and shows `"Lagatar losses: X/Y"` directly on the panel. **Zero post-loss cooldown** (if not locked, next valid trade runs immediately) and normal configured lot size resumes after manual `Reset` (no small-lot override or post-lock dropdowns).
    - **Manual Reset Required:** Safety locks persist per-account (`risk_state_<account>.json`, corrupt state pauses locked) and unlock **only** when you click **`Reset`** on the panel.
    - **Live Limit Persistence & Caps:** Saving in the `Risk` dialog writes directly to `config.yaml` and refreshes panel status & dialog fields cleanly. Configurable `max_open_positions` (`1`), `max_total_exposure_lots` (`0.05`), duplicate-order entry lock, TP/SL failure retry + emergency close/alert, and fail-safe checks.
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

**Windows:**
```bat
diagnose.bat
```
or:
```bat
.venv\Scripts\python.exe tests/test_logic.py
.venv\Scripts\python.exe check_docs_vs_config.py
```

**Linux:**
```bash
./diagnose.sh
```
or:
```bash
.venv/bin/python tests/test_logic.py
.venv/bin/python check_docs_vs_config.py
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
| `"Buy/Sell button not found"` | Run `qamar_browser.bat` (Windows) or `./qamar_browser.sh` (Linux) and verify Exness is signed in on the **XAU/USD** tab. |
| `"Qamar browser is already running"` | Close the open Qamar Chrome window first and click **START** again. |
| Linux `tkinter` or audio missing | Run `./install.sh` (or `sudo apt install -y python3-tk portaudio19-dev libportaudio2 ffmpeg` on Ubuntu/Debian). |
| Linux global hotkey needs sudo | Normal on non-root Linux desktops: click **KILL SWITCH**, press `Ctrl+Shift+X` inside the focused panel, or press `Ctrl+C` in terminal. |
| No mic / speaker audio | Make sure **Voice** and **Advisor Voice** are **ON** for speaking (works even with Mic OFF); turn **Mic (Input)** ON to speak via microphone, and check OS default audio devices. |
| Startup error in console | Check the last 25 lines of `launch_log.txt`, or run `diagnose.bat` (Windows) / `./diagnose.sh` (Linux). |
