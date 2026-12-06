"""One table of actions for everything that drives the window from outside.

Keyboard shortcuts, the phone remote and ``anycam ctl`` all run the same
actions through ``ctl_dispatch``, so they cannot drift apart.
"""
from __future__ import annotations


class CtlMixin:
    """Actions by name: the hotkey actions, plus ``scene <name>``, ``state`` and ``list``."""

    def ctl_state(self) -> dict:
        return {"scenes": [{"id": scene.id, "name": scene.name} for scene in self.project.scenes],
                "active": self.project.active_scene, "recording": bool(self.recording),
                "live": bool(getattr(self, "live", False)),
                "mic_enabled": bool(getattr(self, "audio_on", False)),
                "muted": bool(self.project.audio.mic_muted),
                "preview": self.engine is not None,
                "vcam": bool(getattr(self, "vcam_on", False)),
                "virtual_mic": bool(self.project.audio.virtual_mic),
                "virtual_speaker": bool(getattr(self.project.audio, "virtual_speaker", False))}

    def ctl_scene_index(self, argument: str, ids_only: bool = False) -> int:
        """A scene by id, then (unless ``ids_only``) by name, then by 1-based number."""
        scenes = self.project.scenes
        text = (argument or "").strip()
        for index, scene in enumerate(scenes):
            if scene.id == text:
                return index
        if ids_only:
            return -1
        for index, scene in enumerate(scenes):
            if scene.name.strip().lower() == text.lower():
                return index
        if text.isdigit() and 1 <= int(text) <= len(scenes):
            return int(text) - 1
        return -1

    def ctl_action_names(self) -> list[str]:
        return sorted(set(self._hotkey_actions()) | {"scene", "live", "soundboard", "voice", "karaoke", "millionaire", "state", "list"})

    def ctl_dispatch(self, request: dict) -> dict:
        """Run one request on the UI thread; never raises."""
        if not isinstance(request, dict):
            return {"ok": False, "error": "a request is a JSON object"}
        action = str(request.get("action", "")).strip()
        argument = str(request.get("argument", "") or "")
        if action not in ("list", "state") and (
                getattr(self, "_ui_blocked", 0) or getattr(self, "_closing", False)):
            return {"ok": False, "error": "busy"}
        try:
            if action == "list":
                return {"ok": True, "actions": self.ctl_action_names()}
            if action == "state":
                return {"ok": True, "state": self.ctl_state()}
            if action == "scene":
                index = self.ctl_scene_index(argument)
                if index < 0:
                    return {"ok": False, "error": f"no scene \"{argument}\""}
                self.switch_scene(index)
            elif action == "live":
                arg = argument.strip().lower()
                if arg in ("", "toggle"):
                    self.toggle_live()
                elif arg in ("on", "start") and not self.live:
                    self.toggle_live()
                elif arg in ("off", "stop") and self.live:
                    self.toggle_live()
                elif arg not in ("on", "start", "off", "stop"):
                    return {"ok": False, "error": f"unknown live command \"{argument}\""}
            elif action == "soundboard":
                if argument.strip().lower() in ("stop", "clear", "off"):
                    self.stop_soundboard()
                elif not self.trigger_soundboard_pad(argument):
                    return {"ok": False, "error": f"no soundboard pad \"{argument}\""}
            elif action == "voice":
                arg = argument.strip().lower()
                if arg in ("", "toggle"):
                    self.toggle_voice_changer()
                elif arg in ("off", "natural", "reset", "none"):
                    self.set_voice_preset("off")
                elif arg in ("hear", "monitor", "hear:toggle", "monitor:toggle"):
                    self.set_voice_monitor(not bool(self.project.audio.voice_changer.hear_self))
                elif arg in ("hear:on", "monitor:on"):
                    self.set_voice_monitor(True)
                elif arg in ("hear:off", "monitor:off"):
                    self.set_voice_monitor(False)
                elif not self.set_voice_preset(argument):
                    return {"ok": False, "error": f"no voice preset \"{argument}\""}
            elif action == "karaoke":
                arg = argument.strip().lower()
                if arg in ("", "toggle"):
                    self.toggle_karaoke_mode()
                elif arg in ("on", "start", "enable"):
                    self.set_karaoke_enabled(True)
                elif arg in ("off", "stop", "disable"):
                    self.set_karaoke_enabled(False)
                elif arg == "demo":
                    self._karaoke_toggle_demo(not getattr(self, "_karaoke_demo_active", False))
                elif arg.startswith("vocal:"):
                    val = float(arg.split(":", 1)[1])
                    self.project.karaoke.vocal_cut = max(0.0, min(1.0, val / 100.0 if val > 1.0 else val))
                    self.project.karaoke.enabled = True
                    self._push_karaoke_live()
                elif arg.startswith("key:"):
                    self.project.karaoke.key_semitones = max(-6, min(6, int(arg.split(":", 1)[1])))
                    self.project.karaoke.enabled = True
                    self._push_karaoke_live()
                else:
                    return {"ok": False, "error": f"unknown karaoke command \"{argument}\""}
            elif action == "millionaire":
                arg = argument.strip().lower()
                if arg in ("start", "new", "restart"):
                    self.millionaire_start_game()
                elif arg in ("a", "b", "c", "d"):
                    if not self.millionaire_select_answer(("a", "b", "c", "d").index(arg)):
                        return {"ok": False, "error": f"cannot select answer {arg.upper()} right now"}
                elif arg == "reveal":
                    if not self.millionaire_reveal_answer():
                        return {"ok": False, "error": "no locked answer to reveal"}
                elif arg == "next":
                    if not self.millionaire_next_question():
                        return {"ok": False, "error": "cannot advance to next question right now"}
                elif arg in ("5050", "50:50"):
                    if not self.millionaire_use_5050():
                        return {"ok": False, "error": "50:50 lifeline unavailable"}
                elif arg in ("audience", "poll"):
                    if not self.millionaire_use_audience():
                        return {"ok": False, "error": "Ask the Audience lifeline unavailable"}
                elif arg in ("phone", "call"):
                    if not self.millionaire_use_phone():
                        return {"ok": False, "error": "Phone a Friend lifeline unavailable"}
                elif arg in ("walk", "walkaway"):
                    self.millionaire_walk_away()
                elif arg == "ladder":
                    self._mq_toggle_ladder(not self.project.millionaire.show_ladder)
                elif arg == "show":
                    self.ensure_millionaire_layer(visible=True)
                elif arg == "hide":
                    self.ensure_millionaire_layer(visible=False)
                else:
                    return {"ok": False, "error": f"unknown millionaire command \"{argument}\""}
            else:
                handler = self._hotkey_actions().get(action)
                if handler is None:
                    return {"ok": False, "error": f"unknown action \"{action}\"; try: anycam ctl list"}
                handler()
        except Exception as exc:  # noqa: BLE001 - a bad request must not reach the window
            self.log_event(f"ctl {action}: {type(exc).__name__}: {exc}")
            return {"ok": False, "error": f"{action} failed: {type(exc).__name__}"}
        self.log_event(f"ctl: {action}" + (f" {argument}" if argument else ""))
        return {"ok": True, "state": self.ctl_state()}
