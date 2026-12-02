"""Application personalities and dynamic Qt style sheets."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .. import config


@dataclass(frozen=True)
class Personality:
    """One complete visual personality for the AnyCam interface."""

    key: str
    name: str
    tagline: str
    description: str
    bg: str
    surface: str
    input_bg: str
    border: str
    button_bg: str
    button_border: str
    button_pressed: str
    accent: str
    accent_alt: str
    text: str
    muted: str
    primary_text: str
    danger_bg: str
    danger_border: str
    selected_bg: str
    hint_bg: str
    radius: int = 10
    is_light: bool = False


PERSONALITIES: tuple[Personality, ...] = (
    Personality(
        key="obsidian-slate",
        name="Obsidian Slate",
        tagline="Neutral dark · silver",
        description="Sleek neutral obsidian broadcast studio with crisp titanium-silver accents and zero colour bias.",
        bg="#0b0d12",
        surface="#13161f",
        input_bg="#0e1118",
        border="#232836",
        button_bg="#1a1f2b",
        button_border="#2c3344",
        button_pressed="#222836",
        accent="#e2e8f0",
        accent_alt="#94a3b8",
        text="#e5e9f0",
        muted="#8490a3",
        primary_text="#0b0d12",
        danger_bg="#3a1922",
        danger_border="#7c2839",
        selected_bg="#232b3b",
        hint_bg="#181e2a",
        radius=10,
    ),
    Personality(
        key="ocean-cobalt",
        name="Ocean Cobalt",
        tagline="Broadcast navy · sky",
        description="Clean television control-room look in deep cobalt and bright sky blue.",
        bg="#090e17",
        surface="#0f1726",
        input_bg="#0c1320",
        border="#1e2e4a",
        button_bg="#152136",
        button_border="#283e63",
        button_pressed="#1c2c47",
        accent="#38bdf8",
        accent_alt="#60a5fa",
        text="#e2ecf8",
        muted="#7c93b0",
        primary_text="#041521",
        danger_bg="#3a1b24",
        danger_border="#7c2d42",
        selected_bg="#16324d",
        hint_bg="#102236",
        radius=9,
    ),
    Personality(
        key="crimson-studio",
        name="Crimson Studio",
        tagline="Carbon dark · crimson",
        description="High-contrast live-production carbon deck with bold broadcast crimson accents.",
        bg="#0d0a0c",
        surface="#171215",
        input_bg="#120e10",
        border="#302127",
        button_bg="#22191d",
        button_border="#422c35",
        button_pressed="#2c2026",
        accent="#fb7185",
        accent_alt="#f43f5e",
        text="#f4e8ec",
        muted="#9e848d",
        primary_text="#14070b",
        danger_bg="#4a1622",
        danger_border="#9f1239",
        selected_bg="#36141f",
        hint_bg="#291219",
        radius=10,
    ),
    Personality(
        key="midnight-neon",
        name="Midnight Neon",
        tagline="Electric violet · synth",
        description="High-energy midnight canvas with neon violet highlights and deep indigo panels.",
        bg="#0a0814",
        surface="#131024",
        input_bg="#0f0c1d",
        border="#29214a",
        button_bg="#1b1633",
        button_border="#362c61",
        button_pressed="#241d42",
        accent="#c084fc",
        accent_alt="#818cf8",
        text="#ede9fe",
        muted="#958ab8",
        primary_text="#130720",
        danger_bg="#3f172b",
        danger_border="#8a2a54",
        selected_bg="#2b1e4d",
        hint_bg="#1d1536",
        radius=12,
    ),
    Personality(
        key="sunset-ember",
        name="Sunset Ember",
        tagline="Warm amber · cozy",
        description="Cozy, warm-lit creator desk with glowing tangerine and ember tones.",
        bg="#120d0b",
        surface="#1c1411",
        input_bg="#17100e",
        border="#36251f",
        button_bg="#261b16",
        button_border="#4a332a",
        button_pressed="#30221c",
        accent="#fb923c",
        accent_alt="#f97316",
        text="#f5e8e1",
        muted="#a68c80",
        primary_text="#1c0d04",
        danger_bg="#42191c",
        danger_border="#8f2e34",
        selected_bg="#3d2417",
        hint_bg="#291912",
        radius=11,
    ),
    Personality(
        key="solar-gold",
        name="Solar Gold",
        tagline="Cinema obsidian · gold",
        description="Sharp cinema grading suite with matte obsidian panels and brushed gold accents.",
        bg="#0e0d0a",
        surface="#181611",
        input_bg="#13110d",
        border="#332d20",
        button_bg="#242017",
        button_border="#473e2b",
        button_pressed="#2e291d",
        accent="#facc15",
        accent_alt="#f59e0b",
        text="#f2eee3",
        muted="#9e957c",
        primary_text="#1a1402",
        danger_bg="#401b1b",
        danger_border="#8a3030",
        selected_bg="#382f15",
        hint_bg="#262010",
        radius=8,
    ),
    Personality(
        key="rose-velvet",
        name="Rose Velvet",
        tagline="Soft plum · rose",
        description="Plush dark velvet with gentle rounded shapes and luminous rose-quartz accents.",
        bg="#120c11",
        surface="#1b1219",
        input_bg="#160e14",
        border="#352230",
        button_bg="#261823",
        button_border="#492e42",
        button_pressed="#301e2b",
        accent="#f472b6",
        accent_alt="#fb7185",
        text="#f7e8f0",
        muted="#a88799",
        primary_text="#1f0713",
        danger_bg="#421722",
        danger_border="#8f2a44",
        selected_bg="#3d1d31",
        hint_bg="#291522",
        radius=14,
    ),
    Personality(
        key="cyber-magenta",
        name="Cyber Magenta",
        tagline="Noir dark · magenta",
        description="Pitch-dark arcade noir lit with electric hot-magenta and fuchsia accents.",
        bg="#09070d",
        surface="#120e1a",
        input_bg="#0d0a14",
        border="#2d1d3d",
        button_bg="#1c1429",
        button_border="#3f2857",
        button_pressed="#251a36",
        accent="#f472b6",
        accent_alt="#e879f9",
        text="#f5e9f7",
        muted="#9d84ab",
        primary_text="#140717",
        danger_bg="#451629",
        danger_border="#9d174d",
        selected_bg="#2f1433",
        hint_bg="#241129",
        radius=11,
    ),
    Personality(
        key="nordic-frost",
        name="Nordic Frost",
        tagline="Arctic slate · ice",
        description="Calm Nordic slate palette with frosted glacier-blue accents for crisp readability.",
        bg="#0d1117",
        surface="#151c26",
        input_bg="#10161f",
        border="#263242",
        button_bg="#1c2633",
        button_border="#314156",
        button_pressed="#233040",
        accent="#7dd3fc",
        accent_alt="#93c5fd",
        text="#e6edf6",
        muted="#8296ad",
        primary_text="#081824",
        danger_bg="#3a1c24",
        danger_border="#7f2d40",
        selected_bg="#1a3145",
        hint_bg="#132433",
        radius=10,
    ),
    Personality(
        key="lavender-mist",
        name="Lavender Mist",
        tagline="Soft graphite · lilac",
        description="Relaxed graphite workspace with gentle periwinkle and soft lavender accents.",
        bg="#0f1018",
        surface="#181926",
        input_bg="#131420",
        border="#2c2e45",
        button_bg="#202234",
        button_border="#393c59",
        button_pressed="#282b42",
        accent="#a5b4fc",
        accent_alt="#c4b5fd",
        text="#eaecf9",
        muted="#8e92b3",
        primary_text="#111329",
        danger_bg="#3d1b29",
        danger_border="#832b4d",
        selected_bg="#27294a",
        hint_bg="#1c1e36",
        radius=12,
    ),
    Personality(
        key="copper-espresso",
        name="Copper Espresso",
        tagline="Rich roast · copper",
        description="Warm studio espresso tones paired with burnished bronze and copper highlights.",
        bg="#110d0a",
        surface="#1c1612",
        input_bg="#16110e",
        border="#362a21",
        button_bg="#261e18",
        button_border="#4a392d",
        button_pressed="#30251e",
        accent="#f59e0b",
        accent_alt="#fbbf24",
        text="#f3eae2",
        muted="#a38f7e",
        primary_text="#170f05",
        danger_bg="#421c1a",
        danger_border="#8c332d",
        selected_bg="#362413",
        hint_bg="#261a10",
        radius=9,
    ),
    Personality(
        key="forest-moss",
        name="Forest Moss",
        tagline="Deep pine · botanical",
        description="Grounded, eye-friendly woodland palette with fresh emerald highlights.",
        bg="#0a100d",
        surface="#111a15",
        input_bg="#0d1511",
        border="#203329",
        button_bg="#17241d",
        button_border="#2c4538",
        button_pressed="#1e3026",
        accent="#4ade80",
        accent_alt="#86efac",
        text="#e1efe6",
        muted="#7f9b8a",
        primary_text="#06170c",
        danger_bg="#3a1c20",
        danger_border="#7a2f38",
        selected_bg="#183825",
        hint_bg="#12261a",
        radius=10,
    ),
    Personality(
        key="matcha-olive",
        name="Matcha Olive",
        tagline="Warm olive · citrus",
        description="Earthy dark olive studio accented with crisp warm lime and chartreuse.",
        bg="#0e100b",
        surface="#171a12",
        input_bg="#12150e",
        border="#2c3322",
        button_bg="#202619",
        button_border="#3c472f",
        button_pressed="#28301f",
        accent="#a3e635",
        accent_alt="#bef264",
        text="#ecf2e1",
        muted="#8e9c7b",
        primary_text="#131c05",
        danger_bg="#3c1c1e",
        danger_border="#7d2f34",
        selected_bg="#283617",
        hint_bg="#1d2611",
        radius=10,
    ),
    Personality(
        key="mint-studio",
        name="Mint Studio",
        tagline="Classic dark · mint",
        description="The signature dark mint studio theme for fans of classic mint accents.",
        bg="#0b0e14",
        surface="#131822",
        input_bg="#0e131b",
        border="#222938",
        button_bg="#18202c",
        button_border="#283345",
        button_pressed="#1e2938",
        accent="#2dd4bf",
        accent_alt="#5eead0",
        text="#e2e8f0",
        muted="#8292a6",
        primary_text="#061412",
        danger_bg="#3a1922",
        danger_border="#7c2839",
        selected_bg="#133333",
        hint_bg="#112426",
        radius=10,
    ),
    Personality(
        key="paper-daylight",
        name="Paper Daylight",
        tagline="Bright daylight · cobalt",
        description="Airy, high-legibility light mode with crisp paper cards and royal cobalt accents.",
        bg="#f2f5f9",
        surface="#ffffff",
        input_bg="#eaf0f6",
        border="#cfd9e6",
        button_bg="#e6edf5",
        button_border="#bfd0e2",
        button_pressed="#d6e2ef",
        accent="#1d4ed8",
        accent_alt="#2563eb",
        text="#132030",
        muted="#5b6d82",
        primary_text="#ffffff",
        danger_bg="#fde8ea",
        danger_border="#d9707d",
        selected_bg="#dbeafe",
        hint_bg="#eff6ff",
        radius=10,
        is_light=True,
    ),
    Personality(
        key="warm-sand",
        name="Warm Sand",
        tagline="Soft linen · terracotta",
        description="Sunlit parchment light theme with warm sand surfaces and terracotta accents.",
        bg="#f7f3ec",
        surface="#fffdf9",
        input_bg="#f0e9de",
        border="#ddd3c4",
        button_bg="#ede5d8",
        button_border="#cfc2ae",
        button_pressed="#e2d7c6",
        accent="#c2410c",
        accent_alt="#ea580c",
        text="#261c14",
        muted="#756354",
        primary_text="#ffffff",
        danger_bg="#fde8e8",
        danger_border="#d97373",
        selected_bg="#ffedd5",
        hint_bg="#fff7ed",
        radius=11,
        is_light=True,
    ),
)

DEFAULT_PERSONALITY = "obsidian-slate"
PERSONALITY_BY_KEY: dict[str, Personality] = {p.key: p for p in PERSONALITIES}


def personality_file() -> Path:
    return config.config_dir() / "personality.json"


def saved_personality() -> str:
    env = os.environ.get("ANYCAM_PERSONALITY", "").strip().lower()
    if env in PERSONALITY_BY_KEY:
        return env
    path = personality_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        key = str(data.get("personality", "")).strip().lower() if isinstance(data, dict) else ""
        if key in PERSONALITY_BY_KEY:
            return key
    except (OSError, ValueError):
        pass
    return DEFAULT_PERSONALITY


def save_personality(key: str) -> Path:
    chosen = key if key in PERSONALITY_BY_KEY else DEFAULT_PERSONALITY
    path = personality_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps({"personality": chosen}, indent=2) + "\n").encode("utf-8")
    temp = path.with_name(path.name + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(payload)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(temp, path)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def current_personality() -> Personality:
    return PERSONALITY_BY_KEY.get(saved_personality(), PERSONALITY_BY_KEY[DEFAULT_PERSONALITY])


def build_stylesheet(p: Personality) -> str:
    """Build the full Qt stylesheet for ``p``."""
    title_color = p.text if p.is_light else "#ffffff"
    live_bg = "#e11d48" if p.is_light else "#f43f5e"
    live_hover = "#be123c" if p.is_light else "#fb7185"
    record_active_text = "#9f1239" if p.is_light else "#ffffff"
    toolbar_bg = "rgba(255, 255, 255, 230)" if p.is_light else "rgba(19, 24, 34, 232)"
    badge_bg = "rgba(255, 255, 255, 220)" if p.is_light else "rgba(11, 14, 20, 210)"
    r = p.radius
    r_small = max(5, r - 3)
    return f"""
