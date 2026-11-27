"""Parse Diane's meal-plan calendar events into structured recipe data.

Pure Python (no Home Assistant imports) so it can be unit tested on its own.

Event titles:
    "Family Dinner - X"   -> slot "dinner"
    "Lunch - X"           -> slot "lunch"
    "Lunch Prep - X"      -> slot "lunch_prep"
    "Breakfast - X"       -> slot "breakfast"

Descriptions are plain text with simple <b> tags and newlines:
    <b>Quick - oven while Harrison's at swimming (5:30-6:30)</b>   <- headline
    - 4 garlic chicken Kievs                                         <- ingredient
    Roasties: peel and chop potatoes, ...                            <- method paragraph
    <b>Tonight:</b> make the Shepherd's Pie for tomorrow ...         <- labelled extra
"""
from __future__ import annotations

import html
import re
from typing import Any

SLOT_PREFIXES: list[tuple[str, str]] = [
    ("family dinner - ", "dinner"),
    ("dinner - ", "dinner"),
    ("lunch prep - ", "lunch_prep"),
    ("lunch - ", "lunch"),
    ("breakfast - ", "breakfast"),
]

BADGES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^\s*quick\b", re.I), "Quick"),
    (re.compile(r"^\s*make[ -]ahead\b", re.I), "Make ahead"),
    (re.compile(r"\b(sunday )?roast\b", re.I), "Roast"),
    (re.compile(r"\bleftovers?\b", re.I), "Leftovers"),
]

_TAG_RE = re.compile(r"<[^>]+>")
_BOLD_LINE_RE = re.compile(r"^\s*<b>(.*?)</b>\s*(.*)$", re.I)
_LABEL_RE = re.compile(r"^(.{1,40}?):$")
_MINS_RE = re.compile(r"(?:about\s+)?(\d+)\s*(?:-\s*\d+\s*)?mins?\b", re.I)
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9~(])")
_OFFICE_RE = re.compile(r"office", re.I)
_NIGHT_BEFORE_RE = re.compile(r"night before", re.I)


def _clean(text: str) -> str:
    return html.unescape(_TAG_RE.sub("", text or "")).strip()


def slot_for_title(summary: str) -> tuple[str, str] | None:
    """Return (slot, dish title) for a meal event title, or None."""
    low = (summary or "").strip().lower()
    for prefix, slot in SLOT_PREFIXES:
        if low.startswith(prefix):
            return slot, summary.strip()[len(prefix):].strip()
    return None


def badge_for(headline: str | None, title: str = "") -> str | None:
    for text in (headline or "", title or ""):
        for pattern, name in BADGES:
            if pattern.search(text):
                return name
    return None


def split_steps(paragraph: str) -> list[str]:
    """Split a method paragraph into steps on sentence boundaries.

    Very short sentences ("Fridge.", "Season.") are merged into the previous step.
    """
    steps: list[str] = []
    for sentence in _SENTENCE_RE.split(paragraph.strip()):
        sentence = sentence.strip()
        if not sentence:
            continue
        if steps and len(sentence) < 22:
            steps[-1] = f"{steps[-1]} {sentence}"
        else:
            steps.append(sentence)
    return steps


_INSPIRED_RE = re.compile(r"^inspired by\b[:\s]*(.*)$", re.I)
_URL_RE = re.compile(r"https?://[^\s)>\]]+")
_STASHCOOK_RE = re.compile(r"^stashcook:\s*(.+?)\.?\s*$", re.I)
_CARD_RE = re.compile(r"\(?\s*(?:recipe\s+)?card:\s*([^():]+?\.pdf)\s*\)?", re.I)
_CARD_ONLY_RE = re.compile(r"^(new!?\s*)?recipe card:\s*[^:]+\.pdf\.?$", re.I)
_NUM_STEP_RE = re.compile(r"^(\d{1,2})[.)]\s+(.+)$")
_LABEL_LINE_RE = re.compile(r"^([A-Za-z][A-Za-z &'/-]{1,40}?)\s*:\s*(.*)$")
_VERBS = {
    "add", "bake", "blend", "boil", "brown", "chop", "cook", "cut", "dry-fry", "fill", "flatten",
    "fry", "grill", "heat", "keep", "knead", "melt", "microwave", "mix", "oven", "place", "pour",
    "put", "reheat", "rest", "roast", "roll", "serve", "simmer", "slice", "soak", "soften",
    "spread", "stir", "toast", "top", "toss", "whisk",
}


