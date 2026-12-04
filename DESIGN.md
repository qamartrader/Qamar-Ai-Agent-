# Qamar AI Agent FX - Design & Edge Cases (DESIGN.md)

## 1. Bunyadi Pehchan aur Maqsad
- **Agent ka naam:** Qamar AI agent FX (hamesha spelling: `Q-A-M-A-R`)
- **Browser ka naam:** Qamar browser (apna alag browser, profile folder: `qamar-browser/`)
- **Market / Symbol:** Sirf Gold (`XAU/USD`)
- **Terminal:** Exness Web Terminal (`https://my.exness.market/webtrading/`)
- **Platform:** Windows 11 Pro laptop (local Python program, koi cloud/server nahi)
- **Zabaan:** Roman Urdu + zaroori English technical alfaz (panel, voice, docs)
- **Workflow:** Demo mechanics verified. Active default strategy is **Liquidity Trap (`liquidity_trap`)** from the Institutional Execution Blueprint, with **Same Level Rule (`same_level_rule`)** also preserved in `strategy.py` (`config.yaml` switchable, `random_test_mode: false`).

---

## 2. Saat (7) Ghair-Muzakara Usool (Non-Negotiable Rules)
1. **Tasdeeq ke baghair koi trade nahi:** Price, lot, aur TP/SL wazeh aur verified na ho to trade skip/cancel.
2. **Fixed coordinates kabhi nahi:** Har control har action se pehle DOM/text/role se fresh dhoonda jayega; koi locator cache nahi.
3. **Ek waqt par sirf ek open trade:** Doosri trade tabhi khulegi jab pehli band ho jaye.
4. **Koi trade baghair TP/SL ke khuli nahi rahegi:** Order open hote hi asal entry price par TP/SL lagega; TP/SL fail ho to position foran band karne ki koshish (Case 6).
5. **Andha click nahi:** Control na mile to `ControlNotFoundError` ke saath agent rukega, voice + panel par wajah batayega.
6. **Koi martingale ya recovery trick nahi:** Loss ke baad lot nahi barhana; sirf `post_loss_action` (abhi `"none"`) follow hoga.
7. **Kill switch hamesha kaam kare:** Panel ka laal `KILL SWITCH` button, hotkey `Ctrl+Shift+X`, aur terminal `Ctrl+C` teeno se max 2 second mein loop ruke.

---

