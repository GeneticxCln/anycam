"""Regression tests for the v1.15 full-project audit (Waves 1-6)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest


def test_encoded_feed_keyframe_request_is_rate_limited():
    from anycam.engine import encoders

    class _FullAppsrc:
        def get_property(self, name: str):
            return 12 if name in ("current-level-buffers", "max-buffers") else 0

        def emit(self, *_args):
            return None

    class _FakeBuf:
        def has_flags(self, _flag):
            return False  # keyframe clears skipping, then hits full queue again

    class _FakeSample:
        def get_buffer(self):
            return _FakeBuf()

    requests = []
    feed = encoders.EncodedFeed(
        appsrc=_FullAppsrc(),
        request_keyframe=lambda: requests.append(1),
    )
    sample = _FakeSample()

    # Repeated queue-full hits within KEYFRAME_COOLDOWN_S must NOT storm keyframes.
    for _ in range(25):
        feed.push(sample)
    assert len(requests) == 1


def test_face_decode_handles_non_finite_and_corrupt_outputs():
    from anycam import face

    bad_outs = [
        np.full((1, 10, 1), np.nan, dtype=np.float32),
        np.full((1, 10, 1), np.inf, dtype=np.float32),
        np.full((1, 10, 4), 1e30, dtype=np.float32),
        np.full((1, 10, 10), np.nan, dtype=np.float32),
    ]
    names = ["cls_8", "obj_8", "bbox_8", "kps_8"]
    result = face._decode(bad_outs, names, 640, 480, 640, 480, 0.5)
    assert isinstance(result, list)
    assert result == []

    # Empty outputs should also return [] cleanly.
    assert face._decode([], [], 640, 480, 640, 480, 0.5) == []


def test_is_mjpeg_stream_malformed_url_returns_false():
    from anycam import sources

    assert sources.is_mjpeg_stream("http://[::1:bad/stream.mjpg") is False
    assert sources.is_mjpeg_stream("") is False


def test_crashguard_previous_crash_handles_corrupt_types(tmp_path, monkeypatch):
    from anycam import crashguard

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    marker = crashguard.marker_path()
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps({"pid": "not-an-int", "started": "not-a-float", "stage": "running"}),
        encoding="utf-8",
    )
    crash = crashguard.previous_crash()
    assert crash is not None
    assert crash.stage == "running"
    assert isinstance(crash.pid, int)
    assert isinstance(crash.started, float)


def test_credentials_query_secrets_and_locked_keyring_short_circuit():
    from anycam import credentials

    # Query secrets like Instagram (?a=...) and generic (?token=...) must be protected.
    url = "rtmps://live-upload.instagram.com:443/rtmp/1800?s_bl=1&a=AbCdEf1234567890&token=SecretTok99"
    protected = credentials.protect(url)
    assert "AbCdEf1234567890" not in protected
    assert "SecretTok99" not in protected
    assert credentials.reveal(protected) == url

    # A failing/locked keyring must short-circuit after a single attempt.
    class _LockedStore(credentials.Store):
        def __init__(self):
            self.calls = 0

        def available(self) -> bool:
            return True

        def store(self, secret_id: str, label: str, value: str) -> bool:
            self.calls += 1
            self.error = "keyring locked"
            return False

        def lookup(self, secret_id: str) -> str | None:
            return None

        def delete(self, secret_id: str) -> bool:
            return False

    locked = _LockedStore()
    credentials.set_store(locked)
    multi = (
        "rtmps://a.example/rtmp/1800?a=FirstSecret1111&token=SecondSecret2222&sig=ThirdSecret3333"
    )
    out = credentials.protect(multi, stream=True)
    assert out == multi
    assert locked.calls == 1


def test_phone_tls_certificate_apple_safari_compliant(tmp_path):
    import shutil
    import subprocess

    from anycam.phone import tls

    cert_path, key_path = tls.ensure_certificate(tmp_path, host="192.168.1.42")
    assert cert_path.is_file() and key_path.is_file()
    try:
        from cryptography import x509
        from cryptography.x509.oid import ExtendedKeyUsageOID

        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        not_after = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after
        not_before = getattr(cert, "not_valid_before_utc", None) or cert.not_valid_before
        delta = not_after - not_before
        assert delta.days <= 398
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        assert ExtendedKeyUsageOID.SERVER_AUTH in eku
        ku = cert.extensions.get_extension_for_class(x509.KeyUsage).value
        assert ku.digital_signature is True
    except ImportError:
        openssl = shutil.which("openssl")
        if openssl is None:
            pytest.skip("neither cryptography nor openssl installed")
        text = subprocess.check_output(
            [openssl, "x509", "-in", str(cert_path), "-text", "-noout"],
            text=True,
        )
        assert "TLS Web Server Authentication" in text
        assert "Digital Signature" in text


def test_phone_firewall_ufw_quoted_enabled_and_backend_fallthrough(tmp_path, monkeypatch):
    from anycam.phone import firewall

    ufw_dir = tmp_path / "ufw"
    ufw_dir.mkdir()
    (ufw_dir / "ufw.conf").write_text('ENABLED="yes"\n', encoding="utf-8")
    (ufw_dir / "user.rules").write_text("# dummy rules without 8443\n-A ufw-user-input -p tcp --dport 22 -j ACCEPT\n", encoding="utf-8")
    defaults = tmp_path / "default_ufw"
    defaults.write_text('DEFAULT_INPUT_POLICY="DROP"\n', encoding="utf-8")
    assert firewall.ufw_blocks(8443, ufw_dir=ufw_dir, defaults=defaults) is True

    # Disabled UFW should fall through to nftables when nftables is active.
    (ufw_dir / "ufw.conf").write_text('ENABLED="no"\n', encoding="utf-8")
    monkeypatch.setattr(firewall, "UFW_DIR", ufw_dir)
    monkeypatch.setattr(firewall, "firewalld_running", lambda: False)
    monkeypatch.setattr(firewall, "_nftables_active", lambda: True)
    assert firewall.backend() == "nftables"


def test_streaming_kick_ivs_detection_and_query_slash():
    from anycam import streaming

    kick_url = "rtmps://fa723fc1b171.global-contribute.live-video.net/app/sk_us-west-2_abc123"
    assert streaming.detect_platform(kick_url) == "kick"

    # Query string containing '/' must not break server/key split.
    with_query = "rtmps://live-upload.instagram.com:443/rtmp/1800?s=foo/bar&a=xyz"
    pid, _server, key = streaming.split_target_url(with_query)
    assert pid == "instagram"
    assert key == "1800?s=foo/bar&a=xyz"

    kick_query = "rtmps://fa723fc1b171.global-contribute.live-video.net/app/sk_key?sig=a/b/c"
    pid2, server2, key2 = streaming.split_target_url(kick_query)
    assert pid2 == "kick"
    assert server2 == "rtmps://fa723fc1b171.global-contribute.live-video.net/app"
    assert key2 == "sk_key?sig=a/b/c"


def test_particles_internal_size_caps_portrait_dimensions():
    from anycam import particles

    w, h = particles.internal_size(1080, 1920)
    assert max(w, h) <= particles.MAX_SIDE
    assert w % 2 == 0 and h % 2 == 0
    assert h > w


def test_layouts_grid_kinds_includes_game_and_ndi():
    from anycam import layouts

    assert "game" in layouts.GRID_KINDS
    assert "ndi" in layouts.GRID_KINDS


def test_voice_changer_flushes_stale_tail_when_stage_reenabled():
    from anycam.voice_changer import VoiceChangerConfig, VoiceChangerProcessor

    dsp = VoiceChangerProcessor(sample_rate=48000)
    loud = np.full((960,), 0.8, dtype=np.float32)
    silence = np.zeros((960,), dtype=np.float32)

    # Warm radio/tone stage with loud signal, turn it off, then re-enable on silence.
    dsp.update_from_config(VoiceChangerConfig(enabled=True, preset="custom", radio_amount=0.9, tone=-0.6, mix=1.0))
    out1 = dsp.process_chunk(loud)
    assert np.all(np.isfinite(out1))

    dsp.update_from_config(VoiceChangerConfig(enabled=True, preset="custom", radio_amount=0.0, tone=0.0, mix=1.0))
    _ = dsp.process_chunk(silence)

    dsp.update_from_config(VoiceChangerConfig(enabled=True, preset="custom", radio_amount=0.9, tone=-0.6, mix=1.0))
    out_silent = dsp.process_chunk(silence)
    assert np.all(np.isfinite(out_silent))
    # Flushed tail must not leak loud pre-disable samples into silence.
    assert float(np.max(np.abs(out_silent))) < 1e-4


def test_karaoke_caps_oversized_lrc_and_handles_non_finite_position(tmp_path):
    from anycam import karaoke

    huge = tmp_path / "huge.lrc"
    huge.write_bytes(b"[00:01.00] line\n" * 200_000)  # > 2 MiB
    with pytest.raises(ValueError, match="too large"):
        karaoke.load_lyrics_file(huge)

    # Non-finite position must never crash render.
    widget = karaoke.KaraokeWidget(640, 180)
    widget.set_karaoke_state(
        playing=True,
        pos_s=float("nan"),
        dur_s=float("inf"),
        title="Test",
    )
    frame = widget.frame(0.0)
    assert frame.shape == (180, 640, 4)


def test_ctl_state_and_personality_persist_and_effects_bypass_clear(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from anycam.gui_many import ManyCamWindow
    from anycam.model import Layer, empty_project
    from anycam.ui import theme

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv("ANYCAM_PERSONALITY", raising=False)
    app = QApplication.instance() or QApplication([])
    proj = empty_project()
    cam = Layer("cam1", "camera", "Cam", source="/dev/video0", z=1)
    proj.scene.add_layer(cam)
    win = ManyCamWindow(proj)
    win.headless = False
    win._persist = False
    try:
        state = win.ctl_state()
        assert "live" in state
        assert "mic_enabled" in state
        assert "live" in win.ctl_action_names()

        # _persist=False must NOT write personality to disk even when headless=False.
        win.set_personality("midnight-neon")
        assert theme.saved_personality() == theme.DEFAULT_PERSONALITY

        # Explicit effect edits must clear tray bypass state so un-bypass never wipes edits.
        win._effects_bypassed = True
        win._bypass_saved_effects = {"cam1": {"brightness": 0.5}}
        cam.effects.brightness = 0.25
        win._apply_effects(cam)
        assert win._effects_bypassed is False
        assert win._bypass_saved_effects == {}
    finally:
        win.engine = None
        win.close()
        app.processEvents()


def test_packaging_recipes_include_v1_15_audit_dependencies():
    root = Path(__file__).resolve().parents[1]
    deb = (root / "packaging/deb/build.sh").read_text(encoding="utf-8")
    assert "pulseaudio-utils" in deb
    assert "python3-pyside6.qtquickwidgets" in deb

    pkgbuild = (root / "packaging/arch/PKGBUILD").read_text(encoding="utf-8")
    assert "pipewire-pulse" in pkgbuild
    assert "cloudflared" in pkgbuild

    release_yml = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "anycam/guests/static/guest.js" in release_yml
    assert "anycam/guests/static/guest.html" in release_yml