def _split_list(text: str) -> list[str]:
    """Split "a, b (x, y), c." on commas outside brackets."""
    parts: list[str] = []
    depth, cur = 0, ""
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return [p.strip().rstrip(".").strip() for p in parts if p.strip().rstrip(".")]


def _looks_like_list(text: str) -> bool:
    """A comma-separated ingredient line, as opposed to a method sentence."""
    parts = _split_list(text)
    if len(parts) < 3:
        return False
    if parts[0].split(" ", 1)[0].lower() in _VERBS:
        return False
    return sum(len(p) <= 70 for p in parts) >= len(parts) - 1


def _card_title(path: str) -> str:
    return path.split("/")[-1].strip().removesuffix(".pdf").removesuffix(".PDF").strip()


def _label_case(label: str) -> str:
    return label.capitalize() if label.isupper() else label


def parse_description(description: str | None) -> dict[str, Any]:
    """Parse an event description into headline, ingredients, method and extras.

    Handles both of Diane's formats: the original one (bold headline, "- " ingredient
    bullets, method paragraphs) and the plain one (first line as the headline,
    comma-separated ingredient lines, numbered steps, "LABEL (card: X.pdf): items",
    "Stashcook: Recipe name." and "Inspired by https://...").
    """
    result: dict[str, Any] = {
        "headline": None,
        "intro": [],
        "ingredients": [],
        "method": [],
        "extras": [],
        "source_url": None,
        "stashcook_name": None,
        "cards": [],
    }
    if not description:
        return result

    text = description.replace("\r\n", "\n").replace("<br>", "\n").replace("<br/>", "\n")
    lines = [ln.rstrip() for ln in text.split("\n")]
    plain = "<b>" not in text.lower()

    section: str | None = None
    section_has_step = False
    seen_ingredient = False
    first_content = True

    def add_steps(steps: list[str]) -> None:
        nonlocal section_has_step
        if section and not section_has_step and steps:
            steps[0] = f"{section}: {steps[0]}"
            section_has_step = True
        result["method"].extend(steps)

    for raw in lines:
        if not raw.strip():
            continue

        if plain:
            line = _clean(raw)
            for card in _CARD_RE.findall(line):
                if _card_title(card) not in result["cards"]:
                    result["cards"].append(_card_title(card))
            if _CARD_ONLY_RE.match(line):
                continue
            line = _CARD_RE.sub("", line).replace(" :", ":").strip()
            if m := _INSPIRED_RE.match(line):
                url = _URL_RE.search(m.group(1))
                if url:
                    result["source_url"] = url.group(0).rstrip(".,")
                continue
            if m := _STASHCOOK_RE.match(line):
                result["stashcook_name"] = m.group(1).strip()
                first_content = False
                continue
            if first_content:
                first_content = False
                if not _looks_like_list(line) and not _NUM_STEP_RE.match(line):
                    lab = _LABEL_LINE_RE.match(line)
                    result["headline"] = (
                        f"{_label_case(lab.group(1))}: {lab.group(2)}" if lab and lab.group(1).isupper() else line
                    ).rstrip(".")
                    continue
            if m := _NUM_STEP_RE.match(line):
                add_steps([m.group(2).strip()])
                continue
            if lab := _LABEL_LINE_RE.match(line):
                label, rest = lab.group(1).strip(), lab.group(2).strip()
                if label.lower().startswith("tonight"):
                    result["extras"].append({"label": "Tonight", "text": rest})
                    continue
                if rest and _looks_like_list(rest):
                    section, section_has_step = _label_case(label), False
                    result["ingredients"].append({"text": section, "header": True})
                    result["ingredients"].extend({"text": p, "header": False} for p in _split_list(rest))
                    seen_ingredient = True
                    continue
            if _looks_like_list(line):
                result["ingredients"].extend({"text": p, "header": False} for p in _split_list(line))
                seen_ingredient = True
                continue
            if not seen_ingredient and not result["method"]:
                result["intro"].append(line)
                continue
            add_steps(split_steps(line))
            continue

        bold = _BOLD_LINE_RE.match(raw)
        if bold:
            inner, rest = _clean(bold.group(1)), _clean(bold.group(2))
            if first_content and not rest:
                result["headline"] = inner
                first_content = False
                continue
            first_content = False
            label = _LABEL_RE.match(inner)
            if label or rest:
                # "<b>Tonight:</b> make the pie" / "<b>Emma (home):</b> soup ..."
                result["extras"].append(
                    {"label": (label.group(1) if label else inner).strip(), "text": rest}
                )
                continue
            # Bold line on its own after the headline is a section header.
            section = inner
            section_has_step = False
            result["ingredients"].append({"text": inner, "header": True})
            continue

        first_content = False
        line = _clean(raw)
        if line.startswith(("- ", "• ", "* ")):
            result["ingredients"].append({"text": line[2:].strip(), "header": False})
            seen_ingredient = True
            continue

        if not seen_ingredient and not result["method"]:
            result["intro"].append(line)
            continue

        steps = split_steps(line)
        if section and not section_has_step and steps:
            steps[0] = f"{section}: {steps[0]}"
            section_has_step = True
        result["method"].extend(steps)

    return result