## 3. Tamam Requirements (Section 1)
| Requirement | Faisla |
|---|---|
| Local execution | User ke Windows laptop par local Python app (`agent.py`). `auto_start: true` launch par khud START karta hai (`--no-auto-start` optional), dead-PID `agent.lock` khud clear hota hai, aur `candles_cache.jsonl` restart par fresh M1 candles restore karta hai. |
| Terminal & Market | Sirf `XAU/USD` Exness Web Terminal par. |
| Smart detection | Text/role/label-based Playwright locators + verify-after-write. |
| TP / SL lazmi | Har trade par TP aur SL lagana lazmi; **custom TP/SL Ratio default `1:3`** (`rr_ratio: 3.0`, Panel `Risk` dialog se `1.0..10.0` live editable aur `user_settings.json` + `config.yaml` mein saved; fallback `5.0`/`3.0`). |
| Trailing & Breakeven rule | **`tpsl_fidelity: "strict"`** (`config.yaml` default): Purana `25%` BE hata diya gaya hai. **`>=50%` target** (`breakeven_trigger_pct: 0.50`, `breakeven_offset: 0.0`) par cost-to-cost BE (`SL = entry`, spread-safe) aur **`50%` target** (`trailing_trigger_pct: 0.50`) par `trailing_lock_pct: 0.30` (30% profit lock) broker numeric verify ke saath chalta hai. |
| Risk panel | Tkinter UI: `Normal` (`0.01`), `Medium` (`0.02`), `High` (`0.03`), `Low` (`0.005` - safe half lot). |
| News filter | Sirf `USD` + `High` impact news par `-15` min pehle se `+30` min baad tak nayi trade band (`fail_closed: true`: calendar fail par `30m` fail-safe pause); khuli trade aur trailing chalti rahegi. |
| Loss ke baad rule | **Zero cooldown after loss** — lagatar lock na laga ho to agli valid trade foran chal sakti hai. **Consecutive Loss Protection (`max_consecutive_losses: 3` default, `0=off`)**: sirf realized losses per-account ginti (win=`0`, BE close unchanged), `"Lagatar losses: X/Y"` panel par, aur lock **sirf manual `Reset` button** se khulta hai; unlock ke baad normal configured lot dubara chalta hai. |
| Balance point | `balance_point: null` (Zero-Balance B6 Rule: balance/equity `<= 0` ya unreadable par daily loss guard disarm nahi hota — new entries WAIT + `"Balance unknown — trading paused"` alert). |
| Daily Loss & Drawdown Gate | `risk_gate.py`: **`daily_loss_limit_usd: 14.01`** (USD mein daily realized + floating loss limit, `0=off`; zero/unreadable par entries blocked), **`equity_drawdown_lock_pct: 5.0`** (`5.0%` peak equity drawdown lock), `Asia/Karachi` midnight reset (`daily_reset_hour: 0`), aur lock **sirf manual `Reset` button se** khulega (`Save Limits` disk + UI refresh verified; open TP/SL intact). |
| Voice & Tools (`live_voice.py`, `voice.py`, `assistant_tools.py`, `advisor.py`) | Ek hi natural Pakistani Urdu male voice **Asad (`ur-PK-AsadNeural`)** via Edge TTS. **`Voice` + `Advisor Voice` (`advisor_voice_enabled: true`)** **`Mic (Input)` (`mic_default: "off"`)** se bilkul alag hain: Mic OFF hone par bhi Advisor aur narration bolti hain; TTS failure panel alert + chat + journal par dikhaya jata hai. `faster-whisper` (`small`, fallback `base`) auto Urdu+English STT, `OpenAI` streaming Qamar AI + tools + proactive `TradingAdvisor` mashwara (never auto-executes). |
| Account Sync & Trade Memory (`learning_journal.py`, `trade_engine.py`) | Har open Exness position read hoti hai (bot trades `learning_journal_<account_id>.jsonl` `source="agent"` se resume; manual trades veto-only adopt hoti hain, TP/SL kabhi nahi chhedte, close par broker-verified realized P/L record hota hai). Startup + har `300s` par account check (unreadable par **`Account UNKNOWN`** pause), har `60s` par panel reconciliation (`unknown` jab unreadable). |
| TP/SL Fidelity (`trade_engine.py`, `config.yaml`) | **`tpsl_fidelity: "strict"`** (kabhi off nahi ho sakta): trade ke saath lagaye gaye TP/SL ko kabhi cut, badla ya jaldi close nahi kiya jata — tabdeeli sirf automatic `50% -> 30%` trailing rule ya user ki wazeh ijazat (`"haan"`) se hoti hai. |
| Qamar AI (`ai_advisor.py`) | Multi-timeframe (`1M/5M/15M/30M/1H`) live confirmation + autonomous MTF entries (`max_sl_distance <= 5.00`, `min_rr >= 2.0`), `consult_cooldown_seconds: 15`, **`ai.fail_open: false`** (`config.yaml` default: key missing ya AI offline par `WAIT` `"Qamar AI offline hai"`). Private key `ai_key.txt` mein (panel `AI Key` button se) aur masked as `***...XXXX`. |
| Mode-agnostic | Agent ke andar koi demo/live flag nahi; jo account Qamar browser mein login hoga usi par trade hogi. |
| Account-type agnostic | Standard, Zero ya koi bhi account ho - screen/DOM dekh kar kaam karega. |
| Active Strategy (`strategy.py`) | Default `liquidity_trap`: Real-time multi-timeframe (`1H`, `30M`, `15M`, `5M`, `1M`) scanning + fast intrabar execution (`intrabar_entry: true`, `mtf_scan: true`, `forbid_late_candle_seconds: 5`, `trade_cooldown_seconds: 10`), FFLC chop filtering, 3-Step Break-and-Retest continuations, Un-enticed reversals, V/A/W/M Stop-Loss Hunting, Anchor 1->2 Wick Trendlines & Double Traps, 4-Phase Fake Retests, Spatial Gap `<= 0.35`, Level-to-Level `$2` TP shave; SL capped at `$5` / `5.0`, **`1:3` custom R:R TP** (`rr_ratio: 3.0`), swift 3-candle exit `>= 0.50` + Immediate Profitability stagnation exit at `4` candles, `max_spread: 0.60`. Also supports `same_level_rule` via `config.yaml`. |

---

