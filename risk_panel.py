"""Qamar AI agent FX ke liye 3D Liquid Glass Tkinter Risk Panel + Synced Live Chat."""

from __future__ import annotations

import ctypes
from datetime import datetime
from pathlib import Path
import queue
import re
import tkinter as tk
from typing import Any, Callable

from ai_advisor import mask_api_key, resolve_api_key, save_api_key
from glass_renderer import (
    make_backdrop_image,
    make_gel_button_image,
    make_glass_card_image,
    make_glass_row_image,
    make_logo_badge_image,
    make_radio_orb_image,
    make_switch_knob_image,
    make_switch_track_image,
)
from config_loader import save_risk_settings
from news_filter import NewsFilter
from state import AgentState, format_lot
from user_settings import ASAD_VOICE_ID, get_user_rr_ratio, set_user_rr_ratio

PROJECT_ROOT = Path(__file__).resolve().parent
_CHAT_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]+")


class RiskPanel:
    """3D Liquid Glass panel: risk levels, controls, Muse Mic button, Chat drawer, START & KILL SWITCH."""

    WIDTH = 420
    HEIGHT = 740

    def __init__(
        self,
        config: dict[str, Any],
        state: AgentState,
        on_start: Callable[[], None],
        on_kill: Callable[[], None],
        news_filter: NewsFilter | None = None,
        auto_start: bool | None = None,
        *,
        on_chat_send: Callable[[str], Any] | None = None,
        on_mic_change: Callable[[bool], Any] | None = None,
        on_voice_toggle: Callable[[bool], Any] | None = None,
        on_advisor_voice_toggle: Callable[[bool], Any] | None = None,
        on_ptt_start: Callable[[], None] | None = None,
        on_ptt_stop: Callable[[], None] | None = None,
        get_chat_history: Callable[[], list[dict[str, Any]]] | None = None,
        user_settings_path: str | Path | None = None,
        config_path: str | Path | None = None,
        on_risk_reset: Callable[[], Any] | None = None,
        on_risk_limits_save: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self.config = config
        self.state = state
        self.on_start = on_start
        self.on_kill = on_kill
        self.news_filter = news_filter
        self.auto_start = (
            bool(config.get("trading", {}).get("auto_start", True))
            if auto_start is None
            else bool(auto_start)
        )
        self.on_chat_send = on_chat_send
        self.on_mic_change = on_mic_change
        self.on_voice_toggle = on_voice_toggle
        self.on_advisor_voice_toggle = on_advisor_voice_toggle
        self.on_ptt_start = on_ptt_start
        self.on_ptt_stop = on_ptt_stop
        self.get_chat_history = get_chat_history
        self.user_settings_path = Path(user_settings_path) if user_settings_path is not None else None
        self.config_path = Path(config_path).resolve() if config_path is not None else None
        self.on_risk_reset = on_risk_reset
        self.on_risk_limits_save = on_risk_limits_save

        self.agent_name = str(config.get("agent_name", "Qamar AI agent FX"))
        self.hotkey = str(config.get("safety", {}).get("kill_switch_hotkey", "ctrl+shift+x"))
        self._hotkey_registered = False
        self._hover_target: str | None = None
        self._pressed_target: str | None = None
        self._guide_win: tk.Toplevel | None = None
        self._ai_win: tk.Toplevel | None = None
        self._risk_win: tk.Toplevel | None = None
        self._risk_vars: dict[str, tk.StringVar] = {}
        self._chat_win: tk.Toplevel | None = None
        self._chat_text_widget: tk.Text | None = None
        self._chat_entry_var: tk.StringVar | None = None
        self._chat_entry: tk.Entry | None = None
        self._chat_mic_btn: tk.Button | None = None
        self._ptt_btn: tk.Button | None = None
        self._ptt_holding: bool = False
        self._chat_ui_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._rendered_chat_text: dict[str, str] = {}
        self._sprites: dict[str, tk.PhotoImage] = {}

        fixed_voice = str(config.get("tts", {}).get("voice", ASAD_VOICE_ID)).strip() or ASAD_VOICE_ID
        self.state.set_selected_voice(fixed_voice)

        self.root = tk.Tk()
        self.root.title(self.agent_name)
        self.root.geometry(f"{self.WIDTH}x{self.HEIGHT}")
        self.root.resizable(False, False)
        self.root.configure(bg="#04070e")
        self._load_icon()
        self._apply_windows_glass_chrome()
        self._init_glass_sprites()

        self.canvas = tk.Canvas(
            self.root,
            width=self.WIDTH,
            height=self.HEIGHT,
            bg="#04070e",
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(fill="both", expand=True)

        self._risk_rows: dict[str, dict[str, Any]] = {}
        self._voice_switch: dict[str, Any] = {}
        self._advisor_voice_switch: dict[str, Any] = {}
        self._mic_switch: dict[str, Any] = {}
        self._news_switch: dict[str, Any] = {}
        self._ai_switch: dict[str, Any] = {}
        self._chat_btn_ids: dict[str, Any] = {}
        self._call_mic_btn_ids: dict[str, Any] = {}
        self._risk_cfg_btn_ids: dict[str, Any] = {}
        self._ai_key_btn_ids: dict[str, Any] = {}
        self._guide_btn_ids: dict[str, Any] = {}
        self._start_btn_ids: dict[str, Any] = {}
        self._kill_btn_ids: dict[str, Any] = {}
        self._reset_btn_ids: dict[str, Any] = {}
        self._status_pill: int = 0
        self._risk_pill: int = 0

        self._draw_backdrop()
        self._draw_header()
        self._draw_risk_card()
        self._draw_options_card()
        self._draw_action_buttons()
        self._draw_footer_card()

        self._register_hotkey()
        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)
        self._sync_controls()
        self.root.after(400, self._refresh_status)
        self.root.after(120, self._drain_chat_queue)

    def _apply_windows_glass_chrome(self) -> None:
        try:
            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            dwm = ctypes.windll.dwmapi
            dark_title = ctypes.c_int(1)
            dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_title), ctypes.sizeof(dark_title))
            rounded = ctypes.c_int(2)
            dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(rounded), ctypes.sizeof(rounded))
            border_bgr = ctypes.c_int(0x00F5C593)
            dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_bgr), ctypes.sizeof(border_bgr))
        except Exception:
            pass

    def _init_glass_sprites(self) -> None:
        m = self.root
        s = self._sprites
        s["backdrop"] = make_backdrop_image(self.WIDTH, self.HEIGHT, master=m)
        s["card_hdr"] = make_glass_card_image(394, 72, radius=20.0, master=m)
        s["card_risk"] = make_glass_card_image(394, 184, radius=20.0, master=m)
        s["card_ctrl"] = make_glass_card_image(394, 204, radius=20.0, master=m)
        s["card_foot"] = make_glass_card_image(394, 168, radius=20.0, master=m)

        s["row_gold"] = make_glass_row_image(368, 34, radius=13.0, variant="gold", master=m)
        s["row_ice"] = make_glass_row_image(368, 34, radius=13.0, variant="ice", master=m)
        s["row_hover"] = make_glass_row_image(368, 34, radius=13.0, variant="hover", master=m)

        s["sub_status"] = make_glass_row_image(368, 38, radius=13.0, variant="ice", master=m)
        s["sub_status_alert"] = make_glass_row_image(368, 38, radius=13.0, variant="alert", master=m)
        s["sub_trade"] = make_glass_row_image(368, 30, radius=11.0, variant="ice", master=m)
        s["sub_risk"] = make_glass_row_image(294, 28, radius=11.0, variant="ice", master=m)
        s["sub_risk_alert"] = make_glass_row_image(294, 28, radius=11.0, variant="alert", master=m)

        s["orb_on"] = make_radio_orb_image(24, selected=True, master=m)
        s["orb_off"] = make_radio_orb_image(24, selected=False, master=m)
        s["sw_on"] = make_switch_track_image(50, 24, on=True, master=m)
        s["sw_off"] = make_switch_track_image(50, 24, on=False, master=m)
        s["sw_knob"] = make_switch_knob_image(20, master=m)

        s["btn_start"] = make_gel_button_image(190, 54, theme="green", hover=False, master=m)
        s["btn_start_h"] = make_gel_button_image(190, 54, theme="green", hover=True, master=m)
        s["btn_start_p"] = make_gel_button_image(190, 54, theme="green", pressed=True, master=m)
        s["btn_run"] = make_gel_button_image(190, 54, theme="green_soft", hover=False, master=m)
        s["btn_kill"] = make_gel_button_image(190, 54, theme="red", hover=False, master=m)
        s["btn_kill_h"] = make_gel_button_image(190, 54, theme="red", hover=True, master=m)
        s["btn_kill_p"] = make_gel_button_image(190, 54, theme="red", pressed=True, master=m)
        s["btn_chat_off"] = make_gel_button_image(88, 36, theme="chat_off", hover=False, master=m)
        s["btn_chat_off_h"] = make_gel_button_image(88, 36, theme="chat_off", hover=True, master=m)
        s["btn_chat_on"] = make_gel_button_image(88, 36, theme="chat_on", hover=False, master=m)
        s["btn_chat_on_h"] = make_gel_button_image(88, 36, theme="chat_on", hover=True, master=m)
        s["btn_mic_off"] = make_gel_button_image(42, 36, theme="mic_off", hover=False, master=m)
        s["btn_mic_off_h"] = make_gel_button_image(42, 36, theme="mic_off", hover=True, master=m)
        s["btn_mic_on"] = make_gel_button_image(42, 36, theme="mic_on", hover=False, master=m)
        s["btn_mic_on_h"] = make_gel_button_image(42, 36, theme="mic_on", hover=True, master=m)
        s["btn_aqua_risk"] = make_gel_button_image(62, 26, theme="aqua", hover=False, master=m)
        s["btn_aqua_risk_h"] = make_gel_button_image(62, 26, theme="aqua", hover=True, master=m)
        s["btn_aqua_key"] = make_gel_button_image(76, 26, theme="aqua", hover=False, master=m)
        s["btn_aqua_key_h"] = make_gel_button_image(76, 26, theme="aqua", hover=True, master=m)
        s["btn_aqua_guide"] = make_gel_button_image(68, 26, theme="aqua", hover=False, master=m)
        s["btn_aqua_guide_h"] = make_gel_button_image(68, 26, theme="aqua", hover=True, master=m)
        s["btn_reset"] = make_gel_button_image(68, 28, theme="aqua", hover=False, master=m)
        s["btn_reset_h"] = make_gel_button_image(68, 28, theme="aqua", hover=True, master=m)
        s["btn_reset_hot"] = make_gel_button_image(68, 28, theme="green", hover=False, master=m)
        s["btn_reset_hot_h"] = make_gel_button_image(68, 28, theme="green", hover=True, master=m)

    def _load_icon(self) -> None:
        self._icon_img = None
        logo_png = PROJECT_ROOT / "logo.png"
        if logo_png.exists():
            try:
                self._icon_img = tk.PhotoImage(file=str(logo_png), master=self.root)
                title_icon = make_logo_badge_image(logo_png, size=32, master=self.root)
                if title_icon is not None:
                    self._title_icon_img = title_icon
                    self.root.iconphoto(True, self._title_icon_img, self._icon_img)
                else:
                    self.root.iconphoto(True, self._icon_img)
            except Exception:
                self._icon_img = None

    def _draw_backdrop(self) -> None:
        self.canvas.create_image(self.WIDTH // 2, self.HEIGHT // 2, image=self._sprites["backdrop"])

    def _draw_header(self) -> None:
        c = self.canvas
        c.create_image(210, 48, image=self._sprites["card_hdr"])

        # Crisp circular glowing Qamar emblem (Lanczos-scaled to avoid jagged subsample)
        self._badge_img = make_logo_badge_image(PROJECT_ROOT / "logo.png", size=48, master=self.root)
        if self._badge_img is not None:
            c.create_image(47, 48, image=self._badge_img)
        elif self._icon_img is not None:
            try:
                self._badge_img = self._icon_img.subsample(5, 5)
                c.create_image(47, 48, image=self._badge_img)
            except Exception:
                self._draw_gold_badge(47, 48)
        else:
            self._draw_gold_badge(47, 48)

        c.create_text(
            78, 37, anchor="w", text=self.agent_name,
            font=("Segoe UI", 12, "bold"), fill="#0f172a",
        )
        symbol = self.config.get("terminal", {}).get("symbol", "XAU/USD")
        c.create_text(
            78, 59, anchor="w", text=f"{symbol} \u2022 Exness Web Terminal",
            font=("Segoe UI", 8, "bold"), fill="#334155",
        )

        # Muse-style single-tap Mic/Call icon right beside Chat pill
        mx, my = 285, 48
        m_bg = c.create_image(mx, my, image=self._sprites["btn_mic_off"], tags=("btn_call_mic",))
        m_head = c.create_oval(mx - 4, my - 8, mx + 4, my, fill="#1e3a8a", outline="", tags=("btn_call_mic",))
        m_arc = c.create_arc(mx - 7, my - 4, mx + 7, my + 5, start=180, extent=180, style=tk.ARC, outline="#1e3a8a", width=1.8, tags=("btn_call_mic",))
        m_stem = c.create_line(mx, my + 5, mx, my + 9, fill="#1e3a8a", width=1.8, tags=("btn_call_mic",))
        m_base = c.create_line(mx - 4, my + 9, mx + 4, my + 9, fill="#1e3a8a", width=1.8, tags=("btn_call_mic",))
        self._call_mic_btn_ids = {"bg": m_bg, "head": m_head, "arc": m_arc, "stem": m_stem, "base": m_base}
        c.tag_bind("btn_call_mic", "<Button-1>", lambda _e: self._flash_press("btn_call_mic", self.toggle_mic))
        c.tag_bind("btn_call_mic", "<Enter>", lambda _e: self._set_hover("btn_call_mic"))
        c.tag_bind("btn_call_mic", "<Leave>", lambda _e: self._set_hover(None))

        # Glowing 3D Chat pill replacing static LIVE pill
        c_bg = c.create_image(352, 48, image=self._sprites["btn_chat_off"], tags=("btn_chat",))
        c_dot = c.create_oval(320, 42, 331, 54, fill="#16a34a", outline="#bbf7d0", width=1.2, tags=("btn_chat",))
        c_lbl = c.create_text(
            362, 48, anchor="center", text="\U0001F4AC Chat",
            font=("Segoe UI", 10, "bold"), fill="#065f46", tags=("btn_chat",),
        )
        self._chat_btn_ids = {"rim": c_bg, "bg": c_bg, "dot": c_dot, "lbl": c_lbl}
        c.tag_bind("btn_chat", "<Button-1>", lambda _e: self._flash_press("btn_chat", self.toggle_chat))
        c.tag_bind("btn_chat", "<Enter>", lambda _e: self._set_hover("btn_chat"))
        c.tag_bind("btn_chat", "<Leave>", lambda _e: self._set_hover(None))

    def _draw_gold_badge(self, cx: float, cy: float) -> None:
        c = self.canvas
        c.create_oval(cx - 15, cy - 15, cx + 15, cy + 15, fill="#f5b82e", outline="#d97706", width=1.4)
        c.create_text(cx, cy, text="Q", font=("Segoe UI", 13, "bold"), fill="#0f172a")

    def _draw_risk_card(self) -> None:
        c = self.canvas
        c.create_image(210, 184, image=self._sprites["card_risk"])
        c.create_text(30, 111, anchor="w", text="RISK LEVEL", font=("Segoe UI", 9, "bold"), fill="#1d4ed8")
        c.create_text(self.WIDTH - 30, 111, anchor="e", text="Applies to next trade", font=("Segoe UI", 9, "bold"), fill="#d97706")

        cy = 144
        step_y = 37
        for level, lot in self.state.lots_map().items():
            tag = f"risk_{level}"
            bg = c.create_image(210, cy, image=self._sprites["row_ice"], tags=(tag,))
            ring = c.create_image(44, cy, image=self._sprites["orb_off"], tags=(tag,))
            dot = c.create_oval(0, 0, 0, 0, fill="", outline="", state="hidden")
            lbl = c.create_text(66, cy, anchor="w", text=level, font=("Segoe UI", 10, "bold"), fill="#0f172a", tags=(tag,))
            lot_txt = format_lot(lot)
            lot_str = f"{lot_txt} lot  \u2022  Safe" if level.lower() == "low" else f"{lot_txt} lot"
            lot_col = "#047857" if level.lower() == "low" else "#1d4ed8"
            badge = c.create_text(self.WIDTH - 38, cy, anchor="e", text=lot_str, font=("Segoe UI", 9, "bold"), fill=lot_col, tags=(tag,))

            self._risk_rows[level] = {"bg": bg, "ring": ring, "dot": dot, "lbl": lbl, "badge": badge}
            c.tag_bind(tag, "<Button-1>", lambda _e, lv=level: self.select_risk(lv))
            c.tag_bind(tag, "<Enter>", lambda _e, t=tag: self._set_hover(t))
            c.tag_bind(tag, "<Leave>", lambda _e: self._set_hover(None))
            cy += step_y

    def _draw_options_card(self) -> None:
        c = self.canvas
        c.create_image(210, 387, image=self._sprites["card_ctrl"])
        c.create_text(30, 307, anchor="w", text="CONTROLS", font=("Segoe UI", 9, "bold"), fill="#1d4ed8")

        rc_bg = c.create_image(211, 307, image=self._sprites["btn_aqua_risk"], tags=("btn_risk_cfg",))
        c.create_polygon(
            188, 301, 198, 301, 198, 308, 193, 313, 188, 308,
            fill="#93c5fd", outline="#1d4ed8", width=1.3, tags=("btn_risk_cfg",),
        )
        rc_txt = c.create_text(
            220, 307, text="Risk",
            font=("Segoe UI", 9, "bold"), fill="#0f172a", tags=("btn_risk_cfg",),
        )
        self._risk_cfg_btn_ids = {"bg": rc_bg, "txt": rc_txt}
        c.tag_bind("btn_risk_cfg", "<Button-1>", lambda _e: self.open_risk_settings_dialog())
        c.tag_bind("btn_risk_cfg", "<Enter>", lambda _e: self._set_hover("btn_risk_cfg"))
        c.tag_bind("btn_risk_cfg", "<Leave>", lambda _e: self._set_hover(None))

        ak_bg = c.create_image(285, 307, image=self._sprites["btn_aqua_key"], tags=("btn_ai_key",))
        # Crisp sapphire key glyph beside "AI Key" text (keeps exact itemcget == "AI Key")
        c.create_oval(252, 304, 259, 311, fill="#93c5fd", outline="#1d4ed8", width=1.4, tags=("btn_ai_key",))
        c.create_line(259, 307, 267, 307, fill="#1d4ed8", width=1.8, tags=("btn_ai_key",))
        c.create_line(264, 307, 264, 311, fill="#1d4ed8", width=1.5, tags=("btn_ai_key",))
        ak_txt = c.create_text(
            294, 307, text="AI Key",
            font=("Segoe UI", 9, "bold"), fill="#0f172a", tags=("btn_ai_key",),
        )
        self._ai_key_btn_ids = {"bg": ak_bg, "txt": ak_txt}
        c.tag_bind("btn_ai_key", "<Button-1>", lambda _e: self.open_ai_key_dialog())
        c.tag_bind("btn_ai_key", "<Enter>", lambda _e: self._set_hover("btn_ai_key"))
        c.tag_bind("btn_ai_key", "<Leave>", lambda _e: self._set_hover(None))

        g_bg = c.create_image(362, 307, image=self._sprites["btn_aqua_guide"], tags=("btn_guide",))
        g_txt = c.create_text(
            362, 307, text="? Guide",
            font=("Segoe UI", 9, "bold"), fill="#0f172a", tags=("btn_guide",),
        )
        self._guide_btn_ids = {"bg": g_bg, "txt": g_txt}
        c.tag_bind("btn_guide", "<Button-1>", lambda _e: self.open_guide())
        c.tag_bind("btn_guide", "<Enter>", lambda _e: self._set_hover("btn_guide"))
        c.tag_bind("btn_guide", "<Leave>", lambda _e: self._set_hover(None))

        self._voice_switch = self._create_switch_row(
            y=325,
            tag="opt_voice",
            title="Voice (Live Call)",
            handler=lambda _e: self.toggle_voice(),
        )
        self._advisor_voice_switch = self._create_switch_row(
            y=356,
            tag="opt_adv_voice",
            title="Advisor Voice",
            handler=lambda _e: self.toggle_advisor_voice(),
        )
        self._mic_switch = self._create_switch_row(
            y=387,
            tag="opt_mic",
            title="Mic (Input)",
            handler=lambda _e: self.toggle_mic(),
        )
        self._news_switch = self._create_switch_row(
            y=418,
            tag="opt_news",
            title="News Filter (USD High -15/+30m)",
            handler=lambda _e: self.toggle_news(),
        )
        self._ai_switch = self._create_switch_row(
            y=449,
            tag="opt_ai",
            title="Qamar AI Advisor",
            handler=lambda _e: self.toggle_ai(),
        )

    def _create_switch_row(self, *, y: float, tag: str, title: str, handler: Callable[[Any], None]) -> dict[str, Any]:
        c = self.canvas
        c.create_line(28, y + 29, self.WIDTH - 28, y + 29, fill="#c7dcf6", width=1.0)
        c.create_rectangle(26, y, self.WIDTH - 26, y + 28, fill="", outline="", tags=(tag,))
        c.create_text(34, y + 14, anchor="w", text=title, font=("Segoe UI", 10, "bold"), fill="#0f172a", tags=(tag,))
        sx1, sx2 = self.WIDTH - 80, self.WIDTH - 30
        cx_tr = (sx1 + sx2) / 2.0
        cy = y + 14.0
        track = c.create_image(cx_tr, cy, image=self._sprites["sw_off"], tags=(tag,))
        knob = c.create_image(sx1 + 12.0, cy, image=self._sprites["sw_knob"], tags=(tag,))
        c.tag_bind(tag, "<Button-1>", handler)
        c.tag_bind(tag, "<Enter>", lambda _e, t=tag: self._set_hover(t))
        c.tag_bind(tag, "<Leave>", lambda _e: self._set_hover(None))
        return {"track_rim": track, "track": track, "knob": knob, "x1": sx1, "y1": y + 2, "x2": sx2, "y2": y + 26, "cy": cy}

    def _draw_action_buttons(self) -> None:
        c = self.canvas
        cy = 525

        s_bg = c.create_image(109, cy, image=self._sprites["btn_start"], tags=("btn_start",))
        s_icon = c.create_polygon(70, cy - 9, 70, cy + 9, 86, cy, fill="#ffffff", outline="", tags=("btn_start",))
        s_txt = c.create_text(124, cy, text="START", font=("Segoe UI", 13, "bold"), fill="#ffffff", tags=("btn_start",))
        self._start_btn_ids = {"bg": s_bg, "icon": s_icon, "txt": s_txt}
        c.tag_bind("btn_start", "<Button-1>", lambda _e: self._flash_press("btn_start", self._handle_start_click))
        c.tag_bind("btn_start", "<Enter>", lambda _e: self._set_hover("btn_start"))
        c.tag_bind("btn_start", "<Leave>", lambda _e: self._set_hover(None))

        k_bg = c.create_image(311, cy, image=self._sprites["btn_kill"], tags=("btn_kill",))
        k_icon = c.create_rectangle(244, cy - 7, 258, cy + 7, fill="#ffffff", outline="#fecaca", width=1.0, tags=("btn_kill",))
        k_txt = c.create_text(322, cy, text="KILL SWITCH", font=("Segoe UI", 12, "bold"), fill="#ffffff", tags=("btn_kill",))
        self._kill_btn_ids = {"bg": k_bg, "icon": k_icon, "txt": k_txt}
        c.tag_bind("btn_kill", "<Button-1>", lambda _e: self._flash_press("btn_kill", self.on_kill))
        c.tag_bind("btn_kill", "<Enter>", lambda _e: self._set_hover("btn_kill"))
        c.tag_bind("btn_kill", "<Leave>", lambda _e: self._set_hover(None))

    def _draw_footer_card(self) -> None:
        c = self.canvas
        c.create_image(210, 644, image=self._sprites["card_foot"])
        self._status_pill = c.create_image(210, 591, image=self._sprites["sub_status"])
        self._status_text = c.create_text(
            36, 591, anchor="w", width=self.WIDTH - 76,
            text=f"Status: {self.state.status}",
            font=("Segoe UI", 10, "bold"), fill="#15803d",
        )
        c.create_image(210, 631, image=self._sprites["sub_trade"])
        self._trade_text = c.create_text(
            36, 631, anchor="w", width=self.WIDTH - 76,
            text=f"Trade: {self.state.trade_info}",
            font=("Segoe UI", 9, "bold"), fill="#1d4ed8",
        )

        # Deterministic Risk Gate summary + Manual Reset pill button
        self._risk_pill = c.create_image(173, 667, image=self._sprites["sub_risk"])
        self._risk_text = c.create_text(
            36, 667, anchor="w", width=274,
            text=self.state.risk_summary,
            font=("Segoe UI", 8, "bold"), fill="#0f172a",
        )
        rs_bg = c.create_image(360, 667, image=self._sprites["btn_reset"], tags=("btn_reset",))
        rs_txt = c.create_text(
            360, 667, text="Reset",
            font=("Segoe UI", 9, "bold"), fill="#0f172a", tags=("btn_reset",),
        )
        self._reset_btn_ids = {"bg": rs_bg, "txt": rs_txt}
        c.tag_bind("btn_reset", "<Button-1>", lambda _e: self._flash_press("btn_reset", self._handle_risk_reset))
        c.tag_bind("btn_reset", "<Enter>", lambda _e: self._set_hover("btn_reset"))
        c.tag_bind("btn_reset", "<Leave>", lambda _e: self._set_hover(None))

        # Clean vector blue newspaper icon matching reference
        c.create_rectangle(33, 696, 51, 712, fill="#dbeafe", outline="#2563eb", width=1.4)
        c.create_rectangle(36, 699, 42, 704, fill="#2563eb", outline="")
        c.create_line(44, 700, 49, 700, fill="#2563eb", width=1.4)
        c.create_line(44, 703, 49, 703, fill="#2563eb", width=1.4)
        c.create_line(36, 707, 49, 707, fill="#1d4ed8", width=1.3)
        c.create_line(36, 709, 46, 709, fill="#1d4ed8", width=1.3)

        self._news_text = c.create_text(
            58, 704, anchor="w", width=self.WIDTH - 90,
            text="Next USD High news: checking calendar...",
            font=("Segoe UI", 9, "bold"), fill="#0f172a",
        )

    def _set_hover(self, target: str | None) -> None:
        self._hover_target = target
        self.root.configure(cursor="hand2" if target else "")
        self._sync_controls()

    def _flash_press(self, target: str, action: Callable[[], Any]) -> None:
        """Instant tactile press glow before running button action."""
        self._pressed_target = target
        self._sync_controls()

        def _clear_press() -> None:
            if self._pressed_target == target:
                self._pressed_target = None
                try:
                    if self.root.winfo_exists():
                        self._sync_controls()
                except Exception:
                    pass

        try:
            self.root.after(110, _clear_press)
        except Exception:
            self._pressed_target = None
        action()

    def _handle_start_click(self) -> None:
        if not self.state.running:
            self.on_start()

    def _handle_risk_reset(self) -> None:
        if callable(self.on_risk_reset):
            try:
                self.on_risk_reset()
            except Exception as exc:
                print(f"[Panel warning] Risk reset failed: {exc}")
        else:
            self.state.set_risk_status(locked=False, reason="", summary="Risk: Reset manually")
        self._sync_controls()

    def close_risk_settings_dialog(self) -> None:
        if self._risk_win is not None:
            try:
                if self._risk_win.winfo_exists():
                    self._risk_win.destroy()
            except Exception:
                pass
            self._risk_win = None
        self._risk_vars = {}

    def refresh_risk_dialog_fields(self) -> None:
        """Re-reads open Risk dialog StringVars directly from mutated in-memory config & state."""
        if not self._risk_vars:
            return
        rcfg = self.config.get("risk", {})
        cl_cfg = rcfg.get("consecutive_losses", {})
        if not isinstance(cl_cfg, dict):
            cl_cfg = {}
        cur_rr = round(
            float(getattr(self.state, "rr_ratio", get_user_rr_ratio(self.config, settings_path=self.user_settings_path))),
            2,
        )
        dl_usd = rcfg.get("daily_loss_limit_usd")
        dl_str = "" if dl_usd is None else f"{float(dl_usd):g}"
        vals = {
            "rr_ratio": f"{cur_rr:g}",
            "daily_loss_limit_usd": dl_str,
            "equity_drawdown_lock_pct": f"{float(rcfg.get('equity_drawdown_lock_pct', 5.0)):g}",
            "max_consecutive_losses": str(int(cl_cfg.get("max_losses", rcfg.get("max_consecutive_losses", 3)))),
            "max_open_positions": str(int(rcfg.get("max_open_positions", 1))),
            "max_total_exposure_lots": f"{float(rcfg.get('max_total_exposure_lots', 0.05)):g}",
            "daily_reset_hour": str(int(rcfg.get("daily_reset_hour", 0))),
        }
        for k, v in vals.items():
            if k in self._risk_vars:
                self._risk_vars[k].set(v)

    def open_risk_settings_dialog(self) -> None:
        if self._risk_win is not None:
            try:
                if self._risk_win.winfo_exists():
                    self.refresh_risk_dialog_fields()
                    self._risk_win.lift()
                    self._risk_win.focus_force()
                    return
            except Exception:
                self._risk_win = None

        win = tk.Toplevel(self.root)
        win.title(f"{self.agent_name} - Risk Safety Limits")
        win.geometry("520x390")
        win.configure(bg="#04070e")
        win.resizable(False, False)
        if self._icon_img is not None:
            try:
                win.iconphoto(False, self._icon_img)
            except Exception:
                pass
        win.protocol("WM_DELETE_WINDOW", self.close_risk_settings_dialog)

        card = tk.Frame(win, bg="#f0f7ff", highlightbackground="#93c5fd", highlightthickness=2)
        card.pack(fill="both", expand=True, padx=14, pady=14)

        tk.Label(
            card,
            text="Deterministic Risk Gate & Custom Live Limits",
            bg="#f0f7ff", fg="#0f172a", font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(
            card,
            text="Safety locks never modify open TP/SL and only unlock via Reset Lock Now.",
            bg="#f0f7ff", fg="#475569", font=("Segoe UI", 8),
        ).pack(anchor="w", padx=12, pady=(0, 8))

        rcfg = self.config.get("risk", {})
        cl_cfg = rcfg.get("consecutive_losses", {})
        if not isinstance(cl_cfg, dict):
            cl_cfg = {}
        cur_rr = round(float(getattr(self.state, "rr_ratio", get_user_rr_ratio(self.config, settings_path=self.user_settings_path))), 2)
        dl_usd = rcfg.get("daily_loss_limit_usd")
        dl_init = "" if dl_usd is None else f"{float(dl_usd):g}"
        fields = [
            ("rr_ratio", "TP/SL Risk-Reward Ratio (1:X, 1.0-10.0):", f"{cur_rr:g}"),
            ("daily_loss_limit_usd", "Daily Loss Limit ($, 0=off):", dl_init),
            ("equity_drawdown_lock_pct", "Equity Drawdown Lock (% peak, 0=off) — peak se % neeche:", str(rcfg.get("equity_drawdown_lock_pct", 5.0))),
            ("max_consecutive_losses", "Max Consecutive Losses (0=off):", str(cl_cfg.get("max_losses", rcfg.get("max_consecutive_losses", 3)))),
            ("max_open_positions", "Max Open Positions:", str(rcfg.get("max_open_positions", 1))),
            ("max_total_exposure_lots", "Max Total Exposure (lots):", str(rcfg.get("max_total_exposure_lots", 0.05))),
            ("daily_reset_hour", "Karachi Reset Hour (0-23 PKT):", str(rcfg.get("daily_reset_hour", 0))),
        ]
        vars_map: dict[str, tk.StringVar] = {}
        form = tk.Frame(card, bg="#f0f7ff")
        form.pack(fill="x", padx=12, pady=2)
        for idx, (key, label, initial) in enumerate(fields):
            tk.Label(
                form, text=label, bg="#f0f7ff", fg="#0f172a", font=("Segoe UI", 8, "bold"), anchor="w",
            ).grid(row=idx, column=0, sticky="w", pady=4)
            sv = tk.StringVar(value=initial)
            tk.Entry(
                form, textvariable=sv, width=12, font=("Segoe UI", 9), bg="#ffffff", relief="solid", bd=1,
            ).grid(row=idx, column=1, sticky="e", padx=(10, 0), pady=4)
            vars_map[key] = sv
        form.grid_columnconfigure(0, weight=1)
        self._risk_vars = vars_map

        init_msg = (
            "Enter Daily Loss Limit in USD (e.g. 15 or 0=off) and click Save Limits."
            if dl_usd is None
            else "Values apply live & persist to config.yaml + user_settings.json."
        )
        msg_lbl = tk.Label(
            card, text=init_msg, bg="#f0f7ff", fg=("#b45309" if dl_usd is None else "#64748b"), font=("Segoe UI", 8),
        )
        msg_lbl.pack(anchor="w", padx=12, pady=(8, 6))

        def _save_limits() -> None:
            raw_dl = vars_map["daily_loss_limit_usd"].get().strip()
            if not raw_dl:
                msg_lbl.configure(text="Please enter Daily Loss Limit in USD (0 = off).", fg="#dc2626")
                return
            try:
                rr_ratio = float(vars_map["rr_ratio"].get().strip())
                daily_loss_usd = max(0.0, float(raw_dl))
                dd_lock = max(0.0, float(vars_map["equity_drawdown_lock_pct"].get().strip()))
                max_consec = max(0, int(float(vars_map["max_consecutive_losses"].get().strip())))
                max_pos = max(1, int(float(vars_map["max_open_positions"].get().strip())))
                max_exp = max(0.0, float(vars_map["max_total_exposure_lots"].get().strip()))
                reset_hr = max(0, min(23, int(float(vars_map["daily_reset_hour"].get().strip()))))
            except ValueError:
                msg_lbl.configure(text="Please enter valid numbers in all fields.", fg="#dc2626")
                return

            if rr_ratio < 1.0 or rr_ratio > 10.0:
                msg_lbl.configure(text="TP/SL Ratio must be between 1.0 and 10.0 (kept previous ratio).", fg="#dc2626")
                return

            cur_cl = self.config.get("risk", {}).get("consecutive_losses", {})
            preserved_count_mode = (
                str(cur_cl.get("count_mode", "realized_loss_reset_on_win_ignore_be")).strip()
                if isinstance(cur_cl, dict)
                else "realized_loss_reset_on_win_ignore_be"
            ) or "realized_loss_reset_on_win_ignore_be"

            updates: dict[str, Any] = {
                "rr_ratio": rr_ratio,
                "daily_loss_limit_usd": round(daily_loss_usd, 2),
                "equity_drawdown_lock_pct": dd_lock,
                "max_consecutive_losses": max_consec,
                "max_open_positions": max_pos,
                "max_total_exposure_lots": max_exp,
                "daily_reset_hour": reset_hr,
                "consecutive_losses": {
                    "max_losses": max_consec,
                    "count_mode": preserved_count_mode,
                },
            }

            if callable(self.on_risk_limits_save):
                try:
                    self.on_risk_limits_save(updates)
                except Exception as exc:
                    msg_lbl.configure(text=f"Save failed: {exc}", fg="#dc2626")
                    return
            else:
                self.config.setdefault("trading", {})["rr_ratio"] = rr_ratio
                self.config.setdefault("strategy", {})["rr_ratio"] = rr_ratio
                rc = self.config.setdefault("risk", {})
                rc.pop("daily_loss_limit_pct", None)
                for k, v in updates.items():
                    if k == "rr_ratio":
                        continue
                    if k == "consecutive_losses" and isinstance(v, dict):
                        rc.setdefault("consecutive_losses", {}).update(v)
                    else:
                        rc[k] = v
                self.state.set_rr_ratio(rr_ratio)
                set_user_rr_ratio(rr_ratio, settings_path=self.user_settings_path)
                if self.config_path is not None:
                    try:
                        save_risk_settings(self.config_path, updates)
                    except Exception as exc:
                        msg_lbl.configure(text=f"Save failed: {exc}", fg="#dc2626")
                        return
            self.refresh_risk_dialog_fields()
            self._sync_controls()
            self._refresh_status()
            min_rr = float(self.config.get("ai", {}).get("min_rr", 2.0))
            if rr_ratio < min_rr:
                msg_lbl.configure(
                    text=f"Saved! Warning: Ratio 1:{rr_ratio:g} is below AI min_rr ({min_rr:g}).",
                    fg="#b45309",
                )
            else:
                msg_lbl.configure(
                    text=f"Saved! Daily Limit ${daily_loss_usd:g} | Ratio 1:{rr_ratio:g} active now.",
                    fg="#15803d",
                )

        self._risk_save_fn = _save_limits

        btn_row = tk.Frame(card, bg="#f0f7ff")
        btn_row.pack(fill="x", padx=12, pady=(4, 10))
        tk.Button(
            btn_row, text="Save Limits", command=_save_limits, bg="#16a34a", fg="#ffffff",
            font=("Segoe UI", 9, "bold"), relief="flat", padx=12, pady=4, cursor="hand2",
        ).pack(side="left")
        tk.Button(
            btn_row, text="Reset Lock Now", command=self._handle_risk_reset, bg="#f59e0b", fg="#0f172a",
            font=("Segoe UI", 9, "bold"), relief="flat", padx=10, pady=4, cursor="hand2",
        ).pack(side="left", padx=(8, 0))
        tk.Button(
            btn_row, text="Close", command=self.close_risk_settings_dialog, bg="#cbd5e1", fg="#0f172a",
            font=("Segoe UI", 9, "bold"), relief="flat", padx=12, pady=4, cursor="hand2",
        ).pack(side="right")
        self._risk_win = win

    def select_risk(self, level: str) -> None:
        self.state.set_risk_level(level)
        self._sync_controls()

    def toggle_voice(self) -> None:
        new_val = not self.state.voice_on
        if callable(self.on_voice_toggle):
            try:
                self.on_voice_toggle(new_val)
            except Exception:
                self.state.set_voice(new_val)
        else:
            self.state.set_voice(new_val)
        self._sync_controls()

    def toggle_advisor_voice(self) -> None:
        new_val = not self.state.advisor_voice_on
        if callable(self.on_advisor_voice_toggle):
            try:
                self.on_advisor_voice_toggle(new_val)
            except Exception:
                self.state.set_advisor_voice(new_val)
        else:
            self.state.set_advisor_voice(new_val)
        self._sync_controls()

    def toggle_mic(self) -> None:
        new_val = not self.state.mic_on
        if callable(self.on_mic_change):
            try:
                self.on_mic_change(new_val)
            except Exception:
                self.state.set_mic(new_val)
        else:
            self.state.set_mic(new_val)
        self._sync_controls()

    def toggle_news(self) -> None:
        self.state.set_news_filter(not self.state.news_filter_on)
        self._sync_controls()

    def toggle_ai(self) -> None:
        self.state.set_ai(not self.state.ai_on)
        self._sync_controls()

    def toggle_chat(self) -> None:
        if self.state.chat_open and self._chat_win is not None:
            try:
                if self._chat_win.winfo_exists():
                    self.close_chat()
                    return
            except Exception:
                pass
        self.open_chat()

    def open_chat(self) -> None:
        if self._chat_win is not None:
            try:
                if self._chat_win.winfo_exists():
                    self.state.set_chat_open(True)
                    self._sync_controls()
                    self._chat_win.deiconify()
                    self._chat_win.lift()
                    if self._chat_entry is not None:
                        self._chat_entry.focus_set()
                    return
            except Exception:
                self._chat_win = None

        win = tk.Toplevel(self.root)
        win.title(f"{self.agent_name} - Live Chat")
        chat_w, chat_h = 390, self.HEIGHT
        try:
            self.root.update_idletasks()
            rx = int(self.root.winfo_x())
            ry = int(self.root.winfo_y())
            sw = int(self.root.winfo_screenwidth())
            cx = rx + self.WIDTH + 10
            if cx + chat_w > sw:
                cx = max(0, rx - chat_w - 10)
            win.geometry(f"{chat_w}x{chat_h}+{cx}+{max(0, ry)}")
        except Exception:
            win.geometry(f"{chat_w}x{chat_h}")
        win.configure(bg="#04070e")
        win.minsize(330, 480)
        if self._icon_img is not None:
            try:
                win.iconphoto(False, self._icon_img)
            except Exception:
                pass
        win.protocol("WM_DELETE_WINDOW", self.close_chat)

        hdr = tk.Frame(win, bg="#e8f3ff", highlightbackground="#93c5fd", highlightthickness=2)
        hdr.pack(fill="x", padx=12, pady=(12, 6))
        tk.Label(
            hdr,
            text="\U0001F4AC Qamar Live Chat",
            bg="#e8f3ff",
            fg="#0f172a",
            font=("Segoe UI", 11, "bold"),
        ).pack(side="left", padx=10, pady=8)
        tk.Button(
            hdr,
            text="Hide",
            command=self.close_chat,
            bg="#bfdbfe",
            fg="#0f172a",
            activebackground="#93c5fd",
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            padx=12,
            pady=3,
            cursor="hand2",
        ).pack(side="right", padx=8, pady=6)

        body = tk.Frame(win, bg="#eef6ff", highlightbackground="#93c5fd", highlightthickness=2)
        body.pack(fill="both", expand=True, padx=12, pady=4)
        txt = tk.Text(
            body,
            wrap="word",
            font=("Segoe UI", 10),
            bg="#eef6ff",
            fg="#0f172a",
            relief="flat",
            padx=12,
            pady=10,
            state="disabled",
            cursor="arrow",
        )
        sb = tk.Scrollbar(body, command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)
        txt.tag_configure("hdr_user", foreground="#1d4ed8", font=("Segoe UI", 9, "bold"))
        txt.tag_configure("body_user", foreground="#0f172a", font=("Segoe UI", 10, "bold"))
        txt.tag_configure("hdr_agent", foreground="#0f766e", font=("Segoe UI", 9, "bold"))
        txt.tag_configure("body_agent", foreground="#1e293b", font=("Segoe UI", 10))

        inp_card = tk.Frame(win, bg="#e8f3ff", highlightbackground="#93c5fd", highlightthickness=2)
        inp_card.pack(fill="x", padx=12, pady=(4, 12))
        row = tk.Frame(inp_card, bg="#e8f3ff")
        row.pack(fill="x", padx=8, pady=(8, 4))

        entry_var = tk.StringVar()
        entry = tk.Entry(
            row,
            textvariable=entry_var,
            font=("Segoe UI", 10),
            bg="#ffffff",
            fg="#0f172a",
            relief="solid",
            bd=1,
        )
        entry.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 6))
        entry.bind("<Return>", lambda _e: self._send_chat_input())

        send_btn = tk.Button(
            row,
            text="Send",
            command=self._send_chat_input,
            bg="#2563eb",
            fg="#ffffff",
            activebackground="#1d4ed8",
            activeforeground="#ffffff",
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            padx=11,
            pady=5,
            cursor="hand2",
        )
        send_btn.pack(side="left", padx=(0, 5))

        # Muse-style single-click Call / Mic icon toggle right inside Chat
        mic_btn = tk.Button(
            row,
            text="\U0001F399 Call",
            command=self.toggle_mic,
            bg="#e2e8f0",
            fg="#0f172a",
            activebackground="#16a34a",
            activeforeground="#ffffff",
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            padx=9,
            pady=5,
            cursor="hand2",
        )
        mic_btn.pack(side="left", padx=(0, 5))

        ptt_btn = tk.Button(
            row,
            text="\U0001F3A4 Hold",
            bg="#bfdbfe",
            fg="#1e3a8a",
            activebackground="#fee2e2",
            activeforeground="#b91c1c",
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            padx=8,
            pady=5,
            cursor="hand2",
        )
        ptt_btn.bind("<ButtonPress-1>", self._on_ptt_press)
        ptt_btn.bind("<ButtonRelease-1>", self._on_ptt_release)
        ptt_btn.pack(side="left")

        tk.Label(
            inp_card,
            text="Type + Enter se bhejein, 'Call' se live voice shuru/band karein, ya 'Hold' dabaa kar bolein",
            bg="#e8f3ff",
            fg="#334155",
            font=("Segoe UI", 8),
            wraplength=348,
            justify="left",
        ).pack(anchor="w", padx=8, pady=(0, 6))

        self._chat_win = win
        self._chat_text_widget = txt
        self._chat_entry_var = entry_var
        self._chat_entry = entry
        self._chat_mic_btn = mic_btn
        self._ptt_btn = ptt_btn
        self._rendered_chat_text = {}
        self.state.set_chat_open(True)
        self._sync_controls()

        if callable(self.get_chat_history):
            try:
                for item in self.get_chat_history():
                    self._render_chat_entry(item)
            except Exception:
                pass
        self._drain_chat_queue()
        entry.focus_set()

    def close_chat(self) -> None:
        """Closes only the Chat drawer — live voice & trading stay running uninterrupted."""
        if self._ptt_holding:
            self._on_ptt_release()
        self.state.set_chat_open(False)
        if self._chat_win is not None:
            try:
                if self._chat_win.winfo_exists():
                    self._chat_win.destroy()
            except Exception:
                pass
            self._chat_win = None
        self._chat_text_widget = None
        self._chat_entry_var = None
        self._chat_entry = None
        self._chat_mic_btn = None
        self._ptt_btn = None
        self._sync_controls()

    def push_chat_message(self, entry: dict[str, Any]) -> None:
        if isinstance(entry, dict) and entry.get("text"):
            self._chat_ui_queue.put(dict(entry))

    def _drain_chat_queue(self) -> None:
        while True:
            try:
                item = self._chat_ui_queue.get_nowait()
            except queue.Empty:
                break
            self._render_chat_entry(item)
        try:
            if self.root.winfo_exists():
                self.root.after(120, self._drain_chat_queue)
        except Exception:
            pass

    def _render_chat_entry(self, entry: dict[str, Any]) -> None:
        txt = self._chat_text_widget
        if txt is None:
            return
        try:
            if not txt.winfo_exists():
                return
        except Exception:
            return

        tid = str(entry.get("id") or f"m_{len(self._rendered_chat_text) + 1}")
        raw_full = _CHAT_DEVANAGARI_RE.sub("", str(entry.get("text") or "")).strip()
        if not raw_full:
            return
        role = str(entry.get("role") or "agent").strip().lower()
        source = str(entry.get("source") or "voice").strip().lower()
        ts = str(entry.get("timestamp") or "").strip()

        hdr_tag = "hdr_user" if role == "user" else "hdr_agent"
        body_tag = "body_user" if role == "user" else "body_agent"
        mark_name = f"end_{tid}"

        txt.configure(state="normal")
        try:
            prev_text = self._rendered_chat_text.get(tid)
            if prev_text is not None:
                if raw_full != prev_text and raw_full.startswith(prev_text):
                    suffix = raw_full[len(prev_text):]
                    txt.insert(mark_name, suffix, (body_tag,))
                    self._rendered_chat_text[tid] = raw_full
                elif raw_full != prev_text:
                    delta = _CHAT_DEVANAGARI_RE.sub("", str(entry.get("delta") or "")).strip()
                    if delta:
                        txt.insert(mark_name, " " + delta, (body_tag,))
                        self._rendered_chat_text[tid] = (prev_text + " " + delta).strip()
            else:
                if role == "user":
                    src_lbl = "Typed" if source == "chat" else ("Mic Hold" if source == "ptt" else "Mic")
                    who = f"You ({src_lbl})"
                else:
                    who = "Qamar AI"
                prefix_time = f"  \u2022  {ts}" if ts else ""
                txt.insert("end", f"{who}{prefix_time}\n", (hdr_tag,))
                txt.insert("end", raw_full, (body_tag,))
                txt.mark_set(mark_name, "end-1c")
                txt.mark_gravity(mark_name, tk.RIGHT)
                txt.insert("end", "\n\n", (body_tag,))
                self._rendered_chat_text[tid] = raw_full
            txt.see("end")
        finally:
            txt.configure(state="disabled")

    def _send_chat_input(self) -> None:
        if self._chat_entry_var is None:
            return
        raw = self._chat_entry_var.get().strip()
        if not raw:
            return
        self._chat_entry_var.set("")
        if callable(self.on_chat_send):
            try:
                self.on_chat_send(raw)
            except Exception as exc:
                self.push_chat_message({"id": f"err_{datetime.now().timestamp()}", "role": "agent", "text": f"Chat error: {exc}", "source": "chat"})
        else:
            self.push_chat_message({"id": f"u_{datetime.now().timestamp()}", "role": "user", "text": raw, "source": "chat"})

    def _on_ptt_press(self, _event: Any = None) -> None:
        if self._ptt_holding:
            return
        self._ptt_holding = True
        if self._ptt_btn is not None:
            try:
                self._ptt_btn.configure(text="\u25CF Speaking...", bg="#fee2e2", fg="#b91c1c")
            except Exception:
                pass
        if callable(self.on_ptt_start):
            try:
                self.on_ptt_start()
            except Exception:
                pass

    def _on_ptt_release(self, _event: Any = None) -> None:
        if not self._ptt_holding:
            return
        self._ptt_holding = False
        if self._ptt_btn is not None:
            try:
                self._ptt_btn.configure(text="\U0001F3A4 Hold", bg="#bfdbfe", fg="#1e3a8a")
            except Exception:
                pass
        if callable(self.on_ptt_stop):
            try:
                self.on_ptt_stop()
            except Exception:
                pass

    def close_ai_key_dialog(self) -> None:
        if self._ai_win is not None:
            try:
                if self._ai_win.winfo_exists():
                    self._ai_win.destroy()
            except Exception:
                pass
            self._ai_win = None

    def open_ai_key_dialog(self, *, project_root: Path = PROJECT_ROOT) -> None:
        if self._ai_win is not None:
            try:
                if self._ai_win.winfo_exists():
                    self._ai_win.lift()
                    self._ai_win.focus_force()
                    return
            except Exception:
                self._ai_win = None

        win = tk.Toplevel(self.root)
        win.title(f"{self.agent_name} - Qamar AI Key")
        win.geometry("430x220")
        win.configure(bg="#04070e")
        win.resizable(False, False)
        if self._icon_img is not None:
            try:
                win.iconphoto(False, self._icon_img)
            except Exception:
                pass
        win.protocol("WM_DELETE_WINDOW", self.close_ai_key_dialog)

        card = tk.Frame(win, bg="#f0f7ff", highlightbackground="#93c5fd", highlightthickness=2)
        card.pack(fill="both", expand=True, padx=14, pady=14)

        cur_key = resolve_api_key(self.config, project_root=project_root)
        tk.Label(
            card,
            text="Qamar AI Engine: Live Multi-Timeframe Intelligence",
            bg="#f0f7ff", fg="#0f172a", font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(
            card,
            text=f"Current Key: {mask_api_key(cur_key)}   |   Private Qamar AI Key",
            bg="#f0f7ff", fg="#475569", font=("Segoe UI", 8),
        ).pack(anchor="w", padx=12, pady=(0, 8))

        key_var = tk.StringVar()
        entry = tk.Entry(card, textvariable=key_var, show="*", font=("Segoe UI", 10), bg="#ffffff", relief="solid", bd=1)
        entry.pack(fill="x", padx=12, pady=(0, 6))
        msg_lbl = tk.Label(
            card,
            text="1) Get free key from your AI portal -> 2) Paste above -> 3) Click Save Key (README Sec 3).",
            bg="#f0f7ff", fg="#1d4ed8", font=("Segoe UI", 8, "bold"),
        )
        msg_lbl.pack(anchor="w", padx=12, pady=(0, 8))

        def _save() -> None:
            raw = key_var.get().strip()
            if not raw:
                msg_lbl.configure(text="Please enter a valid API key first.", fg="#dc2626")
                return
            save_api_key(raw, self.config, project_root=project_root)
            self.state.set_ai(True)
            self._sync_controls()
            msg_lbl.configure(text=f"Saved ({mask_api_key(raw)})! Qamar AI is active.", fg="#15803d")
            key_var.set("")

        btn_row = tk.Frame(card, bg="#f0f7ff")
        btn_row.pack(fill="x", padx=12, pady=(2, 10))
        tk.Button(
            btn_row, text="Save Key", command=_save, bg="#16a34a", fg="#ffffff",
            font=("Segoe UI", 9, "bold"), relief="flat", padx=14, pady=4, cursor="hand2",
        ).pack(side="left")
        tk.Button(
            btn_row, text="Close", command=self.close_ai_key_dialog, bg="#cbd5e1", fg="#0f172a",
            font=("Segoe UI", 9, "bold"), relief="flat", padx=12, pady=4, cursor="hand2",
        ).pack(side="right")
        self._ai_win = win

    def close_guide(self) -> None:
        if self._guide_win is not None:
            try:
                if self._guide_win.winfo_exists():
                    self._guide_win.destroy()
            except Exception:
                pass
            self._guide_win = None

    @staticmethod
    def _guide_body_text() -> str:
        return (
            "QAMAR AI AGENT FX - QUICK USER GUIDE\n"
            "======================================\n\n"
            "1. SETUP & TERMINAL CONNECTION\n"
            "   - Keep Exness Web Terminal open on XAU/USD inside Qamar Chrome.\n"
            "   - Get your free Qamar AI key (see README Section 3 Setup Guide), click the\n"
            "     'AI Key' button, paste it, and press 'Save Key' (stored in ai_key.txt).\n\n"
            "2. RISK LEVEL & DETERMINISTIC RISK GATE\n"
            "   - Risk Level: Normal (0.01 lot), Medium (0.02), High (0.03), Low (0.005 Safe).\n"
            "   - Click 'Risk' to configure Custom TP/SL Ratio (default 1:3, 1.0-10.0),\n"
            "     Daily Loss Limit ($ USD, Asia/Karachi reset), Equity Drawdown % (5%),\n"
            "     and Max Consecutive Losses (default 3 realized losses; manual Reset).\n"
            "   - If a safety lock triggers, new trades stop while open trade TP/SL stays\n"
            "     untouched. Press the 'Reset' button on the panel to resume trading.\n\n"
            "3. LIQUIDITY-TRAP STRATEGY & STRICT TP/SL\n"
            "   - Watches M15/M5/M1 zones; enters on confirmed trap reversals & W-wait\n"
            "     to W-pattern breach / trendline sweep without premature exits.\n"
            "   - Every trade attaches verified TP & SL on Exness (default 1:3 custom ratio).\n"
            "     At >=50% profit, cost-to-cost Breakeven (SL = entry) activates alongside\n"
            "     30% trailing lock after broker SL confirmation.\n\n"
            "4. LIVE CHAT, ADVISOR VOICE & MIC (ASAD)\n"
            "   - Header 'Chat' switch: open/hide synced Live Chat anytime (closing\n"
            "     Chat keeps trading running).\n"
            "   - Voice (Live Call) + Advisor Voice speak trade mashwara even when Mic is OFF.\n"
            "   - Mic (Input) / Header Mic icon / Chat 'Call': turns your microphone listening\n"
            "     ON/OFF (default is OFF).\n"
            "   - Type questions OR hold Mic ('Hold') anytime.\n\n"
            "5. SAFETY & KILL SWITCH\n"
            "   - Controls: Voice, Advisor Voice, Mic (Input), News Filter, Qamar AI Advisor.\n"
            "   - Red KILL SWITCH (or Ctrl+Shift+X) halts audio & exits immediately.\n"
        )

    def open_guide(self) -> None:
        if self._guide_win is not None:
            try:
                if self._guide_win.winfo_exists():
                    self._guide_win.lift()
                    self._guide_win.focus_force()
                    return
            except Exception:
                self._guide_win = None

        win = tk.Toplevel(self.root)
        win.title(f"{self.agent_name} - Guide")
        win.geometry("460x480")
        win.configure(bg="#04070e")
        win.minsize(420, 400)
        if self._icon_img is not None:
            try:
                win.iconphoto(False, self._icon_img)
            except Exception:
                pass
        win.protocol("WM_DELETE_WINDOW", self.close_guide)

        card = tk.Frame(win, bg="#f0f7ff", highlightbackground="#93c5fd", highlightthickness=2)
        card.pack(fill="both", expand=True, padx=14, pady=(14, 8))

        txt = tk.Text(
            card, wrap="word", font=("Segoe UI", 9), bg="#f0f7ff", fg="#0f172a",
            relief="flat", padx=12, pady=10, cursor="arrow",
        )
        sb = tk.Scrollbar(card, command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)
        txt.insert("1.0", self._guide_body_text())
        txt.configure(state="disabled")

        btn_row = tk.Frame(win, bg="#04070e")
        btn_row.pack(fill="x", padx=14, pady=(0, 12))
        tk.Button(
            btn_row,
            text="Close Guide",
            command=self.close_guide,
            bg="#2563eb",
            fg="#ffffff",
            activebackground="#1d4ed8",
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            padx=16,
            pady=5,
            cursor="hand2",
        ).pack(side="right")
        self._guide_win = win

    def _sync_switch(self, sw: dict[str, Any], on: bool) -> None:
        c = self.canvas
        x1, x2, cy = sw["x1"], sw["x2"], sw["cy"]
        c.itemconfigure(sw["track"], image=self._sprites["sw_on" if on else "sw_off"])
        c.coords(sw["knob"], x2 - 12.0 if on else x1 + 12.0, cy)

    def _sync_controls(self) -> None:
        c = self.canvas
        current_level = self.state.risk_level()
        for lvl, parts in self._risk_rows.items():
            selected = lvl == current_level
            hovered = self._hover_target == f"risk_{lvl}"
            row_img = self._sprites["row_gold" if selected else ("row_hover" if hovered else "row_ice")]
            c.itemconfigure(parts["bg"], image=row_img)
            c.itemconfigure(parts["ring"], image=self._sprites["orb_on" if selected else "orb_off"])
            c.itemconfigure(parts["lbl"], fill="#0f172a")

        self._sync_switch(self._voice_switch, self.state.voice_on)
        if self._advisor_voice_switch:
            self._sync_switch(self._advisor_voice_switch, self.state.advisor_voice_on)
        self._sync_switch(self._mic_switch, self.state.mic_on)
        self._sync_switch(self._news_switch, self.state.news_filter_on)
        self._sync_switch(self._ai_switch, self.state.ai_on)

        if self.state.running:
            c.itemconfigure(self._start_btn_ids["bg"], image=self._sprites["btn_run"])
            c.itemconfigure(self._start_btn_ids["icon"], state="hidden")
            c.itemconfigure(self._start_btn_ids["txt"], text="RUNNING", fill="#065f46")
        else:
            btn_key = (
                "btn_start_p"
                if self._pressed_target == "btn_start"
                else ("btn_start_h" if self._hover_target == "btn_start" else "btn_start")
            )
            c.itemconfigure(self._start_btn_ids["bg"], image=self._sprites[btn_key])
            c.itemconfigure(self._start_btn_ids["icon"], state="normal")
            c.itemconfigure(self._start_btn_ids["txt"], text="START", fill="#ffffff")

        kill_key = (
            "btn_kill_p"
            if self._pressed_target == "btn_kill"
            else ("btn_kill_h" if self._hover_target == "btn_kill" else "btn_kill")
        )
        c.itemconfigure(self._kill_btn_ids["bg"], image=self._sprites[kill_key])

        if self._risk_cfg_btn_ids:
            r_sprite = "btn_aqua_risk_h" if self._hover_target == "btn_risk_cfg" else "btn_aqua_risk"
            c.itemconfigure(self._risk_cfg_btn_ids["bg"], image=self._sprites[r_sprite])

        if self._ai_key_btn_ids:
            k_sprite = "btn_aqua_key_h" if self._hover_target == "btn_ai_key" else "btn_aqua_key"
            c.itemconfigure(self._ai_key_btn_ids["bg"], image=self._sprites[k_sprite])

        if self._guide_btn_ids:
            g_sprite = "btn_aqua_guide_h" if self._hover_target == "btn_guide" else "btn_aqua_guide"
            c.itemconfigure(self._guide_btn_ids["bg"], image=self._sprites[g_sprite])

        if getattr(self, "_risk_text", 0) and getattr(self, "_risk_pill", 0):
            c.itemconfigure(self._risk_text, text=self.state.risk_summary)
            if self.state.risk_locked:
                c.itemconfigure(self._risk_pill, image=self._sprites["sub_risk_alert"])
                c.itemconfigure(self._risk_text, fill="#991b1b")
            else:
                c.itemconfigure(self._risk_pill, image=self._sprites["sub_risk"])
                c.itemconfigure(self._risk_text, fill="#0f172a")

        if self._reset_btn_ids:
            hov_rs = self._hover_target == "btn_reset"
            if self.state.risk_locked:
                rs_sprite = "btn_reset_hot_h" if hov_rs else "btn_reset_hot"
                c.itemconfigure(self._reset_btn_ids["bg"], image=self._sprites[rs_sprite])
                c.itemconfigure(self._reset_btn_ids["txt"], text="Reset", fill="#ffffff")
            else:
                rs_sprite = "btn_reset_h" if hov_rs else "btn_reset"
                c.itemconfigure(self._reset_btn_ids["bg"], image=self._sprites[rs_sprite])
                c.itemconfigure(self._reset_btn_ids["txt"], text="Reset", fill="#0f172a")

        if self._call_mic_btn_ids:
            hov_m = self._hover_target == "btn_call_mic"
            if self.state.mic_on:
                c.itemconfigure(self._call_mic_btn_ids["bg"], image=self._sprites["btn_mic_on_h" if hov_m else "btn_mic_on"])
                c.itemconfigure(self._call_mic_btn_ids["head"], fill="#ffffff")
                c.itemconfigure(self._call_mic_btn_ids["arc"], outline="#ffffff")
                c.itemconfigure(self._call_mic_btn_ids["stem"], fill="#ffffff")
                c.itemconfigure(self._call_mic_btn_ids["base"], fill="#ffffff")
            else:
                c.itemconfigure(self._call_mic_btn_ids["bg"], image=self._sprites["btn_mic_off_h" if hov_m else "btn_mic_off"])
                c.itemconfigure(self._call_mic_btn_ids["head"], fill="#1e3a8a")
                c.itemconfigure(self._call_mic_btn_ids["arc"], outline="#1e3a8a")
                c.itemconfigure(self._call_mic_btn_ids["stem"], fill="#1e3a8a")
                c.itemconfigure(self._call_mic_btn_ids["base"], fill="#1e3a8a")

        if self._chat_mic_btn is not None:
            try:
                if self._chat_mic_btn.winfo_exists():
                    if self.state.mic_on:
                        self._chat_mic_btn.configure(text="\u25CF On Call", bg="#16a34a", fg="#ffffff")
                    else:
                        self._chat_mic_btn.configure(text="\U0001F399 Call", bg="#e2e8f0", fg="#0f172a")
            except Exception:
                pass

        if self._chat_btn_ids:
            hov = self._hover_target == "btn_chat"
            if self.state.chat_open:
                sp = "btn_chat_on_h" if hov else "btn_chat_on"
                c.itemconfigure(self._chat_btn_ids["bg"], image=self._sprites[sp])
                c.itemconfigure(self._chat_btn_ids["dot"], fill="#16a34a", outline="#ffffff")
                c.itemconfigure(self._chat_btn_ids["lbl"], fill="#065f46")
            else:
                sp = "btn_chat_off_h" if hov else "btn_chat_off"
                c.itemconfigure(self._chat_btn_ids["bg"], image=self._sprites[sp])
                c.itemconfigure(self._chat_btn_ids["dot"], fill="#22c55e", outline="#dcfce7")
                c.itemconfigure(self._chat_btn_ids["lbl"], fill="#0f172a")

    def _register_hotkey(self) -> None:
        try:
            import keyboard  # type: ignore

            keyboard.add_hotkey(self.hotkey, self.on_kill)
            self._hotkey_registered = True
        except Exception as exc:
            print(
                f"[Panel warning] Could not register kill switch hotkey '{self.hotkey}' "
                f"(may require administrator privileges on Windows): {exc}. "
                "The KILL SWITCH button and Ctrl+C always work."
            )

    def _refresh_status(self) -> None:
        c = self.canvas
        status_str = str(self.state.status or "")
        c.itemconfigure(self._status_text, text=f"Status: {status_str}")
        c.itemconfigure(self._trade_text, text=f"Trade: {self.state.trade_info}")

        if self.state.is_alert:
            c.itemconfigure(self._status_pill, image=self._sprites["sub_status_alert"])
            c.itemconfigure(self._status_text, fill="#991b1b")
        elif "ready" in status_str.lower():
            c.itemconfigure(self._status_pill, image=self._sprites["sub_status"])
            c.itemconfigure(self._status_text, fill="#15803d")
        else:
            c.itemconfigure(self._status_pill, image=self._sprites["sub_status"])
            c.itemconfigure(self._status_text, fill="#0f172a")

        c.itemconfigure(self._risk_text, text=self.state.risk_summary)
        if self.state.risk_locked:
            c.itemconfigure(self._risk_pill, image=self._sprites["sub_risk_alert"])
            c.itemconfigure(self._risk_text, fill="#991b1b")
        else:
            c.itemconfigure(self._risk_pill, image=self._sprites["sub_risk"])
            c.itemconfigure(self._risk_text, fill="#0f172a")

        if self.news_filter is not None:
            ev = self.news_filter.next_event(datetime.now(self.news_filter.local_tz))
            if ev is not None:
                news_msg = f"Next USD High news: {ev.title} ({ev.dt.strftime('%d %b %H:%M %Z')})"
            elif self.news_filter.last_error:
                news_msg = "News calendar unavailable (warning mode)."
            else:
                news_msg = "Next USD High news: none this week."
            c.itemconfigure(self._news_text, text=news_msg)

        self._sync_controls()
        self.root.after(500, self._refresh_status)

    def _on_window_close(self) -> None:
        self.on_kill()
        self.close_chat()
        self.close_guide()
        self.close_ai_key_dialog()
        self.close_risk_settings_dialog()
        if self._hotkey_registered:
            try:
                import keyboard  # type: ignore

                keyboard.unhook_all_hotkeys()
            except Exception:
                pass
        try:
            self.root.quit()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        if self.auto_start:
            self.root.after(450, self._handle_start_click)
        self.root.mainloop()