def minutes_from(headline: str | None) -> int | None:
    if not headline:
        return None
    match = _MINS_RE.search(headline)
    return int(match.group(1)) if match else None


def lunch_split(title: str, extras: list[dict[str, str]]) -> list[dict[str, Any]] | None:
    """Office-day lunches: "<b>Emma (home):</b> ..." and "<b>Geraint (office day):</b> ..."."""
    people = [
        e for e in extras
        if re.match(r"^[A-Z][a-z]+\s*\(", e["label"]) and not e["label"].lower().startswith("tonight")
    ]
    if len(people) < 2:
        return None
    titles = [t.strip() for t in title.split(" / ")]
    out = []
    for idx, extra in enumerate(people):
        who = extra["label"].split("(")[0].strip()
        out.append({
            "who": who,
            "office": bool(_OFFICE_RE.search(extra["label"])),
            "title": titles[idx] if idx < len(titles) else title,
            "text": extra["text"],
        })
    return out


def prep_lines_for(parsed: dict[str, Any], *, tomorrow: bool) -> list[str]:
    """Reminder lines for the prep banner.

    Today's events contribute their "Tonight:" lines. Tomorrow's events contribute
    anything that has to happen "the night before".
    """
    lines: list[str] = []
    for extra in parsed.get("extras", []):
        label, text = extra["label"], extra["text"]
        if not tomorrow and label.lower().startswith("tonight"):
            lines.append(_sentence_case(text))
        elif tomorrow and _NIGHT_BEFORE_RE.search(text):
            clause = text.split(" - ")[0].strip()
            who = label.split("(")[0].strip()
            note = " (office day)" if _OFFICE_RE.search(label) else ""
            lines.append(f"{who}: {clause}{note}")
    return lines


def _sentence_case(text: str) -> str:
    text = text.strip()
    return text[:1].upper() + text[1:] if text else text


_STOP = {"and", "the", "with", "style", "homemade", "sunday", "lunch", "prep", "a", "of", "family", "friendly", "traditional", "easy"}


def name_words(text: str | None) -> list[str]:
    text = re.sub(r"\([^)]*\)", " ", (text or "").lower())
    text = re.sub(r"['’]s\b", "", text)
    return [w for w in re.split(r"[^a-z0-9]+", text) if w and w not in _STOP]


def best_name_match(names: list[str], title: str | None) -> int | None:
    """Index of the name that best describes the dish title, or None.

    A name matches when all its words are in the title, or at least two words
    match and they are at least half of the name's words.
    """
    dish = set(name_words(title))
    best, best_score = None, 0.0
    for idx, name in enumerate(names):
        core = name_words(name)
        if not core:
            continue
        hit = sum(1 for w in core if w in dish)
        if hit == len(core) or (hit >= 2 and hit / len(core) >= 0.5):
            score = hit + hit / len(core)
            if score > best_score:
                best, best_score = idx, score
    return best


_SCHOOL_RE = re.compile(r"^\s*school dinner\s*-\s*(.+)$", re.I)


def parse_school_dinner(summary: str | None, description: str | None) -> dict[str, Any] | None:
    """"School Dinner - main / alternative" plus the pudding from the description
    ("Accompaniments of the day, <pudding>, Fresh fruit")."""
    match = _SCHOOL_RE.match(summary or "")
    if not match:
        return None
    main, _, alt = match.group(1).partition(" / ")
    pudding = _clean(description or "")
    pudding = re.sub(r"^accompaniments of the day,\s*", "", pudding, flags=re.I)
    pudding = re.sub(r",\s*fresh fruit\s*$", ", fresh fruit", pudding, flags=re.I)
    return {"main": main.strip(), "alt": alt.strip() or None, "pudding": pudding or None}