## 4. Qamar Browser Architecture aur Security
- **Installed Google Chrome:** `launch_persistent_context(..., channel="chrome")` - Playwright ka bundled Chromium kabhi istemal nahi hoga kyunke Exness bot-check use pehchan leti hai.
- **Persistent profile:** Project folder ke andar `qamar-browser/` (login cookies aur clearance yahin save hoti hain).
- **User ka aam Chrome:** Bilkul alag hai; agent use kabhi nahi chhoota. Purana `chrome_debug` / `9222` wala tareeqa mukammal khatam hai.
- **Anti-bot hardening:** `--disable-blink-features=AutomationControlled` aur `STEALTH_INIT_SCRIPT` (`navigator.webdriver` undefined, `window.chrome.runtime` stub); user-agent asal Chrome ka default rehta hai.
- **START par attach-or-launch:** Pehle se chal rahe Qamar browser se andaruni link (`_QAMAR_LINK = 9223`) ke zariye attach ki koshish; warna `qamar-browser/` profile se naya Qamar browser launch. Terminal milne par tab title `"Qamar browser - XAU/USD"` set hoga.
- **Password & Security:** Agent password kabhi nahi mangta, nahi bharta, nahi save karta. `qamar-browser/` folder kisi ko share/copy nahi karna chahiye.

---

## 5. 29 Edge Cases aur Un ke Faisle (Section 13)

