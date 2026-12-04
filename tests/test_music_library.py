"""Tests for persistent MusicLibrary, metadata/artwork extraction, playlists, queue & resume."""
from __future__ import annotations

import math
import shutil
import struct
import subprocess
import time
import wave
from pathlib import Path
from unittest import mock

import pytest
from PIL import Image

from anycam import music, music_library
from anycam.model import default_project


def _write_wav(path: Path, seconds: float = 1.5, freq: float = 440.0) -> Path:
    rate = 48000
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"".join(
            struct.pack("<h", int(0.45 * 32767 * math.sin(2 * math.pi * freq * i / rate)))
            for i in range(int(rate * seconds))
        ))
    return path


def test_available_audio_codecs_reports_installed_decoders():
    codecs = music.available_audio_codecs()
    assert "WAV" in codecs
    assert any(c in codecs for c in ("MP3", "FLAC", "Opus", "AAC / M4A"))


def test_recursive_folder_scan_bulk_import_and_duplicate_detection(tmp_path):
    root = tmp_path / "music_root"
    t1 = _write_wav(root / "chill" / "alpha.wav", seconds=1.0, freq=330.0)
    t2 = _write_wav(root / "chill" / "deep" / "beta.wav", seconds=1.2, freq=520.0)
    # Exact byte copy under a different filename -> content-fingerprint duplicate!
    dup_copy = root / "chill" / "deep" / "beta_renamed_copy.wav"
    shutil.copy2(t2, dup_copy)
    # Ignored files: hidden audio and non-audio txt
    _write_wav(root / "chill" / ".hidden.wav", seconds=0.5)
    (root / "chill" / "notes.txt").write_text("not audio", encoding="utf-8")

    lib = music_library.MusicLibrary(tmp_path / "lib.json", artwork_dir=tmp_path / "art")
    res = lib.import_paths([root])
    assert len(res.added) == 2
    assert res.duplicates == 1
    assert {Path(r.path).name for r in lib.all_tracks()} == {t1.name, t2.name}

    # Re-importing the exact same folder adds 0 new tracks and flags all 3 as duplicates
    res2 = lib.import_paths([root])
    assert len(res2.added) == 0
    assert res2.duplicates == 3


def test_metadata_and_artwork_extraction_and_session_persistence(tmp_path):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg unavailable")
    cov = tmp_path / "cover_src.jpg"
    Image.new("RGB", (96, 96), (220, 40, 120)).save(cov)
    mp3 = tmp_path / "neon.mp3"
    subprocess.run([
        "ffmpeg", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1.6",
        "-i", str(cov),
        "-map", "0:a", "-map", "1:v",
        "-metadata", "title=Midnight Synth",
        "-metadata", "artist=AnyCam Band",
        "-metadata", "album=Night Drive",
        "-c:a", "libmp3lame", "-c:v", "mjpeg", "-disposition:v", "attached_pic",
        str(mp3),
    ], check=True)

    # Also test folder cover.jpg fallback for a WAV without embedded art
    album_dir = tmp_path / "wav_album"
    wav = _write_wav(album_dir / "sunrise.wav", seconds=1.2, freq=660.0)
    Image.new("RGB", (80, 80), (40, 180, 220)).save(album_dir / "cover.jpg")

    lib_file = tmp_path / "music_library.json"
    art_dir = tmp_path / "art"
    lib = music_library.MusicLibrary(lib_file, artwork_dir=art_dir)
    res = lib.import_paths([mp3, wav], extract_metadata=True)
    assert len(res.added) == 2

    rec_mp3 = lib.track_by_path(str(mp3))
    assert rec_mp3 is not None
    assert rec_mp3.title == "Midnight Synth"
    assert rec_mp3.artist == "AnyCam Band"
    assert rec_mp3.album == "Night Drive"
    assert rec_mp3.duration_s >= 1.4
    assert rec_mp3.artwork_path and Path(rec_mp3.artwork_path).is_file()

    rec_wav = lib.track_by_path(str(wav))
    assert rec_wav is not None
    assert rec_wav.artwork_path and Path(rec_wav.artwork_path).is_file()

    # Favorite + Playlist + Playback position bookmark persist across reloads
    assert lib.toggle_favorite(rec_mp3.id) is True
    pl = lib.create_playlist("Stream Chill", [rec_mp3.id, rec_wav.id])
    lib.save_playback_state(
        queue_paths=[str(mp3), str(wav)],
        track_path=str(mp3),
        position_s=42.5,
        playlist_id=pl.id,
        repeat="one",
        shuffle=True,
    )

    reloaded = music_library.MusicLibrary(lib_file, artwork_dir=art_dir)
    reloaded.load()
    assert len(reloaded.all_tracks()) == 2
    r_mp3 = reloaded.track_by_path(str(mp3))
    assert r_mp3 is not None and r_mp3.favorite is True and r_mp3.title == "Midnight Synth"
    assert len(reloaded.playlists()) == 1 and reloaded.playlists()[0].name == "Stream Chill"
    bm = reloaded.playback_bookmark()
    assert bm.track_path == str(mp3) and bm.position_s == 42.5
    assert bm.repeat == "one" and bm.shuffle is True