QMainWindow, QDialog, QWidget {{ background: {p.bg}; color: {p.text}; font-family: "Inter", "Noto Sans", "DejaVu Sans"; font-size: 13px; }}
QLabel, QCheckBox, QSlider {{ background: transparent; }}
QScrollArea {{ background: transparent; border: none; }}
QFrame#panel {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: {r}px; }}
QFrame#topBar {{ background: {p.surface}; border: none; border-bottom: 1px solid {p.border}; }}
QFrame#iconRail {{ background: {p.surface}; border: none; border-right: 1px solid {p.border}; }}
QFrame#monitorCard {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: {r + 2}px; }}
QFrame#monitorToolbar {{ background: {toolbar_bg}; border: 1px solid {p.button_border}; border-radius: {r}px; }}
QFrame#bottomDock {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: {r}px; }}
QFrame#dockDivider {{ background: {p.border}; max-width: 1px; min-width: 1px; border: none; }}
QFrame#inspectorCard {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: {r + 2}px; }}
QLabel#title {{ color: {title_color}; font-size: 18px; font-weight: 700; letter-spacing: 0.2px; }}
QLabel#muted {{ color: {p.muted}; font-size: 12px; }}
QLabel#sectionEyebrow {{ color: {p.muted}; font-size: 10px; font-weight: 700; letter-spacing: 1px; }}
QLabel#programBadge {{ background: {badge_bg}; border: 1px solid {p.border}; border-radius: 6px; padding: 3px 8px; color: {title_color}; font-size: 11px; font-weight: 700; letter-spacing: 0.6px; }}
QLabel#accent {{ color: {p.accent}; font-weight: 700; }}
QLabel#statusChip {{ background: {p.input_bg}; border: 1px solid {p.border}; border-radius: 10px; padding: 3px 10px; color: {p.accent}; font-size: 11px; font-weight: 700; letter-spacing: 0.6px; }}
QLabel#hint {{ background: {p.hint_bg}; border: 1px solid {p.accent}; border-radius: {r_small}px; padding: 7px 10px; color: {p.text}; }}
QGroupBox {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: {r}px; margin-top: 12px; padding: 14px 12px 12px 12px; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; left: 12px; padding: 0 6px; color: {p.accent}; background: {p.bg}; }}
QCheckBox {{ spacing: 7px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1.5px solid {p.button_border}; background: {p.input_bg}; }}
QCheckBox::indicator:hover {{ border-color: {p.accent}; }}
QCheckBox::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; }}
QScrollBar:vertical {{ background: transparent; width: 7px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {p.button_border}; border-radius: 3px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: {p.accent}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical, QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; height: 0px; }}
QScrollBar:horizontal {{ background: transparent; height: 7px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {p.button_border}; border-radius: 3px; min-width: 28px; }}
QScrollBar::handle:horizontal:hover {{ background: {p.accent}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal, QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: none; width: 0px; }}
QPushButton {{ background: {p.button_bg}; border: 1px solid {p.button_border}; border-radius: {r_small}px; padding: 6px 12px; color: {p.text}; font-weight: 500; }}
QPushButton:hover {{ border-color: {p.accent}; }}
QPushButton:pressed {{ background: {p.button_pressed}; }}
QPushButton#primary {{ background: {p.accent}; color: {p.primary_text}; font-weight: 700; border: none; }}
QPushButton#primary:hover {{ background: {p.accent_alt}; }}
QPushButton#liveCta {{ background: {live_bg}; color: #ffffff; font-weight: 700; border: none; border-radius: {r_small}px; padding: 6px 14px; }}
QPushButton#liveCta:hover {{ background: {live_hover}; }}
QPushButton#recordBtn {{ background: {p.button_bg}; border: 1px solid {p.button_border}; border-radius: {r_small}px; padding: 6px 12px; color: {p.text}; font-weight: 600; }}
QPushButton#recordBtn:hover {{ border-color: {live_bg}; }}
QPushButton#recordBtn[active="true"] {{ background: {p.danger_bg}; border-color: {live_bg}; color: {record_active_text}; }}
QPushButton#vcamPill {{ background: {p.button_bg}; border: 1px solid {p.button_border}; border-radius: {r_small}px; padding: 6px 12px; color: {p.text}; font-weight: 600; }}
QPushButton#vcamPill:hover {{ border-color: {p.accent}; }}
QPushButton#vcamPill[active="true"] {{ background: {p.selected_bg}; border-color: {p.accent}; color: {p.accent}; }}
QPushButton#railBtn {{ background: transparent; border: 1px solid transparent; border-left: 3px solid transparent; border-radius: {r_small}px; padding: 6px; }}
QPushButton#railBtn:hover {{ background: {p.button_bg}; }}
QPushButton#railBtn:checked {{ background: {p.selected_bg}; border-left: 3px solid {p.accent}; }}
QPushButton#toolIconBtn {{ background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 5px 8px; color: {p.text}; font-size: 12px; }}
QPushButton#toolIconBtn:hover {{ background: {p.button_bg}; border-color: {p.button_border}; }}
QPushButton#toolIconBtn:checked {{ background: {p.selected_bg}; border-color: {p.accent}; color: {p.accent}; }}
QPushButton#mixerMuteBtn {{ background: transparent; border: 1px solid transparent; border-radius: 5px; padding: 2px 4px; }}
QPushButton#mixerMuteBtn:hover {{ background: {p.button_bg}; }}
QPushButton#mixerMuteBtn:checked {{ background: {p.danger_bg}; border-color: {p.danger_border}; }}
QPushButton#preset {{ text-align: left; padding: 6px 10px; font-weight: 600; background: {p.input_bg}; border: 1px solid {p.border}; border-radius: {r_small + 1}px; }}
QPushButton#preset:hover {{ border-color: {p.accent}; }}
QPushButton#preset:checked {{ border: 1.5px solid {p.accent}; color: {p.accent}; background: {p.selected_bg}; }}
QPushButton#addSceneCard {{ background: transparent; border: 1.5px dashed {p.button_border}; border-radius: {r_small + 1}px; color: {p.muted}; font-size: 18px; font-weight: 500; padding: 4px; }}
QPushButton#addSceneCard:hover {{ border-color: {p.accent}; color: {p.accent}; background: {p.hint_bg}; }}
QPushButton#slotAdd {{ background: transparent; border: 2px solid transparent; border-radius: {r}px; color: {p.accent}; font-size: 30px; font-weight: 300; }}
QPushButton#slotAdd:hover {{ border: 2px dashed {p.accent}; background: {p.hint_bg}; }}
QPushButton#danger {{ background: {p.danger_bg}; border-color: {p.danger_border}; color: {p.text}; }}
QListWidget {{ background: {p.input_bg}; border: 1px solid {p.border}; border-radius: {r_small}px; }}
QListWidget::item {{ padding: 6px; border-radius: 5px; }}
QListWidget::item:selected {{ background: {p.selected_bg}; color: {p.accent}; }}
QListWidget#effectGrid::item {{ padding: 0px; margin: 2px; border: 2px solid transparent; border-radius: 8px; color: {p.muted}; }}
QListWidget#effectGrid::item:selected {{ border: 2px solid {p.accent}; background: {p.selected_bg}; color: {p.accent}; }}
QListWidget#effectGrid::item:hover {{ background: {p.button_bg}; }}
QTabWidget#inspectorTabs::pane {{ border: none; background: transparent; margin-top: 6px; }}
QTabWidget#inspectorTabs > QTabBar {{ background: {p.input_bg}; border: 1px solid {p.border}; border-radius: {r_small + 1}px; padding: 3px; }}
QTabWidget#inspectorTabs > QTabBar::tab {{ background: transparent; border: none; border-radius: {max(4, r_small - 1)}px; padding: 5px 6px; color: {p.muted}; font-size: 11px; font-weight: 600; margin: 1px; }}
QTabWidget#inspectorTabs > QTabBar::tab:hover {{ color: {p.text}; }}
QTabWidget#inspectorTabs > QTabBar::tab:selected {{ background: {p.selected_bg}; color: {p.accent}; }}
QTabWidget#inspectorSubTabs::pane {{ border: none; background: transparent; margin-top: 4px; }}
QTabWidget#inspectorSubTabs > QTabBar {{ background: transparent; border: none; border-bottom: 1px solid {p.border}; }}
QTabWidget#inspectorSubTabs > QTabBar::tab {{ background: transparent; border: none; border-bottom: 2px solid transparent; padding: 5px 14px; color: {p.muted}; font-weight: 600; }}
QTabWidget#inspectorSubTabs > QTabBar::tab:hover {{ color: {p.text}; }}
QTabWidget#inspectorSubTabs > QTabBar::tab:selected {{ color: {p.accent}; border-bottom: 2px solid {p.accent}; background: transparent; }}
QTabWidget::pane {{ border: 1px solid {p.border}; border-radius: {r_small + 1}px; }}
QTabBar::tab {{ background: {p.surface}; padding: 6px 12px; border: 1px solid {p.border}; color: {p.muted}; font-weight: 500; }}
QTabBar::tab:selected {{ color: {p.accent}; background: {p.selected_bg}; }}
QSlider::groove:horizontal {{ height: 4px; background: {p.border}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ height: 4px; background: {p.accent}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; background: {p.accent}; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ background: {p.input_bg}; border: 1px solid {p.button_border}; border-radius: {max(4, r_small - 1)}px; padding: 5px 7px; color: {p.text}; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {p.accent}; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QTableWidget {{ background: {p.input_bg}; border: 1px solid {p.border}; border-radius: {r_small}px; gridline-color: {p.border}; }}
QHeaderView::section {{ background: {p.surface}; color: {p.muted}; border: none; border-bottom: 1px solid {p.border}; padding: 5px 8px; font-weight: 600; }}
QProgressBar {{ background: {p.input_bg}; border: 1px solid {p.border}; border-radius: 4px; }}
QProgressBar::chunk {{ background: {p.accent}; border-radius: 3px; }}
QStatusBar {{ background: {p.surface}; border-top: 1px solid {p.border}; color: {p.muted}; font-size: 12px; }}
QFrame#settingsSidebar {{ background: {p.surface}; border: none; border-right: 1px solid {p.border}; }}
QLabel#settingsBrand {{ color: {title_color}; font-size: 16px; font-weight: 700; padding: 2px 6px; }}
QLabel#settingsSection {{ color: {p.muted}; font-size: 10px; font-weight: 700; letter-spacing: 1px; padding: 10px 8px 3px 8px; }}
QPushButton#settingsNavBtn {{ background: transparent; border: 1px solid transparent; border-left: 3px solid transparent; border-radius: {r_small}px; padding: 7px 10px; text-align: left; font-weight: 500; color: {p.text}; }}
QPushButton#settingsNavBtn:hover {{ background: {p.button_bg}; border-color: {p.border}; }}
QPushButton#settingsNavBtn:checked {{ background: {p.selected_bg}; border-color: {p.border}; border-left: 3px solid {p.accent}; color: {p.accent}; font-weight: 700; }}
QFrame#settingsHeader {{ background: {p.surface}; border: none; border-bottom: 1px solid {p.border}; }}
QLabel#settingsPageTitle {{ color: {title_color}; font-size: 18px; font-weight: 700; }}
QLabel#settingsPageSub {{ color: {p.muted}; font-size: 12px; }}
QFrame#personalityPreview {{ background: {p.surface}; border: 1px solid {p.accent}; border-radius: {r}px; }}
QLabel#personalityTitle {{ color: {title_color}; font-size: 16px; font-weight: 700; }}
QFrame#streamPlatformBar {{ background: {p.input_bg}; border: 1px solid {p.border}; border-radius: {r_small + 1}px; }}
QPushButton#platformPill {{ background: {p.surface}; border: 1px solid {p.button_border}; border-radius: 13px; padding: 3px 9px 3px 6px; color: {p.muted}; font-size: 11px; font-weight: 600; }}
QPushButton#platformPill:hover {{ border-color: {p.accent}; color: {p.text}; }}
QPushButton#platformPill[armed="true"] {{ background: {p.selected_bg}; border: 1.5px solid {p.accent}; color: {p.text}; }}
QPushButton#platformPill[liveState="live"] {{ background: {p.selected_bg}; border: 1.5px solid #22c55e; color: {p.text}; }}
QPushButton#platformPill[liveState="connecting"], QPushButton#platformPill[liveState="waiting"] {{ background: {p.selected_bg}; border: 1.5px solid #f59e0b; color: {p.text}; }}
QPushButton#platformPill[liveState="failed"] {{ background: {p.danger_bg}; border: 1.5px solid #f43f5e; color: {p.text}; }}
QFrame#platformCard {{ background: {p.input_bg}; border: 1px solid {p.border}; border-radius: {r_small + 2}px; }}
QFrame#platformCard[armed="true"] {{ border: 1.5px solid {p.accent}; }}
QLabel#platformStatusChip {{ background: {p.button_bg}; border: 1px solid {p.border}; border-radius: 8px; padding: 1px 6px; color: {p.muted}; font-size: 10px; font-weight: 700; letter-spacing: 0.4px; }}
QLabel#platformStatusChip[state="ready"] {{ background: {p.selected_bg}; border-color: {p.accent}; color: {p.accent}; }}
QLabel#platformStatusChip[state="live"] {{ background: rgba(34, 197, 94, 0.16); border-color: #22c55e; color: #22c55e; }}
QLabel#platformStatusChip[state="connecting"], QLabel#platformStatusChip[state="waiting"] {{ background: rgba(245, 158, 11, 0.16); border-color: #f59e0b; color: #f59e0b; }}
QLabel#platformStatusChip[state="failed"] {{ background: {p.danger_bg}; border-color: #f43f5e; color: {record_active_text}; }}
QPushButton#widgetGalleryCard {{ background: {p.input_bg}; border: 1px solid {p.border}; border-radius: {r_small + 2}px; padding: 7px 8px; text-align: left; color: {p.text}; font-weight: 600; }}
QPushButton#widgetGalleryCard:hover {{ border-color: {p.accent}; background: {p.selected_bg}; }}
QPushButton#widgetActionBtn {{ background: {p.button_bg}; border: 1px solid {p.button_border}; border-radius: {r_small}px; padding: 4px 8px; font-weight: 700; font-size: 11px; color: {p.text}; }}
QPushButton#widgetActionBtn:hover {{ border-color: {p.accent}; color: {p.accent}; }}
"""


def overlay_stylesheet(p: Personality) -> str:
    """Compact stylesheet for the floating always-on-top panel."""
    return (
        f"QWidget {{ background: {p.surface}; color: {p.text}; }}"
        f"QPushButton {{ background: {p.button_bg}; border: 1px solid {p.button_border};"
        f" border-radius: 6px; padding: 4px 8px; color: {p.text}; }}"
        f"QPushButton:checked {{ background: {p.accent}; color: {p.primary_text}; font-weight: 700; }}"
    )


STYLE = build_stylesheet(PERSONALITY_BY_KEY[DEFAULT_PERSONALITY])