| # | Edge Case | Faisla |
|---|---|---|
| 1 | Buy/Sell button na mile | 3 retries, har dafa 2s waqfa (`LOCATE_TIMEOUT_MS=3000`, `LOCATE_RETRIES=3`, `LOCATE_RETRY_WAIT_S=2`). Na mile to agent ruke, voice + panel `"STOPPED - Buy/Sell nahi mila"`. Guess karke click kabhi nahi. |
| 2 | Terminal slow / page load ho raha ho | Har locate par explicit visible wait (3s). `start()` mein load ke baad wait + Buy/Sell check. Retry logic slow network sambhalta hai. |
| 3 | Login session khatam (login page aa jaye) | Case 1 jaisa samjho. Agent password kabhi nahi bharega. Voice + panel: `"Qamar browser ki window mein Exness login karo, phir dobara START dabao."` (ya pehli wait mein 60s intezaar). |
| 4 | Price parhne mein masla | Comma hatao (`_parse_number`). Number na nikle to price unknown - trade skip, log, agle poll par dobara. Purani price par trade kabhi nahi. |
| 5 | Volume set na ho / wapas badal jaye | Fill ke baad dobara parho; farq `0.001` se zyada ho ya field na mile to `TerminalError` aur trade cancel. |
| 6 | Order khul gaya, TP/SL fail (CRITICAL) | Foran `close_first_position()` se band karne ki koshish + screenshot + journal `"error"` (`tp_sl_failed`). Band ho to `"closed-unprotected"`. Na ho to zor se voice warning, panel laal status `"KHATRA: trade khuli hai, TP/SL nahi laga!"`, aur har 10s baad TP/SL lagane ki koshish jab tak lag jaye ya trade band ho. |
| 7 | Trailing SL move fail | Purana SL barkarar - panic nahi. Log + voice warning. Agle poll par dobara; max 3 dafa jaldi, phir har 30s baad ek dafa. SL kabhi hatao nahi, sirf profit ki taraf aage move karo. |
| 8 | News ka waqt | Sirf nayi trade band (`-15` min se `+30` min); khuli trade + trailing chalti rahegi. Block shuru par ek dafa voice (resume waqt ke saath). Waqt poora hone par khud resume. |
| 9 | News calendar download na ho | **`fail_closed: true` (Fail-Safe):** Calendar fail ho to `30m` safe pause + user ko ittila (andha trade nahi). |
| 10 | Internet disconnect / browser crash / reload | `reconnect()` + account ID confirm + `reconcile_positions()` (har `60s` bhi). Panel unreadable ho to `"unknown"` likho, assume mat karo. |
| 11 | Kill switch | `request_stop()` -> loop max 2s mein rukega. Khuli trade force-close nahi (TP/SL hifazat hai). Browser band (agar khud khola ho), journal safe, lock drop, panel `STOPPED`. Hotkey fail ho to startup warning; button + `Ctrl+C` hamesha chalenge. |
| 12 | Pehle se ek se zyada positions khuli hon | Agent sirf ek trade manage karta hai. Shuru mein position khuli mile to nayi trade nahi; pehli ke band hone ka intezaar + user ko ittila. Apni trade ki pehchan journal ke time + side + volume se. |
| 13 | Stale element / page structure badal jaye | Har action par fresh DOM scan; 3 retries (`1s` gap) + page rescan fallback; phir bhi na mile to trading pause + `page_changes.jsonl` log. |
| 14 | Double order ka khatra | Buy/Sell par ek hi click. Phir `positions` mein baseline count vs new position tasdeeq (`10s`, `entry_confirm_timeout_seconds: 10`). Tasdeeq na ho to `error_entry_unconfirmed.png` screenshot aur dobara click nahi. |
| 15 | Click ke baad confirmation dialog | Order click ke baad 1s waqfa, phir 3s tak `"Confirm"` / `"Place order"` button check; nazar aaye to dabao, warna tasdeeq step par aage barho. |
| 16 | Slippage - click se pehle ki price vs asal entry | TP/SL hamesha asal entry price (`positions` list se, gold range `1000..10000`) par. Na mile to fresh mid price best-effort, bilkul na mile to entry abort; TP/SL fail par Case 6 flow. |
| 17 | Balance / Spread parhna fail | **Fail-Safe WAIT:** Live market data, spread, ya balance unreadable ho to nayi trade pause (`WAIT`). Balance <= `balance_point` par nayi trades band. |
| 18 | Risk level trade ke darmiyan badal jaye | Naya level agli trade se laagu. Khuli trade ka lot/TP/SL nahi badlega. |
| 19 | Voice / Mic / Live Call fail | Print / neural fallback - trading loop hamesha chalta rahega. Bolna ya sunna kabhi trade ko block nahi karta (isolated daemon threads). |
| 20 | Timezone masla (news) | Feed ka US Eastern (`America/New_York`) waqt `Asia/Karachi` mein convert. Windows par `tzdata` lazmi. Na mile to UTC fallback + startup warning. |
| 21 | Random test mode | Sirf entries random - lot, TP/SL, trailing, news filter sab asal jaisa. Har random faisla journal mein. `random_test_mode: false` aur strategy na ho to agent wait karega aur `"strategy nahi hai"` batayega. |
| 22 | Qamar browser - apna alag browser | Persistent context, profile `qamar-browser/`. Aam Chrome alag. `start()` pehle running Qamar browser se judne ki koshish karega, warna profile se naya kholega. |
| 23 | Pehli dafa login (profile khaali) | Login page aana ghalti nahi. Agent `wait_for_terminal(60)` mein 60s intezaar + panel par saaf hidayat. Login hote hi khud aage; 60s mein na ho to ruk jaye. |
| 24 | Profile locked - agent pehle se chal raha ho | Crash nahi - saaf Roman Urdu message: `"Qamar browser pehle se chal raha hai - purani window band karke dobara START dabao."` Profile folder kabhi delete nahi karna. |
| 25 | User Qamar browser beech mein band kar de | Agla action fail -> Case 10 wala 1-time reconnect (`qamar-browser/` se dobara open), terminal tab dhoondh kar jaari rakho. |
| 26 | Session expire (logout) | Case 3 jaisa: agent rukega, `"Qamar browser ki window mein Exness login karo, phir dobara START dabao."` batayega, password kabhi nahi bharega. |
| 27 | Project folder share/copy mat karo | `qamar-browser/` mein live login cookies hain. Share/backup se pehle `qamar-browser/` delete karo. Config aur README mein wazeh warning. |
| 28 | Exness bot-check page | Installed Chrome (`channel="chrome"`) + stealth hardening. Chrome na ho to `"Google Chrome nahi mila - pehle Google Chrome install karo, phir START dabao."` Verification page aaye to 60s wait; timeout par alag message ke window mein verification ek dafa khud poori karo. |
| 29 | `qamar_browser.bat` wali file | Sirf Qamar browser kholti hai (`installed Chrome` + `qamar-browser/` + Exness URL). Pehle se khula ho to `/json/version` + `/json/new` se usi window mein tab. Agent chal raha ho to dobara mat chalao. |

---

## 6. Configured Defaults & Future Hooks
- `risk.lots.Low`: `0.005` (`0.01 / 2`, safe lot; volume precision `.3f`).
- `risk.balance_point` / `risk.post_loss.balance_point`: `null` (configurable future hook).
- `risk.post_loss_action` / `risk.post_loss.action`: `"none"` (configurable future hook; martingale/recovery forbidden).
- `trading.rr_ratio` / `strategy.rr_ratio`: `3.0` (`1:3` custom R:R default, editable `1.0..10.0` in Panel `Risk` dialog and synced to `user_settings.json`).
- Strategy: **Liquidity Trap (`liquidity_trap`)** active default (`same_level_rule` supported via `config.yaml`, `random_test_mode: false`).
- Daily Loss (`$14.01` USD, `daily_loss_limit_usd`), Drawdown (`5.0%` from peak equity), & Consecutive Loss Gate (`max_losses: 3` default, manual `Reset` required, zero cooldown, normal lot): Configurable via `config.yaml` and Panel `Risk` dialog (`Save Limits` persists to `config.yaml` and refreshes live UI).