def test_favorites_search_filtering_and_playlist_crud_and_reorder(tmp_path):
    folder = tmp_path / "pack"
    t1 = _write_wav(folder / "ambient_rain.wav", seconds=1.0, freq=220.0)
    t2 = _write_wav(folder / "cyber_pulse.wav", seconds=1.1, freq=440.0)
    stream = "https://radio.example.com/lofi.mp3"

    lib = music_library.MusicLibrary(tmp_path / "lib.json", artwork_dir=tmp_path / "art")
    lib.import_paths([t1, t2, stream])
    r1 = lib.track_by_path(str(t1))
    r2 = lib.track_by_path(str(t2))
    rs = lib.track_by_path(stream)
    assert r1 and r2 and rs

    lib.toggle_favorite(r2.id)
    assert [r.id for r in lib.query_tracks(favorites_only=True)] == [r2.id]
    assert [r.id for r in lib.query_tracks(streams_only=True)] == [rs.id]
    assert [r.id for r in lib.query_tracks("cyber")] == [r2.id]

    # Playlist CRUD + add entire folder to playlist + drag-and-drop reorder
    pl = lib.create_playlist("Party")
    assert lib.rename_playlist(pl.id, "Stream Party") is True
    assert lib.playlist(pl.id).name == "Stream Party"
    res = lib.import_paths([folder], playlist_id=pl.id)
    assert len(res.matched) == 2
    assert [r.id for r in lib.query_tracks(playlist_id=pl.id)] == [r1.id, r2.id]

    assert lib.reorder_playlist(pl.id, [r2.id, r1.id]) is True
    assert [r.id for r in lib.query_tracks(playlist_id=pl.id)] == [r2.id, r1.id]
    assert lib.remove_from_playlist(pl.id, 0) is True
    assert [r.id for r in lib.query_tracks(playlist_id=pl.id)] == [r1.id]
    assert lib.delete_playlist(pl.id) is True
    assert lib.playlists() == []


def test_music_player_insert_next_reorder_and_play_at_resume(tmp_path):
    t1 = str(_write_wav(tmp_path / "a.wav", seconds=2.5, freq=330.0))
    t2 = str(_write_wav(tmp_path / "b.wav", seconds=2.5, freq=550.0))
    t3 = str(_write_wav(tmp_path / "c.wav", seconds=2.5, freq=770.0))

    p = music.MusicPlayer(repeat="all", shuffle=False)
    try:
        p.set_tracks([t1, t2], autoplay=True)
        assert p.index == 0
        # Play Next inserts t3 directly after active t1
        assert p.insert_next([t3]) == 1
        assert p.tracks == [t1, t3, t2]
        assert p.next_track(manual=True) is True
        assert p.current_path == t3

        # Reorder tracks (drag-and-drop) preserves currently playing track index!
        assert p.reorder_tracks([t2, t1, t3]) is True
        assert p.current_path == t3 and p.index == 2

        # play_at resumes at saved playback position
        assert p.play_at(0, position_s=1.2) is True
        time.sleep(0.25)
        pos_s, _dur = p.position_duration()
        assert pos_s >= 0.95
    finally:
        p.stop()


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_gui_reworked_music_tab_library_playlists_and_resume(qapp, tmp_path):
    from anycam.gui_many import ManyCamWindow

    folder = tmp_path / "tracks"
    t1 = str(_write_wav(folder / "one.wav", seconds=2.0, freq=330.0))
    t2 = str(_write_wav(folder / "nested" / "two.wav", seconds=2.0, freq=660.0))

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        assert win.music_subtabs.count() == 4
        assert [win.music_subtabs.tabText(i) for i in range(4)] == ["Queue", "Library", "Playlists", "Karaoke"]

        # Import folder recursively into Library
        res = win._import_into_library_bg([str(folder)])
        assert len(res.added) == 2
        assert win.music_library_list.count() == 2

        # Filter & Favorites in Library UI
        win.music_search_edit.setText("two")
        assert win.music_library_list.count() == 1
        win.music_search_edit.setText("")
        assert win.music_library_list.count() == 2

        win.music_library_list.item(0).setSelected(True)
        win._music_library_toggle_fav_selected()
        win._set_music_lib_filter("favorites")
        assert win.music_library_list.count() == 1
        win._set_music_lib_filter("all")

        # Playlists CRUD & Play Next
        pl = win._music_library.create_playlist("Chill Mix", [r.id for r in win._music_library.all_tracks()])
        win._refresh_music_playlists_view(select_id=pl.id)
        assert win.music_playlist_tracks.count() == 2

        fake_engine = mock.MagicMock()
        fake_engine.music_player = object()
        fake_engine.music_status.return_value = {
            "state": "playing", "index": 0, "tracks": [t1],
            "title": "one", "artist": "AnyCam Music", "path": t1,
            "pos_s": 35.0, "dur_s": 120.0, "repeat": "all", "shuffle": False,
            "local_monitor": False, "error": "", "monitor_error": "",
        }
        win.engine = fake_engine

        assert win.music_add_queue_items([t1], autoplay_if_idle=True) == 1
        assert win.music_insert_queue_next([t2]) == 1
        assert win._all_music_tracks() == [t1, t2]
        fake_engine.music_insert_next.assert_called_once_with([t2])

        # Save bookmark and verify Resume calls music_play_at with saved position!
        win._save_music_bookmark()
        bm = win._music_library.playback_bookmark()
        assert bm.track_path == t1 and bm.position_s == 35.0
        win._music_pending_resume = (bm.track_path, bm.position_s)
        win._music_resume_bookmark_clicked()
        fake_engine.music_play_at.assert_called_once_with(0, position_s=35.0)
    finally:
        win.engine = None
        win.close()
