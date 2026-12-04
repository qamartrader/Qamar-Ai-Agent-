"""Single-Voice (Asad ur-PK-AsadNeural) + Live Conversation wrapper backed by Edge TTS & streaming Nemotron."""

from __future__ import annotations

from typing import Any, Callable

from live_voice import LiveVoiceEngine, PROJECT_ROOT, sanitize_spoken_text
from state import AgentState


class Voice:
    """Non-blocking single-voice (Asad) TTS + full-duplex Live Conversation interface for Qamar AI agent FX."""

    def __init__(
        self,
        config: dict[str, Any],
        state: AgentState,
        *,
        state_provider: Callable[[], dict[str, Any]] | None = None,
        trade_engine: Any = None,
        enable_audio_io: bool = True,
        user_settings_path: Any = None,
        on_chat_message: Callable[[dict[str, Any]], None] | None = None,
        journal: Any = None,
    ) -> None:
        self._config = config
        self._state = state
        self._state_provider = state_provider
        self._trade_engine = trade_engine
        self._enable_audio_io = enable_audio_io
        self._user_settings_path = user_settings_path
        self._journal = journal
        self._chat_listeners: list[Callable[[dict[str, Any]], None]] = []
        if on_chat_message is not None:
            self._chat_listeners.append(on_chat_message)
        self._live = self._create_engine()
        self._queue = self._live._speak_queue
        self._engine: Any = self._live.tts

    def _create_engine(self) -> LiveVoiceEngine:
        eng = LiveVoiceEngine(
            self._config,
            self._state,
            state_provider=self._state_provider,
            trade_engine=self._trade_engine,
            project_root=PROJECT_ROOT,
            enable_audio_io=self._enable_audio_io,
            user_settings_path=self._user_settings_path,
            journal=self._journal,
        )
        for cb in self._chat_listeners:
            eng.add_chat_listener(cb)
        return eng

    def add_chat_listener(self, callback: Callable[[dict[str, Any]], None]) -> None:
        if callback not in self._chat_listeners:
            self._chat_listeners.append(callback)
        self._live.add_chat_listener(callback)

    def get_chat_history(self) -> list[dict[str, Any]]:
        return self._live.get_chat_history()

    def submit_typed_message(self, text: str) -> bool:
        return self._live.submit_typed_message(text)

    def start_push_to_talk(self) -> None:
        self._live.start_push_to_talk()

    def stop_push_to_talk(self) -> None:
        self._live.stop_push_to_talk()

    def get_active_voice(self) -> str:
        return self._live.get_active_voice()

    def get_voice_ai_telemetry(self) -> dict[str, Any]:
        return self._live.get_voice_ai_telemetry()

    def set_active_voice(self, voice_id: str, *, persist: bool = True) -> str:
        return self._live.set_active_voice(voice_id, persist=persist)

    @property
    def speech_state(self) -> str:
        return self._live.speech_state

    def stop_all_speech(self) -> None:
        self._live.stop_all_speech(kill_children=False)

    def set_mic_enabled(self, enabled: bool) -> bool:
        return self._live.set_mic_enabled(enabled)

    def set_voice_enabled(self, enabled: bool) -> bool:
        return self._live.set_voice_enabled(enabled)

    def set_advisor_voice_enabled(self, enabled: bool) -> bool:
        return self._live.set_advisor_voice_enabled(enabled)

    def can_speak_audio(self) -> bool:
        return self._live.can_speak_audio()

    def restart(self) -> None:
        """Rebuilds a stopped voice engine cleanly when user presses START after KILL SWITCH."""
        if not self._live._stop_all.is_set():
            return
        self._live = self._create_engine()
        self._queue = self._live._speak_queue
        self._engine = self._live.tts

    @property
    def live_engine(self) -> LiveVoiceEngine:
        return self._live

    def set_state_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        self._state_provider = provider
        self._live.set_state_provider(provider)

    def set_trade_engine(self, engine: Any) -> None:
        self._trade_engine = engine
        self._live.set_trade_engine(engine)

    def start_call(self) -> None:
        try:
            self._live.start_call()
        except Exception as exc:
            print(f"[Voice warning] Live call could not start: {exc}")

    def stop_call(self) -> None:
        try:
            self._live.stop_call()
        except Exception:
            pass

    def interrupt(self) -> None:
        self._live.interrupt()

    def notify_event(self, event_type: str, summary: str, payload: dict[str, Any] | None = None) -> None:
        try:
            self._live.notify_event(event_type, summary, payload)
        except Exception:
            pass

    def say(self, text: str) -> None:
        self._live.say(text)

    def _speak_once(self, text: str) -> None:
        clean = sanitize_spoken_text(text)
        if not clean:
            return
        if self._engine is None:
            print(f"[Qamar Voice] {clean}")
            return
        try:
            self._engine.speak(clean, enabled_fn=lambda: bool(self._state.voice_on))
        except Exception as exc:
            err_msg = f"TTS Error: {exc}"
            self._state.set_status(err_msg, is_alert=True)
            if self._journal is not None:
                self._journal.record("voice_tts_error", error=str(exc), text=clean[:120])
            print(f"[Qamar Voice] {clean} ({exc})")

    def stop(self) -> None:
        self._live.stop()
