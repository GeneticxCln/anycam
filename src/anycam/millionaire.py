"""'Who Wants to Be a Millionaire' Live TV Game Show engine and broadcast overlay widget.

Provides a 60-question tiered built-in trivia bank, custom JSON question pack
I/O, the complete 15-tier game state machine (with Q5/Q10 safety nets, 50:50,
Ask the Audience poll, and 30 s Phone a Friend countdown), and a 24 fps
transparent RGBA TV broadcast widget (``MillionaireWidget``, ``kind='millionaire'``).
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import random
import threading
import time
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from . import overlay

PRIZE_TIERS: tuple[int, ...] = (
    100, 200, 300, 500, 1_000,
    2_000, 4_000, 8_000, 16_000, 32_000,
    64_000, 125_000, 250_000, 500_000, 1_000_000,
)
SAFETY_INDICES: frozenset[int] = frozenset({4, 9, 14})
LETTERS: tuple[str, ...] = ("A", "B", "C", "D")
DIFFICULTIES: tuple[str, ...] = ("easy", "medium", "hard")
CURRENCIES: tuple[str, ...] = ("$", "€", "£", "pts")


def format_prize(amount: int, currency: str = "$") -> str:
    val = f"{max(0, int(amount)):,}"
    if currency == "pts":
        return f"{val} pts"
    return f"{currency}{val}"


@dataclass(frozen=True)
class QuizQuestion:
    question: str
    choices: tuple[str, str, str, str]
    correct: int                     # 0=A, 1=B, 2=C, 3=D
    difficulty: str = "easy"         # easy | medium | hard
    category: str = "General"

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "choices": list(self.choices),
            "correct": int(self.correct),
            "difficulty": self.difficulty,
            "category": self.category,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "QuizQuestion":
        if not isinstance(data, dict):
            raise ValueError("question entry must be an object")
        q = str(data.get("question") or "").strip()
        raw_choices = data.get("choices")
        if not q or not isinstance(raw_choices, (list, tuple)) or len(raw_choices) != 4:
            raise ValueError("question requires text and 4 choices")
        choices = tuple(str(c or "").strip() or f"Option {i + 1}" for i, c in enumerate(raw_choices))
        correct = max(0, min(3, int(data.get("correct", 0))))
        diff = str(data.get("difficulty") or "easy").strip().lower()
        if diff not in DIFFICULTIES:
            diff = "easy"
        cat = str(data.get("category") or "General").strip()[:32] or "General"
        return cls(question=q, choices=choices, correct=correct, difficulty=diff, category=cat)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 60 Curated Fact-Checked Tiered Questions (20 Easy, 20 Medium, 20 Hard)
# ---------------------------------------------------------------------------

BUILTIN_QUESTIONS: tuple[QuizQuestion, ...] = (
    # ---- EASY (Q1–Q5) ------------------------------------------------------
    QuizQuestion("Which planet is known as the Red Planet?", ("Venus", "Mars", "Jupiter", "Saturn"), 1, "easy", "Science"),
    QuizQuestion("How many continents are there on Earth?", ("5", "6", "7", "8"), 2, "easy", "Geography"),
    QuizQuestion("What is the capital city of Japan?", ("Kyoto", "Seoul", "Tokyo", "Osaka"), 2, "easy", "Geography"),
    QuizQuestion("Which ocean is the largest on Earth?", ("Atlantic", "Indian", "Arctic", "Pacific"), 3, "easy", "Geography"),
    QuizQuestion("What gas do plants primarily absorb from the atmosphere?", ("Oxygen", "Carbon dioxide", "Nitrogen", "Helium"), 1, "easy", "Science"),
    QuizQuestion("How many colors are in a traditional rainbow?", ("5", "6", "7", "9"), 2, "easy", "General"),
    QuizQuestion("Which animal is known as the fastest land mammal?", ("Lion", "Cheetah", "Gazelle", "Horse"), 1, "easy", "Nature"),
    QuizQuestion("What is the chemical symbol for water?", ("CO2", "O2", "H2O", "NaCl"), 2, "easy", "Science"),
    QuizQuestion("Which instrument has 88 keys?", ("Guitar", "Violin", "Piano", "Trumpet"), 2, "easy", "Music"),
    QuizQuestion("In which country would you find the Eiffel Tower?", ("Italy", "Spain", "France", "Germany"), 2, "easy", "Geography"),
    QuizQuestion("How many sides does a hexagon have?", ("5", "6", "7", "8"), 1, "easy", "Math"),
    QuizQuestion("Who painted the Mona Lisa?", ("Michelangelo", "Leonardo da Vinci", "Picasso", "Van Gogh"), 1, "easy", "Art"),
    QuizQuestion("Which fruit is traditionally associated with Isaac Newton?", ("Orange", "Pear", "Apple", "Banana"), 2, "easy", "History"),
    QuizQuestion("What is the boiling point of water at sea level in Celsius?", ("90 °C", "100 °C", "110 °C", "212 °C"), 1, "easy", "Science"),
    QuizQuestion("Which superhero is also known as Bruce Wayne?", ("Superman", "Spider-Man", "Batman", "Iron Man"), 2, "easy", "Pop Culture"),
    QuizQuestion("What is the largest mammal in the world?", ("African Elephant", "Blue Whale", "Giraffe", "Hippopotamus"), 1, "easy", "Nature"),
    QuizQuestion("Which programming language is named after a comedy troupe?", ("Java", "Python", "Ruby", "Rust"), 1, "easy", "Tech"),
    QuizQuestion("How many players are on a standard soccer team on the pitch?", ("9", "10", "11", "12"), 2, "easy", "Sports"),
    QuizQuestion("What is the hardest natural substance on Earth?", ("Quartz", "Steel", "Diamond", "Titanium"), 2, "easy", "Science"),
    QuizQuestion("Which holiday is celebrated on October 31?", ("Thanksgiving", "Halloween", "New Year's Eve", "Easter"), 1, "easy", "General"),

    # ---- MEDIUM (Q6–Q10) ---------------------------------------------------
    QuizQuestion("What is the chemical symbol for gold?", ("Gd", "Ag", "Au", "Go"), 2, "medium", "Science"),
    QuizQuestion("In what year did the Apollo 11 Moon landing take place?", ("1965", "1969", "1972", "1975"), 1, "medium", "History"),
    QuizQuestion("Which planet in our solar system has the most prominent ring system?", ("Neptune", "Uranus", "Jupiter", "Saturn"), 3, "medium", "Science"),
    QuizQuestion("Who wrote the novel '1984'?", ("Aldous Huxley", "George Orwell", "Ray Bradbury", "H. G. Wells"), 1, "medium", "Literature"),
    QuizQuestion("What is the smallest country in the world by land area?", ("Monaco", "San Marino", "Vatican City", "Liechtenstein"), 2, "medium", "Geography"),
    QuizQuestion("Which metal is liquid at standard room temperature?", ("Gallium", "Mercury", "Lead", "Zinc"), 1, "medium", "Science"),
    QuizQuestion("In computing, what does 'HTTP' stand for?", ("HyperText Transfer Protocol", "High Transmission Text Path", "Host Terminal Transfer Port", "Hyperlink Tool Transport Process"), 0, "medium", "Tech"),
    QuizQuestion("Which river flows through Cairo?", ("Tigris", "Amazon", "Danube", "Nile"), 3, "medium", "Geography"),
    QuizQuestion("How many bones are in the adult human body?", ("186", "206", "226", "248"), 1, "medium", "Science"),
    QuizQuestion("Who composed the 'Four Seasons'?", ("Mozart", "Beethoven", "Antonio Vivaldi", "Chopin"), 2, "medium", "Music"),
    QuizQuestion("Which movie won the first Academy Award for Best Animated Feature?", ("Toy Story", "Shrek", "Monsters, Inc.", "Spirited Away"), 1, "medium", "Movies"),
    QuizQuestion("What is the capital city of Australia?", ("Sydney", "Melbourne", "Canberra", "Brisbane"), 2, "medium", "Geography"),
    QuizQuestion("Which Greek god is the ruler of the sea?", ("Zeus", "Hades", "Apollo", "Poseidon"), 3, "medium", "Mythology"),
    QuizQuestion("What does a barometer measure?", ("Wind speed", "Humidity", "Atmospheric pressure", "Rainfall"), 2, "medium", "Science"),
    QuizQuestion("Which open-source OS kernel was first released by Linus Torvalds in 1991?", ("BSD", "Linux", "Solaris", "Minix"), 1, "medium", "Tech"),
    QuizQuestion("Which desert is the largest hot desert in the world?", ("Gobi", "Kalahari", "Sahara", "Arabian"), 2, "medium", "Geography"),
    QuizQuestion("Which blood type is known as the universal red-cell donor?", ("AB+", "O-", "A+", "B-"), 1, "medium", "Science"),
    QuizQuestion("What is the currency of Switzerland?", ("Euro", "Swiss Franc", "Krone", "Pound"), 1, "medium", "General"),
    QuizQuestion("Which element has atomic number 6?", ("Nitrogen", "Oxygen", "Carbon", "Silicon"), 2, "medium", "Science"),
    QuizQuestion("In chess, which piece can only move diagonally?", ("Rook", "Knight", "Bishop", "Queen"), 2, "medium", "Games"),

    # ---- HARD (Q11–Q15) ----------------------------------------------------
    QuizQuestion("Which mathematician is credited with writing the first algorithm for a machine?", ("Alan Turing", "Ada Lovelace", "Grace Hopper", "Kurt Gödel"), 1, "hard", "Tech"),
    QuizQuestion("What is the rarest naturally occurring stable element in Earth's crust?", ("Astatine", "Francium", "Rhodium", "Tellurium"), 2, "hard", "Science"),
    QuizQuestion("Which treaty ended the Thirty Years' War in 1648?", ("Treaty of Versailles", "Peace of Westphalia", "Treaty of Utrecht", "Congress of Vienna"), 1, "hard", "History"),
    QuizQuestion("What is the only planet in our solar system that rotates clockwise on its axis (retrograde) aside from Uranus's tilt?", ("Mercury", "Mars", "Venus", "Neptune"), 2, "hard", "Science"),
    QuizQuestion("In which year was the World Wide Web proposal first published by Tim Berners-Lee?", ("1985", "1989", "1993", "1995"), 1, "hard", "Tech"),
    QuizQuestion("Which African country has the highest peak on the continent, Mount Kilimanjaro?", ("Kenya", "Ethiopia", "Tanzania", "Uganda"), 2, "hard", "Geography"),
    QuizQuestion("What is the SI unit of electrical capacitance?", ("Henry", "Weber", "Farad", "Tesla"), 2, "hard", "Science"),
    QuizQuestion("Which Shakespeare play features the characters Rosencrantz and Guildenstern?", ("Macbeth", "Othello", "King Lear", "Hamlet"), 3, "hard", "Literature"),
    QuizQuestion("What is the name of the deepest known point in Earth's oceans?", ("Tonga Trench", "Challenger Deep", "Java Trench", "Puerto Rico Trench"), 1, "hard", "Geography"),
    QuizQuestion("Which scientist discovered penicillin in 1928?", ("Louis Pasteur", "Alexander Fleming", "Robert Koch", "Joseph Lister"), 1, "hard", "Science"),
    QuizQuestion("How many time zones does mainland China officially observe?", ("1", "3", "5", "6"), 0, "hard", "Geography"),
    QuizQuestion("Which architectural style is Notre-Dame de Paris primarily built in?", ("Baroque", "Romanesque", "French Gothic", "Neoclassical"), 2, "hard", "Art"),
    QuizQuestion("What is the approximate speed of light in vacuum in km/s?", ("150,000 km/s", "299,792 km/s", "343,000 km/s", "1,080,000 km/s"), 1, "hard", "Science"),
    QuizQuestion("Which Nobel Prize category was added last, first awarded in 1969?", ("Peace", "Literature", "Economic Sciences", "Physiology or Medicine"), 2, "hard", "History"),
    QuizQuestion("Which composer wrote the 'Moonlight Sonata' (Piano Sonata No. 14)?", ("Franz Schubert", "Ludwig van Beethoven", "Johannes Brahms", "Robert Schumann"), 1, "hard", "Music"),
    QuizQuestion("What is the smallest bone in the human body?", ("Incus", "Malleus", "Stapes", "Hyoid"), 2, "hard", "Science"),
    QuizQuestion("Which sea has no coastline and is bounded purely by ocean currents?", ("Caspian Sea", "Sargasso Sea", "Aral Sea", "Bering Sea"), 1, "hard", "Geography"),
    QuizQuestion("In computer science, what is the worst-case time complexity of Merge Sort?", ("O(n)", "O(n log n)", "O(n^2)", "O(log n)"), 1, "hard", "Tech"),
    QuizQuestion("Which ancient library was famously located in Ptolemaic Egypt?", ("Library of Pergamum", "Library of Celsus", "Library of Alexandria", "House of Wisdom"), 2, "hard", "History"),
    QuizQuestion("Which element's name comes from the Greek word for 'stranger'?", ("Argon", "Neon", "Krypton", "Xenon"), 3, "hard", "Science"),
)


def load_question_pack(path: str | Path) -> list[QuizQuestion]:
    raw = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    items = raw.get("questions", raw) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError("question pack must contain a JSON list of questions")
    out: list[QuizQuestion] = []
    for entry in items:
        try:
            out.append(QuizQuestion.from_dict(entry))
        except (ValueError, TypeError):
            continue
    if not out:
        raise ValueError("no valid questions found in pack")
    return out


def save_question_pack(path: str | Path, questions: list[QuizQuestion]) -> Path:
    dest = Path(path).expanduser()
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {"questions": [q.to_dict() for q in questions]}
    dest.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return dest


# ---------------------------------------------------------------------------
# Game State Machine
# ---------------------------------------------------------------------------

class MillionaireGame:
    """Thread-safe 15-tier 'Who Wants to Be a Millionaire' game controller."""

    def __init__(self, questions: list[QuizQuestion] | None = None, *, currency: str = "$") -> None:
        self._lock = threading.RLock()
        self._bank: list[QuizQuestion] = list(questions) if questions else list(BUILTIN_QUESTIONS)
        self.currency = currency if currency in CURRENCIES else "$"
        self.show_ladder = True
        self.deck: list[QuizQuestion] = []
        self.index: int = 0
        self.phase: str = "idle"          # idle | question | locked | correct | wrong | won | walked
        self.locked_choice: int | None = None
        self.eliminated: set[int] = set()
        self.lifeline_5050: bool = True
        self.lifeline_audience: bool = True
        self.lifeline_phone: bool = True
        self.audience_poll: list[int] | None = None
        self.audience_shown_at: float = 0.0
        self.phone_started_at: float = 0.0
        self.phone_duration_s: float = 30.0
        self.winnings: int = 0
        self.phase_changed_at: float = time.monotonic()

    @property
    def bank(self) -> list[QuizQuestion]:
        with self._lock:
            return list(self._bank)

    def set_bank(self, questions: list[QuizQuestion]) -> None:
        with self._lock:
            self._bank = list(questions) if questions else list(BUILTIN_QUESTIONS)

    @property
    def current_question(self) -> QuizQuestion | None:
        with self._lock:
            if 0 <= self.index < len(self.deck):
                return self.deck[self.index]
            return None

    def safety_net_winnings(self) -> int:
        with self._lock:
            if self.index >= 10:
                return PRIZE_TIERS[9]   # $32,000
            if self.index >= 5:
                return PRIZE_TIERS[4]   # $1,000
            return 0

    def start_game(self, *, seed: int | None = None) -> None:
        with self._lock:
            rng = random.Random(seed)
            easy = [q for q in self._bank if q.difficulty == "easy"]
            med = [q for q in self._bank if q.difficulty == "medium"]
            hard = [q for q in self._bank if q.difficulty == "hard"]
            rng.shuffle(easy)
            rng.shuffle(med)
            rng.shuffle(hard)
            deck: list[QuizQuestion] = []
            deck.extend(easy[:5])
            deck.extend(med[:5])
            deck.extend(hard[:5])
            # If a custom pack has fewer than 15 tiered items, fill from remaining questions
            used = set(deck)
            leftovers = [q for q in self._bank if q not in used]
            rng.shuffle(leftovers)
            while len(deck) < 15 and leftovers:
                deck.append(leftovers.pop(0))
            if not deck:
                deck = list(BUILTIN_QUESTIONS[:15])
            self.deck = deck[:15]
            self.index = 0
            self.phase = "question"
            self.locked_choice = None
            self.eliminated = set()
            self.lifeline_5050 = True
            self.lifeline_audience = True
            self.lifeline_phone = True
            self.audience_poll = None
            self.audience_shown_at = 0.0
            self.phone_started_at = 0.0
            self.winnings = 0
            self.phase_changed_at = time.monotonic()

    def select_answer(self, choice_idx: int) -> bool:
        with self._lock:
            if self.phase not in ("question", "locked"):
                return False
            idx = int(choice_idx)
            if idx not in (0, 1, 2, 3) or idx in self.eliminated:
                return False
            self.locked_choice = idx
            self.phase = "locked"
            self.phase_changed_at = time.monotonic()
            return True

    def reveal_answer(self) -> str:
        with self._lock:
            q = self.current_question
            if q is None or self.phase != "locked" or self.locked_choice is None:
                return ""
            self.phone_started_at = 0.0
            self.phase_changed_at = time.monotonic()
            if self.locked_choice == q.correct:
                prize = PRIZE_TIERS[min(self.index, len(PRIZE_TIERS) - 1)]
                self.winnings = prize
                if self.index >= len(self.deck) - 1:
                    self.phase = "won"
                    return "won"
                self.phase = "correct"
                return "correct"
            self.winnings = self.safety_net_winnings()
            self.phase = "wrong"
            return "wrong"

    def next_question(self) -> bool:
        with self._lock:
            if self.phase != "correct":
                return False
            if self.index + 1 >= len(self.deck):
                self.phase = "won"
                self.phase_changed_at = time.monotonic()
                return False
            self.index += 1
            self.phase = "question"
            self.locked_choice = None
            self.eliminated = set()
            self.audience_poll = None
            self.audience_shown_at = 0.0
            self.phone_started_at = 0.0
            self.phase_changed_at = time.monotonic()
            return True

    def walk_away(self) -> int:
        with self._lock:
            if self.phase not in ("question", "locked", "correct"):
                return self.winnings
            if self.phase in ("question", "locked"):
                self.winnings = PRIZE_TIERS[self.index - 1] if self.index > 0 else 0
            self.phase = "walked"
            self.phone_started_at = 0.0
            self.phase_changed_at = time.monotonic()
            return self.winnings

    def use_5050(self, *, seed: int | None = None) -> tuple[int, int] | None:
        with self._lock:
            q = self.current_question
            if q is None or not self.lifeline_5050 or self.phase not in ("question", "locked"):
                return None
            rng = random.Random(seed)
            wrongs = [i for i in range(4) if i != q.correct]
            removed = tuple(sorted(rng.sample(wrongs, 2)))
            self.eliminated.update(removed)
            if self.locked_choice in self.eliminated:
                self.locked_choice = None
                self.phase = "question"
            self.lifeline_5050 = False
            return removed

    def use_audience(self, *, seed: int | None = None) -> list[int] | None:
        with self._lock:
            q = self.current_question
            if q is None or not self.lifeline_audience or self.phase not in ("question", "locked"):
                return None
            rng = random.Random(seed)
            active = [i for i in range(4) if i not in self.eliminated]
            # Realistic TV audience accuracy: ~72% easy, ~56% medium, ~40% hard
            base_acc = {"easy": (62, 82), "medium": (44, 66), "hard": (30, 52)}.get(q.difficulty, (50, 70))
            correct_pct = rng.randint(*base_acc)
            rem = 100 - correct_pct
            others = [i for i in active if i != q.correct]
            poll = [0, 0, 0, 0]
            poll[q.correct] = correct_pct
            if others:
                weights = [rng.uniform(0.3, 1.5) for _ in others]
                total_w = sum(weights)
                assigned = 0
                for idx_pos, choice_i in enumerate(others):
                    if idx_pos == len(others) - 1:
                        poll[choice_i] = max(0, rem - assigned)
                    else:
                        share = int(round(rem * (weights[idx_pos] / total_w)))
                        share = min(share, rem - assigned)
                        poll[choice_i] = share
                        assigned += share
            self.audience_poll = poll
            self.audience_shown_at = time.monotonic()
            self.lifeline_audience = False
            return list(poll)

    def use_phone(self, *, duration_s: float = 30.0) -> bool:
        with self._lock:
            if not self.lifeline_phone or self.phase not in ("question", "locked"):
                return False
            self.lifeline_phone = False
            self.phone_duration_s = max(5.0, float(duration_s))
            self.phone_started_at = time.monotonic()
            return True

    def phone_remaining(self, now: float | None = None) -> float:
        with self._lock:
            if self.phone_started_at <= 0.0:
                return 0.0
            t = time.monotonic() if now is None else float(now)
            return max(0.0, self.phone_duration_s - (t - self.phone_started_at))

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            q = self.current_question
            return {
                "phase": self.phase,
                "index": self.index,
                "total": len(self.deck) or 15,
                "question": q.question if q is not None else "",
                "choices": list(q.choices) if q is not None else ["", "", "", ""],
                "correct": q.correct if q is not None else 0,
                "category": q.category if q is not None else "",
                "locked_choice": self.locked_choice,
                "eliminated": sorted(self.eliminated),
                "lifeline_5050": self.lifeline_5050,
                "lifeline_audience": self.lifeline_audience,
                "lifeline_phone": self.lifeline_phone,
                "audience_poll": list(self.audience_poll) if self.audience_poll else None,
                "audience_shown_at": self.audience_shown_at,
                "phone_started_at": self.phone_started_at,
                "phone_duration_s": self.phone_duration_s,
                "winnings": self.winnings,
                "currency": self.currency,
                "show_ladder": self.show_ladder,
                "phase_changed_at": self.phase_changed_at,
            }


# ---------------------------------------------------------------------------
# TV Broadcast RGBA Renderer (MillionaireWidget, kind="millionaire")
# ---------------------------------------------------------------------------

def _draw_hex_box(
    draw: ImageDraw.ImageDraw,
    x0: int, y0: int, x1: int, y1: int,
    fill: tuple[int, int, int, int],
    outline: tuple[int, int, int, int],
    *,
    border_w: int = 3,
    chamfer: int | None = None,
) -> None:
    h = max(4, y1 - y0)
    c = min((x1 - x0) // 6, max(10, h // 2)) if chamfer is None else chamfer
    mid_y = (y0 + y1) // 2
    pts = [
        (x0 + c, y0),
        (x1 - c, y0),
        (x1, mid_y),
        (x1 - c, y1),
        (x0 + c, y1),
        (x0, mid_y),
    ]
    draw.polygon(pts, fill=fill)
    draw.polygon(pts, outline=outline, width=max(1, border_w))


def _ellipsize_to_width(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    limit = max(24, int(max_w))
    bb = draw.textbbox((0, 0), text, font=font)
    if (bb[2] - bb[0]) <= limit:
        return text
    trimmed = text
    while len(trimmed) > 3:
        trimmed = trimmed[:-1].rstrip()
        cand = trimmed + "…"
        bb = draw.textbbox((0, 0), cand, font=font)
        if (bb[2] - bb[0]) <= limit:
            return cand
    return trimmed + "…"


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_w: int, max_lines: int = 2) -> list[str]:
    words = (text or "").split()
    if not words:
        return []
    limit = max(32, int(max_w))
    lines: list[str] = []
    cur = words[0]
    idx = 1
    while idx < len(words):
        word = words[idx]
        cand = f"{cur} {word}"
        bb = draw.textbbox((0, 0), cand, font=font)
        if (bb[2] - bb[0]) <= limit:
            cur = cand
            idx += 1
        elif len(lines) < max_lines - 1:
            lines.append(_ellipsize_to_width(draw, cur, font, limit))
            cur = word
            idx += 1
        else:
            # Remaining words would overflow the final line -> ellipsize the rest cleanly
            rest = " ".join([cur, *words[idx:]])
            lines.append(_ellipsize_to_width(draw, rest, font, limit))
            return lines[:max_lines]
    if cur:
        lines.append(_ellipsize_to_width(draw, cur, font, limit))
    return lines[:max_lines]


def _fit_single_line(
    draw: ImageDraw.ImageDraw,
    text: str,
    base_px: int,
    max_w: int,
    *,
    min_px: int = 10,
) -> tuple[Any, str, tuple[int, int, int, int]]:
    limit = max(32, int(max_w))
    font = overlay._load_font(base_px)
    bb = draw.textbbox((0, 0), text, font=font)
    tw = max(1, bb[2] - bb[0])
    if tw <= limit:
        return font, text, bb
    shrunk = max(min_px, int(round(base_px * (limit / float(tw)))))
    font = overlay._load_font(shrunk)
    bb = draw.textbbox((0, 0), text, font=font)
    if (bb[2] - bb[0]) <= limit:
        return font, text, bb
    fitted = _ellipsize_to_width(draw, text, font, limit)
    bb = draw.textbbox((0, 0), fitted, font=font)
    return font, fitted, bb


def _fit_wrapped_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    base_px: int,
    max_w: int,
    *,
    max_lines: int = 2,
    min_px: int = 11,
) -> tuple[Any, list[str], int]:
    """Choose the largest font in ``[min_px, base_px]`` where ``text`` wraps without truncation."""
    limit = max(48, int(max_w))
    px = max(min_px, int(base_px))
    while px > min_px:
        font = overlay._load_font(px)
        lines = _wrap_text(draw, text, font, limit, max_lines=max_lines)
        if not any(ln.endswith("…") for ln in lines):
            return font, lines, px
        px = max(min_px, px - 2)
    font = overlay._load_font(min_px)
    return font, _wrap_text(draw, text, font, limit, max_lines=max_lines), min_px


class MillionaireWidget:
    """24 fps TV-grade transparent RGBA 'Who Wants to Be a Millionaire' canvas overlay."""

    label = "Who Wants to Be a Millionaire"

    def __init__(
        self,
        width: int,
        height: int,
        data: dict[str, Any] | None = None,
        color: str = "#ffffff",
        background: str = "#00000000",
    ) -> None:
        self._lock = threading.Lock()
        self.width = max(320, int(width))
        self.height = max(180, int(height))
        self._state: dict[str, Any] = MillionaireGame().snapshot()
        self._state_version = 1
        self._cached_frame: tuple[int, np.ndarray] | None = None
        if data:
            self._state.update(data)

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            if data:
                self._state.update(data)
                self._state_version += 1
                self._cached_frame = None

    def set_game_state(self, state: dict[str, Any]) -> None:
        with self._lock:
            self._state = dict(state)
            self._state_version += 1
            self._cached_frame = None

    def _is_animating(self, st: dict[str, Any], now: float) -> bool:
        phase = st.get("phase", "idle")
        if phase in ("locked", "correct", "won"):
            return True
        if st.get("audience_poll") and phase in ("question", "locked"):
            shown_at = float(st.get("audience_shown_at", 0.0) or 0.0)
            if (now - shown_at) < 0.85:
                return True
        phone_start = float(st.get("phone_started_at", 0.0) or 0.0)
        phone_dur = float(st.get("phone_duration_s", 30.0) or 30.0)
        if phone_start > 0.0 and phase in ("question", "locked"):
            if (now - phone_start) <= phone_dur + 2.8:
                return True
        return False

    def frame(self, t: float) -> np.ndarray:
        now = time.monotonic()
        with self._lock:
            st = dict(self._state)
            ver = self._state_version
            cached = self._cached_frame
        animating = self._is_animating(st, now)
        if not animating and cached is not None and cached[0] == ver:
            return cached[1]

        w, h = self.width, self.height
        portrait = h > w
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        if portrait:
            self._render_portrait(draw, w, h, st, now)
        else:
            self._render_landscape(draw, w, h, st, now)

        out = np.ascontiguousarray(np.asarray(img, dtype=np.uint8))
        if not animating:
            with self._lock:
                if self._state_version == ver:
                    self._cached_frame = (ver, out)
        return out

    def _render_portrait(
        self, draw: ImageDraw.ImageDraw, w: int, h: int, st: dict[str, Any], now: float
    ) -> None:
        """Responsive 9:16 vertical layout (Shorts/TikTok/Reels) with zero text overflow."""
        phase = st.get("phase", "idle")
        currency = st.get("currency", "$")
        show_ladder = bool(st.get("show_ladder", True))
        index = int(st.get("index", 0))
        bw = max(2, min(w, h) // 190)

        # Compact Top HUD Strip: Prize tier pill on left + 3 Lifelines on right
        hud_y0 = int(h * 0.025)
        hud_h = max(36, int(h * 0.052))
        pad_x = int(w * 0.03)
        draw.rounded_rectangle(
            [pad_x, hud_y0, w - pad_x, hud_y0 + hud_h],
            radius=hud_h // 2,
            fill=(8, 16, 44, 224),
            outline=(96, 165, 250, 210),
            width=bw,
        )
        prize_amt = PRIZE_TIERS[min(index, len(PRIZE_TIERS) - 1)]
        tier_txt = (
            "MILLIONAIRE SHOW" if phase == "idle"
            else f"Q{index + 1}/15 · {format_prize(prize_amt, currency)}"
        )
        lf_zone_w = int((w - 2 * pad_x) * 0.44)
        t_font, t_fitted, tb = _fit_single_line(
            draw, tier_txt, max(13, int(hud_h * 0.44)), (w - 2 * pad_x) - lf_zone_w - 24, min_px=10
        )
        draw.text(
            (pad_x + 14, hud_y0 + (hud_h - (tb[3] - tb[1])) // 2 - tb[1]),
            t_fitted, font=t_font, fill=(253, 224, 71, 255),
        )
        lifelines = (
            ("50:50", bool(st.get("lifeline_5050", True))),
            ("AUD", bool(st.get("lifeline_audience", True))),
            ("CALL", bool(st.get("lifeline_phone", True))),
        )
        lf_gap = 6
        lf_h = max(22, hud_h - 12)
        lf_y = hud_y0 + (hud_h - lf_h) // 2
        lf_w = max(34, (lf_zone_w - 14 - lf_gap * 2) // 3)
        lf_x0 = w - pad_x - 10 - (lf_w * 3 + lf_gap * 2)
        lf_font = overlay._load_font(max(9, int(lf_h * 0.42)))
        for li, (label, avail) in enumerate(lifelines):
            bx = lf_x0 + li * (lf_w + lf_gap)
            fill = (18, 44, 112, 240) if avail else (30, 41, 59, 170)
            out = (250, 204, 21, 245) if avail else (148, 163, 184, 120)
            draw.rounded_rectangle([bx, lf_y, bx + lf_w, lf_y + lf_h], radius=lf_h // 2, fill=fill, outline=out, width=2)
            lb = draw.textbbox((0, 0), label, font=lf_font)
            draw.text(
                (bx + (lf_w - (lb[2] - lb[0])) // 2, lf_y + (lf_h - (lb[3] - lb[1])) // 2 - lb[1]),
                label, font=lf_font, fill=(255, 255, 255, 255 if avail else 120),
            )
            if not avail:
                draw.line([(bx + 4, lf_y + 4), (bx + lf_w - 4, lf_y + lf_h - 4)], fill=(239, 68, 68, 240), width=2)
                draw.line([(bx + lf_w - 4, lf_y + 4), (bx + 4, lf_y + lf_h - 4)], fill=(239, 68, 68, 240), width=2)

        # Compact 5-tier surrounding mini-ladder pill (upper-right) when show_ladder=True
        if show_ladder and phase != "idle":
            ml_w = int(w * 0.34)
            ml_x0 = w - pad_x - ml_w
            ml_y0 = hud_y0 + hud_h + 10
            ml_h = int(h * 0.165)
            draw.rounded_rectangle(
                [ml_x0, ml_y0, ml_x0 + ml_w, ml_y0 + ml_h],
                radius=10, fill=(8, 16, 44, 212), outline=(96, 165, 250, 190), width=2,
            )
            lo_idx = max(0, min(index - 1, 10))
            tiers = list(range(lo_idx + 4, lo_idx - 1, -1))
            rh = (ml_h - 12) / float(len(tiers))
            rf = overlay._load_font(max(10, int(rh * 0.58)))
            for rpos, tidx in enumerate(tiers):
                ry = int(round(ml_y0 + 6 + rpos * rh))
                box_rh = max(14, int(round(rh)) - 2)
                is_cur = tidx == index
                is_safe = tidx in SAFETY_INDICES
                if is_cur:
                    draw.rounded_rectangle(
                        [ml_x0 + 6, ry, ml_x0 + ml_w - 6, ry + box_rh],
                        radius=5, fill=(234, 155, 16, 245), outline=(254, 240, 138, 255), width=1,
                    )
                    col = (15, 23, 42, 255)
                else:
                    col = (255, 255, 255, 255) if is_safe else (250, 204, 21, 225)
                nt = f"{tidx + 1:>2}"
                at = format_prize(PRIZE_TIERS[tidx], currency)
                ab = draw.textbbox((0, 0), at, font=rf)
                ty = ry + (box_rh - (ab[3] - ab[1])) // 2 - ab[1]
                draw.text((ml_x0 + 12, ty), nt, font=rf, fill=col)
                draw.text((ml_x0 + ml_w - 12 - (ab[2] - ab[0]), ty), at, font=rf, fill=col)

        if phase == "idle":
            bx0, bx1 = pad_x, w - pad_x
            by0, by1 = int(h * 0.72), int(h * 0.88)
            _draw_hex_box(draw, bx0, by0, bx1, by1, (9, 22, 58, 234), (245, 196, 66, 255), border_w=bw)
            f_title, t_txt, tb = _fit_single_line(
                draw, "WHO WANTS TO BE A MILLIONAIRE", max(16, int(w * 0.056)), (bx1 - bx0) - 48, min_px=12
            )
            draw.text(((bx0 + bx1 - (tb[2] - tb[0])) // 2, by0 + int((by1 - by0) * 0.24)),
                      t_txt, font=f_title, fill=(253, 224, 71, 255))
            f_sub, s_txt, sb = _fit_single_line(
                draw, "Click 'New Game' in SFX → Quiz Show!", max(12, int(w * 0.036)), (bx1 - bx0) - 48, min_px=10
            )
            draw.text(((bx0 + bx1 - (sb[2] - sb[0])) // 2, by0 + int((by1 - by0) * 0.60)),
                      s_txt, font=f_sub, fill=(226, 232, 240, 230))
            return

        # Popups cleanly below Top HUD strip
        pop_y = hud_y0 + hud_h + 12
        poll = st.get("audience_poll")
        if poll and len(poll) == 4 and phase in ("question", "locked"):
            self._draw_audience_popup(draw, pad_x, pop_y, int(w * 0.56), int(h * 0.19),
                                      poll, st.get("audience_shown_at", now), now)
        phone_start = float(st.get("phone_started_at", 0.0) or 0.0)
        phone_dur = float(st.get("phone_duration_s", 30.0) or 30.0)
        if phone_start > 0.0 and phase in ("question", "locked"):
            elapsed_p = now - phone_start
            if elapsed_p <= phone_dur + 2.5:
                psize = int(min(w * 0.28, h * 0.16))
                px = pad_x if not poll else int(w * 0.62)
                self._draw_phone_popup(draw, px, pop_y + (int(h * 0.18) if (poll and show_ladder) else 0),
                                       psize, max(0.0, phone_dur - elapsed_p), phone_dur,
                                       expired=(elapsed_p >= phone_dur))

        if phase in ("won", "walked", "wrong"):
            self._draw_result_banner(draw, pad_x, int(h * 0.24), w - pad_x, int(h * 0.43),
                                     phase, int(st.get("winnings", 0)), currency, now)

        # Full-width Question Hex Box
        qx0, qx1 = pad_x, w - pad_x
        qy0, qy1 = int(h * 0.48), int(h * 0.625)
        _draw_hex_box(draw, qx0, qy0, qx1, qy1, (9, 22, 58, 236), (147, 197, 253, 240), border_w=bw)
        chamfer_q = min((qx1 - qx0) // 6, max(10, (qy1 - qy0) // 2))
        q_font, lines, q_px = _fit_wrapped_lines(
            draw, st.get("question", ""), max(15, int(w * 0.044)),
            (qx1 - qx0) - chamfer_q * 2 - 20, max_lines=3, min_px=12,
        )
        if lines:
            line_h = int(round(q_px * 1.24))
            total_h = line_h * len(lines)
            start_y = qy0 + (qy1 - qy0 - total_h) // 2
            for li, line in enumerate(lines):
                lb = draw.textbbox((0, 0), line, font=q_font)
                lx = (qx0 + qx1 - (lb[2] - lb[0])) // 2 - lb[0]
                ly = start_y + li * line_h
                draw.text((lx + 2, ly + 2), line, font=q_font, fill=(0, 0, 0, 210))
                draw.text((lx, ly), line, font=q_font, fill=(255, 255, 255, 255))

        # Stacked 1x4 Full-Width Answer Lozenges (generous room for every answer!)
        gap_y = int(h * 0.012)
        box_h = int(h * 0.068)
        row0_y = qy1 + int(h * 0.018)
        self._draw_answer_boxes(
            draw,
            [(qx0, row0_y + i * (box_h + gap_y), qx1, row0_y + i * (box_h + gap_y) + box_h) for i in range(4)],
            st, now, base_px=max(14, int(w * 0.040)), bw=bw,
        )

    def _render_landscape(
        self, draw: ImageDraw.ImageDraw, w: int, h: int, st: dict[str, Any], now: float
    ) -> None:
        phase = st.get("phase", "idle")
        currency = st.get("currency", "$")
        show_ladder = bool(st.get("show_ladder", True))
        index = int(st.get("index", 0))
        ref = min(w, h)
        bw = max(2, ref // 190)

        # Right-side 15-tier Money Ladder + Lifelines HUD
        ladder_w = int(w * 0.215) if show_ladder else 0
        main_w = w - ladder_w - (int(w * 0.025) if show_ladder else 0)

        if show_ladder:
            self._draw_ladder(draw, w - ladder_w - int(w * 0.015), int(h * 0.03),
                              ladder_w, int(h * 0.94), st)

        # Idle title card before Start New Game
        if phase == "idle":
            bx0, bx1 = int(main_w * 0.08), int(main_w * 0.96)
            by0, by1 = int(h * 0.72), int(h * 0.92)
            _draw_hex_box(draw, bx0, by0, bx1, by1, (9, 22, 58, 232), (245, 196, 66, 255), border_w=bw)
            max_iw = (bx1 - bx0) - max(40, int((by1 - by0) * 1.1))
            f_title, t_txt, tb = _fit_single_line(
                draw, "WHO WANTS TO BE A MILLIONAIRE", max(16, int(ref * 0.048)), max_iw, min_px=12
            )
            draw.text(((bx0 + bx1 - (tb[2] - tb[0])) // 2, by0 + int((by1 - by0) * 0.22)),
                      t_txt, font=f_title, fill=(253, 224, 71, 255))
            f_sub, s_txt, sb = _fit_single_line(
                draw, "Click 'New Game' in SFX → Quiz Show to begin!", max(12, int(ref * 0.026)), max_iw, min_px=10
            )
            draw.text(((bx0 + bx1 - (sb[2] - sb[0])) // 2, by0 + int((by1 - by0) * 0.62)),
                      s_txt, font=f_sub, fill=(226, 232, 240, 230))
            return

        # Optional Ask the Audience bar-chart popup (upper-left)
        poll = st.get("audience_poll")
        if poll and len(poll) == 4 and phase in ("question", "locked"):
            self._draw_audience_popup(draw, int(main_w * 0.05), int(h * 0.05),
                                      int(main_w * 0.34), int(h * 0.36), poll,
                                      st.get("audience_shown_at", now), now)

        # Optional 30s Phone a Friend radial countdown popup (upper-center)
        phone_start = float(st.get("phone_started_at", 0.0) or 0.0)
        phone_dur = float(st.get("phone_duration_s", 30.0) or 30.0)
        if phone_start > 0.0 and phase in ("question", "locked"):
            elapsed_p = now - phone_start
            if elapsed_p <= phone_dur + 2.5:
                self._draw_phone_popup(draw, int(main_w * 0.44), int(h * 0.05),
                                       int(min(main_w * 0.28, h * 0.32)),
                                       max(0.0, phone_dur - elapsed_p), phone_dur,
                                       expired=(elapsed_p >= phone_dur))

        # Grand Prize / Walk Away / Wrong Game-Over Banner (center stage)
        if phase in ("won", "walked", "wrong"):
            self._draw_result_banner(draw, int(main_w * 0.12), int(h * 0.18),
                                     int(main_w * 0.88), int(h * 0.46),
                                     phase, int(st.get("winnings", 0)), currency, now)

        # Lower-third Question Hex Box + 2x2 A/B/C/D Answer Lozenges
        qx0 = int(main_w * 0.04)
        qx1 = int(main_w * 0.98)
        qy0 = int(h * 0.56)
        qy1 = int(h * 0.72)

        # Subtle metallic side wings
        mid_q = (qy0 + qy1) // 2
        draw.line([(0, mid_q), (qx0, mid_q)], fill=(148, 197, 255, 180), width=max(1, bw))

        _draw_hex_box(draw, qx0, qy0, qx1, qy1, (9, 22, 58, 236), (147, 197, 253, 240), border_w=bw)
        # Small top prize pill perched on top edge of question box
        prize_amt = PRIZE_TIERS[min(index, len(PRIZE_TIERS) - 1)]
        tag_text = f"Q{index + 1}  ·  {format_prize(prize_amt, currency)}"
        tag_font = overlay._load_font(max(11, int(ref * 0.024)))
        tb = draw.textbbox((0, 0), tag_text, font=tag_font)
        tw = tb[2] - tb[0] + 24
        th = tb[3] - tb[1] + 10
        tx0 = (qx0 + qx1 - tw) // 2
        ty0 = qy0 - th // 2
        _draw_hex_box(draw, tx0, ty0, tx0 + tw, ty0 + th, (15, 36, 92, 245), (250, 204, 21, 255), border_w=max(1, bw - 1), chamfer=10)
        draw.text((tx0 + 12, ty0 + 4), tag_text, font=tag_font, fill=(253, 224, 71, 255))

        # Question text (shrink-to-fit up to 2 crisp centered lines)
        chamfer_q = min((qx1 - qx0) // 6, max(10, (qy1 - qy0) // 2))
        q_font, lines, q_px = _fit_wrapped_lines(
            draw, st.get("question", ""), max(14, int(ref * 0.036)),
            (qx1 - qx0) - chamfer_q * 2 - 24, max_lines=2, min_px=12,
        )
        if lines:
            line_h = max(18, int(round(q_px * 1.24)))
            total_h = line_h * len(lines)
            start_y = qy0 + (qy1 - qy0 - total_h) // 2 + 4
            for li, line in enumerate(lines):
                lb = draw.textbbox((0, 0), line, font=q_font)
                lx = (qx0 + qx1 - (lb[2] - lb[0])) // 2 - lb[0]
                ly = start_y + li * line_h
                draw.text((lx + 2, ly + 2), line, font=q_font, fill=(0, 0, 0, 210))
                draw.text((lx, ly), line, font=q_font, fill=(255, 255, 255, 255))

        # 2x2 A / B / C / D Answer Lozenges
        gap_x = int(main_w * 0.025)
        gap_y = int(h * 0.022)
        box_w = (qx1 - qx0 - gap_x) // 2
        box_h = int(h * 0.095)
        row0_y = qy1 + int(h * 0.025)
        rects = []
        for idx in range(4):
            row, col = divmod(idx, 2)
            ax0 = qx0 + col * (box_w + gap_x)
            ay0 = row0_y + row * (box_h + gap_y)
            rects.append((ax0, ay0, ax0 + box_w, ay0 + box_h))
        self._draw_answer_boxes(draw, rects, st, now, base_px=max(13, int(ref * 0.032)), bw=bw)

    def _draw_answer_boxes(
        self,
        draw: ImageDraw.ImageDraw,
        rects: list[tuple[int, int, int, int]],
        st: dict[str, Any],
        now: float,
        *,
        base_px: int,
        bw: int,
    ) -> None:
        phase = st.get("phase", "idle")
        choices = st.get("choices") or ["", "", "", ""]
        eliminated = set(st.get("eliminated") or ())
        locked = st.get("locked_choice")
        correct = int(st.get("correct", 0))
        prefix_font = overlay._load_font(base_px)
        pulse = 0.5 + 0.5 * math.sin(now * 8.0)
        flash_on = int((now - float(st.get("phase_changed_at", 0.0))) * 6.0) % 2 == 0

        for idx, (ax0, ay0, ax1, ay1) in enumerate(rects):
            box_w = ax1 - ax0
            box_h = ay1 - ay0
            is_elim = idx in eliminated
            fill = (10, 24, 62, 232)
            outline = (147, 197, 253, 225)
            letter_col = (250, 204, 21, 255)
            text_col = (255, 255, 255, 255)

            if is_elim:
                fill = (8, 14, 34, 150)
                outline = (71, 85, 105, 120)
            elif phase == "locked" and locked == idx:
                g_val = int(140 + 40 * pulse)
                fill = (217, g_val, 16, 245)
                outline = (254, 240, 138, 255)
                letter_col = (15, 23, 42, 255)
                text_col = (15, 23, 42, 255)
            elif phase in ("correct", "won") and idx == correct:
                fill = (34, 197, 94, 245) if flash_on else (22, 163, 74, 245)
                outline = (187, 247, 208, 255)
                letter_col = (10, 25, 15, 255)
                text_col = (255, 255, 255, 255)
            elif phase == "wrong":
                if idx == correct:
                    fill = (22, 163, 74, 245)
                    outline = (187, 247, 208, 255)
                    letter_col = (254, 240, 138, 255)
                elif idx == locked:
                    fill = (220, 38, 38, 245)
                    outline = (254, 202, 202, 255)
                    letter_col = (255, 255, 255, 255)

            _draw_hex_box(draw, ax0, ay0, ax1, ay1, fill, outline, border_w=bw)
            if not is_elim:
                chamfer = min(box_w // 6, max(10, box_h // 2))
                prefix = f"◆ {LETTERS[idx]}:"
                pb = draw.textbbox((0, 0), prefix, font=prefix_font)
                py = ay0 + (box_h - (pb[3] - pb[1])) // 2 - pb[1]
                px = ax0 + chamfer + 8
                draw.text((px, py), prefix, font=prefix_font, fill=letter_col)
                ans_x = px + (pb[2] - pb[0]) + 10
                max_ans_w = max(40, (ax1 - chamfer - 10) - ans_x)
                raw_ans = str(choices[idx] if idx < len(choices) else "")
                ans_font, ans_fitted, ab = _fit_single_line(draw, raw_ans, base_px, max_ans_w, min_px=10)
                ay = ay0 + (box_h - (ab[3] - ab[1])) // 2 - ab[1]
                draw.text((ans_x, ay), ans_fitted, font=ans_font, fill=text_col)

    def _draw_ladder(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, lw: int, lh: int, st: dict[str, Any]
    ) -> None:
        draw.rounded_rectangle(
            [x0, y0, x0 + lw, y0 + lh],
            radius=14,
            fill=(8, 16, 44, 224),
            outline=(96, 165, 250, 210),
            width=2,
        )
        # 3 Lifeline oval badges across the top
        lifelines = (
            ("50:50", bool(st.get("lifeline_5050", True))),
            ("AUD", bool(st.get("lifeline_audience", True))),
            ("CALL", bool(st.get("lifeline_phone", True))),
        )
        lf_h = max(22, int(lh * 0.068))
        lf_y = y0 + 10
        lf_gap = 6
        lf_w = max(24, (lw - 20 - lf_gap * 2) // 3)
        lf_font = overlay._load_font(max(10, int(lf_h * 0.42)))
        for idx, (label, avail) in enumerate(lifelines):
            bx = x0 + 10 + idx * (lf_w + lf_gap)
            fill = (18, 44, 112, 240) if avail else (30, 41, 59, 170)
            out = (250, 204, 21, 245) if avail else (148, 163, 184, 120)
            draw.rounded_rectangle([bx, lf_y, bx + lf_w, lf_y + lf_h], radius=lf_h // 2, fill=fill, outline=out, width=2)
            tb = draw.textbbox((0, 0), label, font=lf_font)
            tx = bx + (lf_w - (tb[2] - tb[0])) // 2
            ty = lf_y + (lf_h - (tb[3] - tb[1])) // 2 - tb[1]
            draw.text((tx, ty), label, font=lf_font, fill=(255, 255, 255, 255 if avail else 120))
            if not avail:
                draw.line([(bx + 4, lf_y + 4), (bx + lf_w - 4, lf_y + lf_h - 4)], fill=(239, 68, 68, 240), width=2)
                draw.line([(bx + lf_w - 4, lf_y + 4), (bx + 4, lf_y + lf_h - 4)], fill=(239, 68, 68, 240), width=2)

        # 15 Prize Tiers (top = Q15 $1,000,000, bottom = Q1 $100)
        top_y = lf_y + lf_h + 12
        avail_h = max(60, lh - (top_y - y0) - 10)
        row_h = avail_h / 15.0
        cur_idx = int(st.get("index", 0))
        phase = st.get("phase", "idle")
        currency = st.get("currency", "$")
        row_font = overlay._load_font(max(10, int(row_h * 0.62)))

        for pos in range(15):
            tier_idx = 14 - pos
            ry = int(round(top_y + pos * row_h))
            rh = max(12, int(round(row_h)) - 2)
            is_cur = (phase != "idle" and tier_idx == cur_idx)
            is_won = (phase in ("won", "correct") and tier_idx <= cur_idx) or (phase != "idle" and tier_idx < cur_idx)
            is_safe = tier_idx in SAFETY_INDICES

            if is_cur:
                draw.rounded_rectangle(
                    [x0 + 8, ry, x0 + lw - 8, ry + rh],
                    radius=6,
                    fill=(234, 155, 16, 245),
                    outline=(254, 240, 138, 255),
                    width=2,
                )
                num_col = (15, 23, 42, 255)
                amt_col = (15, 23, 42, 255)
            else:
                num_col = (255, 255, 255, 255) if is_safe else (250, 204, 21, 225)
                amt_col = (255, 255, 255, 255) if is_safe else ((134, 239, 172, 220) if is_won else (250, 204, 21, 230))

            num_txt = f"{tier_idx + 1:>2}"
            amt_txt = format_prize(PRIZE_TIERS[tier_idx], currency)
            nb = draw.textbbox((0, 0), num_txt, font=row_font)
            ab = draw.textbbox((0, 0), amt_txt, font=row_font)
            ty = ry + (rh - (ab[3] - ab[1])) // 2 - ab[1]
            draw.text((x0 + 16, ty), num_txt, font=row_font, fill=num_col)
            if is_won and not is_cur:
                draw.text((x0 + 16 + (nb[2] - nb[0]) + 6, ty), "◆", font=row_font, fill=(250, 204, 21, 240))
            draw.text((x0 + lw - 16 - (ab[2] - ab[0]), ty), amt_txt, font=row_font, fill=amt_col)

    def _draw_audience_popup(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, pw: int, ph: int,
        poll: list[int], shown_at: float, now: float,
    ) -> None:
        draw.rounded_rectangle(
            [x0, y0, x0 + pw, y0 + ph],
            radius=12,
            fill=(10, 22, 58, 236),
            outline=(250, 204, 21, 245),
            width=2,
        )
        hdr_font = overlay._load_font(max(11, int(ph * 0.11)))
        lbl_font = overlay._load_font(max(11, int(ph * 0.10)))
        title = "ASK THE AUDIENCE"
        tb = draw.textbbox((0, 0), title, font=hdr_font)
        draw.text((x0 + (pw - (tb[2] - tb[0])) // 2, y0 + 8), title, font=hdr_font, fill=(253, 224, 71, 255))

        anim = min(1.0, max(0.05, (now - shown_at) / 0.65))
        bar_area_top = y0 + int(ph * 0.28)
        bar_area_bot = y0 + int(ph * 0.80)
        bar_max_h = max(12, bar_area_bot - bar_area_top)
        col_w = (pw - 24) // 4
        for idx, pct in enumerate(poll):
            cx = x0 + 12 + idx * col_w
            bw = max(10, int(col_w * 0.56))
            bx = cx + (col_w - bw) // 2
            bh = int(round(bar_max_h * (pct / 100.0) * anim))
            draw.rectangle([bx, bar_area_top, bx + bw, bar_area_bot], fill=(30, 58, 138, 225))
            if bh > 0:
                draw.rectangle([bx, bar_area_bot - bh, bx + bw, bar_area_bot], fill=(56, 189, 248, 245))
            ptxt = f"{pct}%"
            pb = draw.textbbox((0, 0), ptxt, font=lbl_font)
            py_lbl = max(y0 + int(ph * 0.22), bar_area_bot - bh - (pb[3] - pb[1]) - 4)
            draw.text((cx + (col_w - (pb[2] - pb[0])) // 2, py_lbl),
                      ptxt, font=lbl_font, fill=(255, 255, 255, 255))
            lb = draw.textbbox((0, 0), LETTERS[idx], font=lbl_font)
            draw.text((cx + (col_w - (lb[2] - lb[0])) // 2, bar_area_bot + 6),
                      LETTERS[idx], font=lbl_font, fill=(250, 204, 21, 255))

    def _draw_phone_popup(
        self,
        draw: ImageDraw.ImageDraw,
        x0: int,
        y0: int,
        size: int,
        rem: float,
        total: float,
        *,
        expired: bool = False,
    ) -> None:
        outline_col = (239, 68, 68, 245) if expired else (59, 130, 246, 220)
        bg_col = (69, 10, 10, 240) if expired else (10, 22, 58, 236)
        draw.ellipse([x0, y0, x0 + size, y0 + size], fill=bg_col, outline=outline_col, width=4)
        frac = 0.0 if expired else max(0.0, min(1.0, rem / max(1.0, total)))
        arc_col = (239, 68, 68, 255) if expired else (
            (34, 197, 94, 255) if frac > 0.35 else ((250, 204, 21, 255) if frac > 0.15 else (239, 68, 68, 255))
        )
        pad = 8
        if expired:
            draw.ellipse([x0 + pad, y0 + pad, x0 + size - pad, y0 + size - pad], outline=arc_col, width=max(4, size // 16))
            f_exp, t_exp, eb = _fit_single_line(draw, "TIME'S UP!", max(12, int(size * 0.17)), size - 28, min_px=9)
            draw.text(
                (x0 + (size - (eb[2] - eb[0])) // 2 - eb[0], y0 + (size - (eb[3] - eb[1])) // 2 - eb[1]),
                t_exp, font=f_exp, fill=(254, 202, 202, 255),
            )
            return
        draw.arc([x0 + pad, y0 + pad, x0 + size - pad, y0 + size - pad],
                 start=-90, end=-90 + int(360 * frac), fill=arc_col, width=max(4, size // 16))
        num_font = overlay._load_font(max(18, int(size * 0.34)))
        sub_font = overlay._load_font(max(10, int(size * 0.12)))
        txt = f"{int(math.ceil(rem))}"
        nb = draw.textbbox((0, 0), txt, font=num_font)
        draw.text((x0 + (size - (nb[2] - nb[0])) // 2, y0 + int(size * 0.28)), txt, font=num_font, fill=(255, 255, 255, 255))
        sub = "PHONE"
        sb = draw.textbbox((0, 0), sub, font=sub_font)
        draw.text((x0 + (size - (sb[2] - sb[0])) // 2, y0 + int(size * 0.68)), sub, font=sub_font, fill=(250, 204, 21, 255))

    def _draw_result_banner(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int,
        phase: str, winnings: int, currency: str, now: float,
    ) -> None:
        if phase == "won":
            fill = (20, 83, 45, 244)
            border = (250, 204, 21, 255)
            headline = "★ MILLIONAIRE! ★"
            sub = f"GRAND PRIZE WON: {format_prize(winnings, currency)}"
        elif phase == "walked":
            fill = (15, 36, 92, 244)
            border = (56, 189, 248, 255)
            headline = "WALKED AWAY A WINNER!"
            sub = f"TOTAL WINNINGS: {format_prize(winnings, currency)}"
        else:
            fill = (127, 29, 29, 240)
            border = (248, 113, 113, 255)
            headline = "GAME OVER"
            sub = f"TAKE-HOME PRIZE: {format_prize(winnings, currency)}"

        _draw_hex_box(draw, x0, y0, x1, y1, fill, border, border_w=4)
        bh = max(40, y1 - y0)
        chamfer = min((x1 - x0) // 6, max(10, bh // 2))
        max_tw = max(80, (x1 - x0) - chamfer * 2 - 20)
        f_big, h_txt, hb = _fit_single_line(draw, headline, max(18, int(bh * 0.28)), max_tw, min_px=12)
        f_sub, s_txt, sb = _fit_single_line(draw, sub, max(14, int(bh * 0.19)), max_tw, min_px=10)
        draw.text(((x0 + x1 - (hb[2] - hb[0])) // 2 - hb[0], y0 + int(bh * 0.20)),
                  h_txt, font=f_big, fill=(253, 224, 71, 255))
        draw.text(((x0 + x1 - (sb[2] - sb[0])) // 2 - sb[0], y0 + int(bh * 0.58)),
                  s_txt, font=f_sub, fill=(255, 255, 255, 255))


__all__ = [
    "BUILTIN_QUESTIONS",
    "CURRENCIES",
    "DIFFICULTIES",
    "LETTERS",
    "PRIZE_TIERS",
    "SAFETY_INDICES",
    "MillionaireGame",
    "MillionaireWidget",
    "QuizQuestion",
    "format_prize",
    "load_question_pack",
    "save_question_pack",
]
