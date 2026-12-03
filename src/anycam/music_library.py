"""Persistent Music Library, metadata/artwork extractor, deduplication & playlists.

Stores all imported tracks, favorites, named playlists, and the last playback
position atomically under ``config.config_dir() / "music_library.json"`` and
caches embedded/folder album artwork thumbnails under
``config.cache_dir() / "music_art"``.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import gi
from PIL import Image

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from . import config, music  # noqa: E402

Gst.init(None)

_COVER_FILENAMES: tuple[str, ...] = (
    "cover.jpg", "cover.jpeg", "cover.png", "cover.webp",
    "folder.jpg", "folder.jpeg", "folder.png",
    "front.jpg", "front.png", "album.jpg", "album.png",
)


def library_path() -> Path:
    return config.config_dir() / "music_library.json"


def artwork_cache_dir() -> Path:
    return config.cache_dir() / "music_art"


def file_fingerprint(path: Path) -> str:
    """Fast content fingerprint (size + SHA-256 of first & last 64 KiB) for duplicate detection."""
    try:
        st = path.stat()
        size = int(st.st_size)
        h = hashlib.sha256()
        h.update(str(size).encode("ascii"))
        with path.open("rb") as fh:
            head = fh.read(65536)
            h.update(head)
            if size > 65536:
                fh.seek(max(0, size - 65536))
                h.update(fh.read(65536))
        return f"{size}:{h.hexdigest()[:24]}"
    except OSError:
        return ""


def _canonical_path(item: str) -> str:
    norm = music.normalize_track_item(item)
    if not norm:
        return ""
    if music.is_stream_uri(norm):
        return norm
    try:
        return str(Path(norm).resolve())
    except OSError:
        return norm


def _is_supported_audio_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in music.AUDIO_EXTENSIONS


def scan_audio_folder(folder: str | os.PathLike) -> list[str]:
    """Recursively discover all supported audio files inside ``folder`` (cycle-safe)."""
    root = Path(folder).expanduser()
    if not root.is_dir():
        return []
    found: list[str] = []
    seen_dirs: set[tuple[int, int]] = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        try:
            st = os.stat(dirpath)
            key = (st.st_dev, st.st_ino)
        except OSError:
            dirnames[:] = []
            continue
        if key in seen_dirs:
            dirnames[:] = []
            continue
        seen_dirs.add(key)
        # Skip hidden directories & sort for deterministic track order
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            cand = Path(dirpath) / fname
            if _is_supported_audio_file(cand):
                found.append(_canonical_path(str(cand)))
    return found


def _save_artwork_bytes(raw_bytes: bytes, cache_dir: Path) -> str:
    if not raw_bytes:
        return ""
    try:
        digest = hashlib.sha256(raw_bytes).hexdigest()[:20]
        cache_dir.mkdir(parents=True, exist_ok=True)
        out = cache_dir / f"{digest}.jpg"
        if out.exists() and out.stat().st_size > 0:
            return str(out)
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            img = opened.convert("RGB")
            img.thumbnail((160, 160), Image.Resampling.LANCZOS)
            tmp = cache_dir / f"{digest}.{uuid.uuid4().hex[:8]}.tmp.jpg"
            try:
                img.save(tmp, format="JPEG", quality=86)
                tmp.replace(out)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
        return str(out)
    except Exception:  # noqa: BLE001 - corrupt cover must never break metadata import
        return ""


def _find_folder_cover(audio_path: Path, cache_dir: Path) -> str:
    parent = audio_path.parent
    for name in _COVER_FILENAMES:
        cand = parent / name
        if cand.is_file():
            try:
                return _save_artwork_bytes(cand.read_bytes(), cache_dir)
            except OSError:
                continue
    return ""


def extract_track_metadata(
    item: str,
    *,
    cache_dir: Path | None = None,
    timeout_s: float = 2.5,
) -> dict[str, object]:
    """Extract title, artist, album, duration_s, codec, and artwork_path via GStreamer Discoverer."""
    fallback_title = music.track_display_name(item)
    if music.is_stream_uri(item):
        return {
            "title": fallback_title,
            "artist": "Internet Radio",
            "album": "",
            "duration_s": 0.0,
            "codec": "Stream",
            "artwork_path": "",
        }
    src = Path(item).expanduser()
    art_dir = cache_dir or artwork_cache_dir()
    meta: dict[str, object] = {
        "title": fallback_title,
        "artist": "",
        "album": "",
        "duration_s": 0.0,
        "codec": src.suffix.lstrip(".").upper(),
        "artwork_path": "",
    }
    if not src.exists():
        return meta

    try:
        gi.require_version("GstPbutils", "1.0")
        from gi.repository import GstPbutils

        disc = GstPbutils.Discoverer.new(int(max(0.5, timeout_s) * Gst.SECOND))
        info = disc.discover_uri(src.resolve().as_uri())
        dur_ns = int(info.get_duration() or 0)
        if dur_ns > 0 and dur_ns != Gst.CLOCK_TIME_NONE:
            meta["duration_s"] = round(dur_ns / float(Gst.SECOND), 2)

        tag_lists: list[Gst.TagList] = []
        sinfo = info.get_stream_info()
        if sinfo is not None:
            stags = sinfo.get_tags()
            if stags is not None:
                tag_lists.append(stags)
        for astream in info.get_audio_streams() or ():
            atags = astream.get_tags()
            if atags is not None:
                tag_lists.append(atags)

        for tags in tag_lists:
            for field_name, key in (("title", "title"), ("artist", "artist"),
                                    ("album", "album"), ("audio-codec", "codec")):
                ok, val = tags.get_string(field_name)
                if ok and val and val.strip():
                    if key != "title" or meta["title"] == fallback_title:
                        meta[key] = val.strip()
            if not meta["artwork_path"]:
                for img_key in ("image", "preview-image"):
                    ok, sample = tags.get_sample(img_key)
                    if ok and sample is not None:
                        buf = sample.get_buffer()
                        if buf is not None:
                            okm, mi = buf.map(Gst.MapFlags.READ)
                            if okm:
                                try:
                                    saved = _save_artwork_bytes(bytes(mi.data), art_dir)
                                    if saved:
                                        meta["artwork_path"] = saved
                                        break
                                finally:
                                    buf.unmap(mi)
    except Exception:  # noqa: BLE001 - keep filename fallback on unreadable tags
        pass

    if not meta["artwork_path"]:
        meta["artwork_path"] = _find_folder_cover(src, art_dir)
    return meta


def _safe_float(val: object, default: float = 0.0) -> float:
    try:
        num = float(val) if val is not None else default
    except (TypeError, ValueError):
        return default
    return num if (num == num and abs(num) != float("inf")) else default


@dataclass
class TrackRecord:
    id: str
    path: str
    title: str = ""
    artist: str = ""
    album: str = ""
    duration_s: float = 0.0
    codec: str = ""
    artwork_path: str = ""
    favorite: bool = False
    fingerprint: str = ""
    added_at: float = field(default_factory=time.time)
    is_stream: bool = False
    metadata_loaded: bool = False

    def display_title(self) -> str:
        return self.title or music.track_display_name(self.path)

    def display_artist(self) -> str:
        return self.artist or ("Internet Radio" if self.is_stream else "Unknown Artist")

    @classmethod
    def from_dict(cls, data: dict) -> "TrackRecord":
        path = str(data.get("path") or "").strip()
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:10]),
            path=path,
            title=str(data.get("title") or ""),
            artist=str(data.get("artist") or ""),
            album=str(data.get("album") or ""),
            duration_s=max(0.0, _safe_float(data.get("duration_s"), 0.0)),
            codec=str(data.get("codec") or ""),
            artwork_path=str(data.get("artwork_path") or ""),
            favorite=bool(data.get("favorite", False)),
            fingerprint=str(data.get("fingerprint") or ""),
            added_at=_safe_float(data.get("added_at"), 0.0),
            is_stream=bool(data.get("is_stream", music.is_stream_uri(path))),
            metadata_loaded=bool(data.get("metadata_loaded", False)),
        )


@dataclass
class MusicPlaylist:
    id: str
    name: str
    track_ids: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> "MusicPlaylist":
        raw_ids = data.get("track_ids")
        tids = [str(x) for x in raw_ids if isinstance(x, str) and x] if isinstance(raw_ids, list) else []
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:10]),
            name=str(data.get("name") or "Playlist").strip() or "Playlist",
            track_ids=tids,
        )


@dataclass
class PlaybackBookmark:
    queue_paths: list[str] = field(default_factory=list)
    track_path: str = ""
    position_s: float = 0.0
    playlist_id: str = ""
    repeat: str = "all"
    shuffle: bool = False

    @classmethod
    def from_dict(cls, data: dict | None) -> "PlaybackBookmark":
        if not isinstance(data, dict):
            return cls()
        raw_q = data.get("queue_paths")
        q = [str(x) for x in raw_q if isinstance(x, str) and x] if isinstance(raw_q, list) else []
        rep = str(data.get("repeat") or "all").strip().lower()
        return cls(
            queue_paths=q,
            track_path=str(data.get("track_path") or ""),
            position_s=max(0.0, _safe_float(data.get("position_s"), 0.0)),
            playlist_id=str(data.get("playlist_id") or ""),
            repeat=rep if rep in music.REPEAT_MODES else "all",
            shuffle=bool(data.get("shuffle", False)),
        )


@dataclass
class ImportResult:
    added: list[TrackRecord] = field(default_factory=list)
    matched: list[TrackRecord] = field(default_factory=list)
    duplicates: int = 0
    skipped: int = 0


class MusicLibrary:
    """Thread-safe persistent music library with playlists, search, favorites & bookmarks."""

    def __init__(self, path: Path | None = None, *, artwork_dir: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._path = Path(path) if path is not None else library_path()
        self._artwork_dir = Path(artwork_dir) if artwork_dir is not None else artwork_cache_dir()
        self._tracks: dict[str, TrackRecord] = {}
        self._order: list[str] = []
        self._by_path: dict[str, str] = {}
        self._by_fp: dict[str, str] = {}
        self._playlists: dict[str, MusicPlaylist] = {}
        self._playlist_order: list[str] = []
        self._bookmark = PlaybackBookmark()

    # ------------------------------------------------------------ persistence
    def load(self) -> None:
        with self._lock:
            if not self._path.exists():
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return
            if not isinstance(raw, dict):
                return
            self._tracks.clear()
            self._order.clear()
            self._by_path.clear()
            self._by_fp.clear()
            for item in raw.get("tracks") or ():
                if not isinstance(item, dict):
                    continue
                rec = TrackRecord.from_dict(item)
                if not rec.path:
                    continue
                if rec.id in self._tracks:
                    continue
                self._tracks[rec.id] = rec
                self._order.append(rec.id)
                self._by_path[rec.path] = rec.id
                if rec.fingerprint:
                    self._by_fp[rec.fingerprint] = rec.id
            self._playlists.clear()
            self._playlist_order.clear()
            for pitem in raw.get("playlists") or ():
                if not isinstance(pitem, dict):
                    continue
                pl = MusicPlaylist.from_dict(pitem)
                pl.track_ids = [tid for tid in pl.track_ids if tid in self._tracks]
                if pl.id in self._playlists:
                    continue
                self._playlists[pl.id] = pl
                self._playlist_order.append(pl.id)
            self._bookmark = PlaybackBookmark.from_dict(raw.get("playback"))

    def save(self) -> None:
        with self._lock:
            payload = {
                "version": 1,
                "tracks": [asdict(self._tracks[tid]) for tid in self._order if tid in self._tracks],
                "playlists": [asdict(self._playlists[pid]) for pid in self._playlist_order if pid in self._playlists],
                "playback": asdict(self._bookmark),
            }
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")
                tmp.replace(self._path)
            except OSError:
                pass

    # ------------------------------------------------------------ tracks & import
    def track(self, track_id: str) -> TrackRecord | None:
        with self._lock:
            return self._tracks.get(track_id)

    def track_by_path(self, path: str) -> TrackRecord | None:
        canon = _canonical_path(path)
        with self._lock:
            tid = self._by_path.get(canon) or self._by_path.get(path)
            return self._tracks.get(tid) if tid else None

    def all_tracks(self) -> list[TrackRecord]:
        with self._lock:
            return [self._tracks[tid] for tid in self._order if tid in self._tracks]

    def import_paths(
        self,
        items: list[str | os.PathLike],
        *,
        playlist_id: str | None = None,
        extract_metadata: bool = False,
    ) -> ImportResult:
        """Import files, recursive folders, or stream URLs with duplicate detection."""
        expanded: list[str] = []
        skipped = 0
        for raw in items:
            text = str(raw or "").strip()
            if not text:
                continue
            if music.is_stream_uri(text):
                expanded.append(text)
                continue
            p = Path(text).expanduser()
            if p.is_dir():
                expanded.extend(scan_audio_folder(p))
            elif _is_supported_audio_file(p):
                expanded.append(_canonical_path(str(p)))
            else:
                skipped += 1

        res = ImportResult(skipped=skipped)
        added_or_existing_ids: list[str] = []

        with self._lock:
            for item in expanded:
                is_stream = music.is_stream_uri(item)
                canon = item if is_stream else _canonical_path(item)
                existing_id = self._by_path.get(canon)
                fp = ""
                if existing_id is None and not is_stream:
                    fp = file_fingerprint(Path(canon))
                    if fp:
                        existing_id = self._by_fp.get(fp)
                if existing_id is not None and existing_id in self._tracks:
                    res.duplicates += 1
                    rec = self._tracks[existing_id]
                    res.matched.append(rec)
                    added_or_existing_ids.append(rec.id)
                    continue
                rec = TrackRecord(
                    id=uuid.uuid4().hex[:10],
                    path=canon,
                    title=music.track_display_name(canon),
                    artist="Internet Radio" if is_stream else "",
                    codec="Stream" if is_stream else Path(canon).suffix.lstrip(".").upper(),
                    fingerprint=fp,
                    is_stream=is_stream,
                    metadata_loaded=is_stream,
                )
                self._tracks[rec.id] = rec
                self._order.append(rec.id)
                self._by_path[canon] = rec.id
                if fp:
                    self._by_fp[fp] = rec.id
                res.added.append(rec)
                res.matched.append(rec)
                added_or_existing_ids.append(rec.id)

            if playlist_id and playlist_id in self._playlists and added_or_existing_ids:
                pl = self._playlists[playlist_id]
                existing_set = set(pl.track_ids)
                for tid in added_or_existing_ids:
                    if tid not in existing_set:
                        pl.track_ids.append(tid)
                        existing_set.add(tid)

        if extract_metadata and res.added:
            for rec in res.added:
                self.refresh_track_metadata(rec.id)
        self.save()
        return res

    def refresh_track_metadata(self, track_id: str) -> TrackRecord | None:
        with self._lock:
            rec = self._tracks.get(track_id)
            if rec is None:
                return None
            path = rec.path
        meta = extract_track_metadata(path, cache_dir=self._artwork_dir)
        with self._lock:
            rec = self._tracks.get(track_id)
            if rec is None:
                return None
            rec.title = str(meta.get("title") or rec.title)
            rec.artist = str(meta.get("artist") or rec.artist)
            rec.album = str(meta.get("album") or rec.album)
            rec.duration_s = float(meta.get("duration_s") or rec.duration_s)
            rec.codec = str(meta.get("codec") or rec.codec)
            art = str(meta.get("artwork_path") or "")
            if art:
                rec.artwork_path = art
            rec.metadata_loaded = True
            return rec

    def extract_metadata_async(
        self,
        track_ids: list[str],
        *,
        on_track: Callable[[TrackRecord], None] | None = None,
        on_done: Callable[[], None] | None = None,
    ) -> threading.Thread:
        """Extract metadata & cover art off the UI thread, saving on completion."""
        ids = list(track_ids)

        def _worker() -> None:
            for tid in ids:
                rec = self.refresh_track_metadata(tid)
                if rec is not None and on_track is not None:
                    try:
                        on_track(rec)
                    except Exception:  # noqa: BLE001
                        pass
            self.save()
            if on_done is not None:
                try:
                    on_done()
                except Exception:  # noqa: BLE001
                    pass

        t = threading.Thread(target=_worker, daemon=True, name="anycam-music-meta")
        t.start()
        return t

    def remove_track(self, track_id: str) -> bool:
        with self._lock:
            rec = self._tracks.pop(track_id, None)
            if rec is None:
                return False
            self._order = [tid for tid in self._order if tid != track_id]
            if self._by_path.get(rec.path) == track_id:
                del self._by_path[rec.path]
            if rec.fingerprint and self._by_fp.get(rec.fingerprint) == track_id:
                del self._by_fp[rec.fingerprint]
            for pl in self._playlists.values():
                pl.track_ids = [tid for tid in pl.track_ids if tid != track_id]
        self.save()
        return True

    def toggle_favorite(self, track_id: str) -> bool:
        with self._lock:
            rec = self._tracks.get(track_id)
            if rec is None:
                return False
            rec.favorite = not rec.favorite
            val = rec.favorite
        self.save()
        return val

    def set_favorite(self, track_id: str, fav: bool) -> bool:
        with self._lock:
            rec = self._tracks.get(track_id)
            if rec is None:
                return False
            rec.favorite = bool(fav)
        self.save()
        return True

    def query_tracks(
        self,
        search: str = "",
        *,
        favorites_only: bool = False,
        streams_only: bool = False,
        playlist_id: str = "",
    ) -> list[TrackRecord]:
        needle = (search or "").strip().lower()
        with self._lock:
            if playlist_id and playlist_id in self._playlists:
                source = [self._tracks[tid] for tid in self._playlists[playlist_id].track_ids
                          if tid in self._tracks]
            else:
                source = [self._tracks[tid] for tid in self._order if tid in self._tracks]
            out: list[TrackRecord] = []
            for rec in source:
                if favorites_only and not rec.favorite:
                    continue
                if streams_only and not rec.is_stream:
                    continue
                if needle:
                    hay = " ".join((
                        rec.title, rec.artist, rec.album, rec.codec, Path(rec.path).name,
                    )).lower()
                    if needle not in hay:
                        continue
                out.append(rec)
            return out

    def find_metadata_duplicates(self) -> list[list[TrackRecord]]:
        """Group library tracks that share identical normalized (title, artist, rounded duration)."""
        groups: dict[tuple[str, str, int], list[TrackRecord]] = {}
        with self._lock:
            for tid in self._order:
                rec = self._tracks.get(tid)
                if rec is None or rec.is_stream or rec.duration_s <= 0.5:
                    continue
                key = (
                    rec.display_title().strip().lower(),
                    rec.artist.strip().lower(),
                    int(round(rec.duration_s)),
                )
                groups.setdefault(key, []).append(rec)
        return [grp for grp in groups.values() if len(grp) > 1]

    # ------------------------------------------------------------ playlists
    def playlists(self) -> list[MusicPlaylist]:
        with self._lock:
            return [self._playlists[pid] for pid in self._playlist_order if pid in self._playlists]

    def playlist(self, playlist_id: str) -> MusicPlaylist | None:
        with self._lock:
            return self._playlists.get(playlist_id)

    def create_playlist(self, name: str, track_ids: list[str] | None = None) -> MusicPlaylist:
        clean = (name or "").strip() or "New Playlist"
        with self._lock:
            valid = [tid for tid in (track_ids or ()) if tid in self._tracks]
            pl = MusicPlaylist(id=uuid.uuid4().hex[:10], name=clean, track_ids=valid)
            self._playlists[pl.id] = pl
            self._playlist_order.append(pl.id)
        self.save()
        return pl

    def rename_playlist(self, playlist_id: str, new_name: str) -> bool:
        clean = (new_name or "").strip()
        if not clean:
            return False
        with self._lock:
            pl = self._playlists.get(playlist_id)
            if pl is None:
                return False
            pl.name = clean
        self.save()
        return True

    def delete_playlist(self, playlist_id: str) -> bool:
        with self._lock:
            if playlist_id not in self._playlists:
                return False
            del self._playlists[playlist_id]
            self._playlist_order = [pid for pid in self._playlist_order if pid != playlist_id]
        self.save()
        return True

    def add_to_playlist(self, playlist_id: str, track_ids: list[str]) -> int:
        with self._lock:
            pl = self._playlists.get(playlist_id)
            if pl is None:
                return 0
            existing = set(pl.track_ids)
            added = 0
            for tid in track_ids:
                if tid in self._tracks and tid not in existing:
                    pl.track_ids.append(tid)
                    existing.add(tid)
                    added += 1
        if added:
            self.save()
        return added

    def remove_from_playlist(self, playlist_id: str, index: int) -> bool:
        with self._lock:
            pl = self._playlists.get(playlist_id)
            if pl is None or not (0 <= index < len(pl.track_ids)):
                return False
            del pl.track_ids[index]
        self.save()
        return True

    def reorder_playlist(self, playlist_id: str, ordered_track_ids: list[str]) -> bool:
        with self._lock:
            pl = self._playlists.get(playlist_id)
            if pl is None:
                return False
            pl.track_ids = [tid for tid in ordered_track_ids if tid in self._tracks]
        self.save()
        return True

    # ------------------------------------------------------------ playback bookmark
    def playback_bookmark(self) -> PlaybackBookmark:
        with self._lock:
            return PlaybackBookmark(
                queue_paths=list(self._bookmark.queue_paths),
                track_path=self._bookmark.track_path,
                position_s=self._bookmark.position_s,
                playlist_id=self._bookmark.playlist_id,
                repeat=self._bookmark.repeat,
                shuffle=self._bookmark.shuffle,
            )

    def save_playback_state(
        self,
        *,
        queue_paths: list[str] | None = None,
        track_path: str | None = None,
        position_s: float | None = None,
        playlist_id: str | None = None,
        repeat: str | None = None,
        shuffle: bool | None = None,
    ) -> None:
        with self._lock:
            if queue_paths is not None:
                self._bookmark.queue_paths = [p for p in queue_paths if p]
            if track_path is not None:
                self._bookmark.track_path = str(track_path)
            if position_s is not None:
                self._bookmark.position_s = max(0.0, float(position_s))
            if playlist_id is not None:
                self._bookmark.playlist_id = str(playlist_id)
            if repeat is not None and repeat in music.REPEAT_MODES:
                self._bookmark.repeat = repeat
            if shuffle is not None:
                self._bookmark.shuffle = bool(shuffle)
        self.save()
