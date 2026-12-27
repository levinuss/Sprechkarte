"""Read-only Anki card selection, HTML/cloze extraction, and speech preparation for mobile export.

Mirrors sprechkarte/read.js extraction semantics in pure Python so it can run safely
without mutating the user's collection or depending on live reviewer DOM scripts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from pathlib import Path
import re
from typing import Iterable, Sequence
from urllib.parse import unquote

if __package__:
    from .speech import sentences
else:
    from speech import sentences

DEFAULT_IGNORE = (
    "script, style, button, .replay-button, .soundLink, .hint, #tags, "
    ".timer, [aria-hidden=true], [data-no-speech]"
)

# Exact Ankizin hint expansions from sprechkarte/read.js.
ANKIZIN_PROMPTS = {
    "Di.": "Diagnose oder Diagnostik",
    "Ko.": "Komplikation",
    "Lok.": "Lokalisation",
    "PPh.": "Pathophysiologie",
    "Sympt.": "Symptom",
    "Th.": "Therapie",
    "Ind.": "Indikation",
    "Ät.": "Ätiologie",
    "Path.": "Pathologie",
    "Pg.": "Pathogenese",
    "h": "Stunden",
    "s": "Sekunden",
    "g": "Gramm",
    "↔": "unverändert",
    "Prg.": "Prognose",
    "+/-": "plus oder minus",
    "↑/↓": "erhöht oder erniedrigt",
    "↓/↑": "erniedrigt oder erhöht",
    "↑ / ↓ / ↔": "erhöht, erniedrigt oder unverändert",
    "Ja / Nein": "ja oder nein",
    "eine / keine": "eine oder keine",
}

_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})

_BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "br", "dd", "details",
    "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer",
    "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li",
    "main", "nav", "ol", "p", "pre", "section", "summary", "table", "tr", "ul",
})

_DROP_IN_HTML = frozenset({"script", "style", "noscript", "iframe", "object", "embed", "base", "meta", "link", "audio", "video", "source"})
_SOUND_PLACEHOLDER = re.compile(r"\[(?:sound|anki:play):[^\]]+\]")
_CLOZE_HINT = re.compile(r"^\[(.*)\]$", re.S)
_DOTS_ONLY = re.compile(r"^[. …]+$")
_LIST_START = re.compile(r"(?:^|[\n?:])\s*(?:①|1[.)]|\(1\)|\uE001)")
_LIST_ITEM = re.compile(r"(?:[①-⑳]|\d+[.)]|\(\d+\)|\uE001)\s*\uE000")
_ADJACENT_HINT = re.compile(r"\uE002[ \t]+(?=\uE000)")
_COUNT_WORDS = [
    "", "eine", "zwei", "drei", "vier", "fünf", "sechs",
    "sieben", "acht", "neun", "zehn", "elf", "zwölf",
]


@dataclass
class _Node:
    tag: str  # "#text" for text nodes, lowercase tag name for elements
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["_Node"] = field(default_factory=list)
    parent: "_Node | None" = None
    text: str = ""
    order: int = 0

    @property
    def is_text(self) -> bool:
        return self.tag == "#text"

    @property
    def classes(self) -> set[str]:
        raw = self.attrs.get("class", "")
        return set(raw.split()) if raw else set()

    def iter_elements(self) -> Iterable["_Node"]:
        if not self.is_text:
            yield self
        for child in self.children:
            yield from child.iter_elements()

    def matches(self, selector_list: str) -> bool:
        if self.is_text or not selector_list:
            return False
        for selector in selector_list.split(","):
            sel = selector.strip()
            if sel and _match_selector(self, sel):
                return True
        return False

    def closest(self, selector_list: str) -> "_Node | None":
        cur: _Node | None = self
        while cur is not None:
            if not cur.is_text and cur.matches(selector_list):
                return cur
            cur = cur.parent
        return None

    def query_selector_all(self, selector_list: str) -> list["_Node"]:
        return [
            node for node in self.iter_elements()
            if node is not self and node.matches(selector_list)
        ]

    def query_selector(self, selector_list: str) -> "_Node | None":
        for node in self.iter_elements():
            if node is not self and node.matches(selector_list):
                return node
        return None


_SIMPLE_PART = re.compile(
    r":not\(([^)]+)\)"
    r"|#([A-Za-z0-9_-]+)"
    r"|\.([A-Za-z0-9_-]+)"
    r"|\[([A-Za-z0-9_-]+)(?:=([^\]]+))?\]"
    r"|([A-Za-z][A-Za-z0-9_-]*)"
)


def _match_compound(node: _Node, compound: str) -> bool:
    if node.is_text:
        return False
    pos = 0
    compound = compound.strip()
    if not compound:
        return False
    matched_any = False
    while pos < len(compound):
        m = _SIMPLE_PART.match(compound, pos)
        if not m:
            return False
        matched_any = True
        pos = m.end()
        neg, elem_id, cls, attr_name, attr_val, tag = m.groups()
        if neg is not None:
            if _match_compound(node, neg):
                return False
        elif elem_id is not None:
            if node.attrs.get("id") != elem_id:
                return False
        elif cls is not None:
            if cls not in node.classes:
                return False
        elif attr_name is not None:
            key = attr_name.lower()
            if key not in node.attrs:
                return False
            if attr_val is not None:
                expected = attr_val.strip().strip("\"'")
                if node.attrs.get(key) != expected:
                    return False
        elif tag is not None:
            if node.tag != tag.lower():
                return False
    return matched_any


def _match_selector(node: _Node, selector: str) -> bool:
    # Support descendant ("a b") and child ("a > b") combinators.
    tokens = [tok for tok in re.split(r"\s*(>)\s*|\s+", selector.strip()) if tok]
    if not tokens:
        return False
    if not _match_compound(node, tokens[-1]):
        return False
    idx = len(tokens) - 2
    cur = node
    while idx >= 0:
        if tokens[idx] == ">":
            idx -= 1
            if idx < 0 or cur.parent is None or not _match_compound(cur.parent, tokens[idx]):
                return False
            cur = cur.parent
            idx -= 1
        else:
            target = tokens[idx]
            anc = cur.parent
            while anc is not None and not _match_compound(anc, target):
                anc = anc.parent
            if anc is None:
                return False
            cur = anc
            idx -= 1
    return True


def _parse_style(style: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for decl in style.split(";"):
        if ":" not in decl:
            continue
        k, v = decl.split(":", 1)
        v = re.sub(r"\s*!important\s*$", "", v.strip(), flags=re.I)
        result[k.strip().lower()] = v.strip().lower()
    return result


def _is_hidden(node: _Node) -> bool:
    if node.is_text:
        return False
    if "hidden" in node.attrs:
        return True
    style = node.attrs.get("style")
    if not style:
        return False
    css = _parse_style(style)
    if css.get("display") == "none":
        return True
    if css.get("visibility") in ("hidden", "collapse"):
        return True
    if css.get("opacity") in ("0", "0.0"):
        return True
    return False


def _is_block(node: _Node) -> bool:
    if node.is_text:
        return False
    style = node.attrs.get("style")
    if style:
        disp = _parse_style(style).get("display")
        if disp in ("block", "list-item", "table-row", "flex", "grid"):
            return True
        if disp in ("inline", "inline-block", "inline-flex"):
            return False
    return node.tag in _BLOCK_TAGS


class _DOMBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node(tag="div", attrs={"id": "qa"})
        self.stack: list[_Node] = [self.root]
        self._counter = 0

    def _next_order(self) -> int:
        self._counter += 1
        return self._counter

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): ("" if v is None else v) for k, v in attrs}
        node = _Node(tag=tag_l, attrs=attr_map, parent=self.stack[-1], order=self._next_order())
        self.stack[-1].children.append(node)
        if tag_l not in _VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): ("" if v is None else v) for k, v in attrs}
        node = _Node(tag=tag_l, attrs=attr_map, parent=self.stack[-1], order=self._next_order())
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag_l:
                del self.stack[i:]
                break

    def handle_data(self, data: str) -> None:
        if not data:
            return
        node = _Node(tag="#text", text=data, parent=self.stack[-1], order=self._next_order())
        self.stack[-1].children.append(node)


def _parse_qa(html: str) -> _Node:
    builder = _DOMBuilder()
    builder.feed(html or "")
    builder.close()
    # If the caller already passed a wrapping <div id="qa">...</div>, unwrap it
    # so #qa is unique and matches read.js directly.
    children = [c for c in builder.root.children if not (c.is_text and not c.text.strip())]
    if len(children) == 1 and not children[0].is_text and children[0].attrs.get("id") == "qa":
        inner = children[0]
        inner.parent = None
        return inner
    return builder.root


def _plain_text(node: _Node, *, skip_selector: str = "") -> str:
    out: list[str] = []

    def walk(cur: _Node) -> None:
        if cur.is_text:
            cleaned = _SOUND_PLACEHOLDER.sub(" ", cur.text)
            out.append(re.sub(r"\s+", " ", cleaned))
            return
        if cur.tag in _DROP_IN_HTML or _is_hidden(cur):
            return
        if skip_selector and cur.matches(skip_selector):
            return
        for ch in cur.children:
            walk(ch)

    walk(node)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _select_root(qa: _Node, selector: str) -> _Node | None:
    root = qa if qa.matches(selector) else qa.query_selector(selector)
    if root is None:
        return None
    # ProjektAnki / Ankizin heuristic from read.js.
    if root is qa and qa.query_selector("#header-container") and qa.query_selector("#container-buttons"):
        candidates = qa.query_selector_all("#container-content #text")
        for cand in candidates:
            if not _is_hidden(cand):
                return cand
    return root


def extract_side_text(
    html: str,
    side: str,
    *,
    cloze_only: bool = True,
    selector: str = "#qa",
    ignore: str = DEFAULT_IGNORE,
) -> tuple[str, bool]:
    """Extract readable text for 'question' or 'answer' side.

    Returns (text, has_one_by_one). On the 'answer' side, hidden one-by-one cloze
    content (.cloze-hidden) is intentionally revealed so offline mobile audio
    speaks the complete answer.
    """
    qa = _parse_qa(html)
    root = _select_root(qa, selector or "#qa")
    if root is None or _is_hidden(root) or (ignore and root.closest(ignore)):
        return "", False

    answer = side == "answer"
    active_sel = ".cloze:not(.cloze-inactive)"
    has_one_by_one = bool(root.query_selector(".cloze-hidden"))

    def visible_active_clozes(node: _Node) -> list[_Node]:
        found: list[_Node] = []

        def walk(cur: _Node) -> None:
            if cur.is_text:
                return
            if ignore and cur.matches(ignore):
                return
            reveal_hidden = answer and cur.matches(".cloze-hidden")
            if not reveal_hidden and _is_hidden(cur):
                return
            if cur.matches(active_sel):
                found.append(cur)
                return
            if cur.tag == "details" and "open" not in cur.attrs:
                summary = cur.query_selector("summary")
                if summary is not None:
                    walk(summary)
                return
            for ch in cur.children:
                walk(ch)

        walk(node)
        return found

    active_clozes = visible_active_clozes(root) if answer else []
    raw_divider = root.query_selector("#answer") if answer else None
    if raw_divider is not None and (
        not active_clozes or any(c.order > raw_divider.order for c in active_clozes)
    ):
        divider = raw_divider
    else:
        divider = None
    divider_order = divider.order if divider is not None else -1
    clozes = (
        [c for c in active_clozes if c.order > divider_order]
        if divider is not None
        else active_clozes
    )
    only_clozes = bool(cloze_only and answer and clozes)

    def contains_divider(node: _Node) -> bool:
        if divider is None:
            return False
        cur: _Node | None = divider
        while cur is not None:
            if cur is node:
                return True
            cur = cur.parent
        return False

    parts: list[str] = []

    def visit(node: _Node, in_cloze: bool = False) -> None:
        if divider is not None and node is not root:
            if not contains_divider(node) and node.order <= divider_order:
                return
        if node.is_text:
            if only_clozes and not in_cloze:
                return
            cleaned = _SOUND_PLACEHOLDER.sub(" ", node.text)
            parts.append(re.sub(r"\s+", " ", cleaned))
            return
        if ignore and node.matches(ignore):
            return
        if not answer and node.matches(".cloze-hidden"):
            return
        if node.tag == "img" and re.match(r"^(?:[a-z][a-z0-9+.-]*:|/)", node.attrs.get("src", "").strip(), re.I):
            return
        if answer and node.matches(".cloze-replacer"):
            return
        # On revealed answer side, .cloze-hidden holds the actual answer text
        # for One-by-One cards; allow traversing it even if styled/marked hidden.
        reveal_hidden = answer and node.matches(".cloze-hidden")
        if not reveal_hidden and _is_hidden(node):
            return

        if answer and not only_clozes and clozes and node is clozes[0]:
            parts[:] = ["".join(parts).rsplit("?", 1)[-1]]
        if not answer and node.matches(active_sel):
            label = node.query_selector(".cloze-replacer.cloze-hint")
            if node.query_selector(".cloze-hidden"):
                visible = _plain_text(label) if label is not None else _plain_text(
                    node, skip_selector=".cloze-hidden"
                )
            else:
                visible = _plain_text(node)
            m = _CLOZE_HINT.match(visible)
            hint = m.group(1).strip() if m else ""
            if hint and not _DOTS_ONLY.match(hint):
                parts.append(" \uE000: " + ANKIZIN_PROMPTS.get(hint, hint) + "\uE002 ")
            else:
                parts.append(" \uE000 ")
            return

        revealed = only_clozes and not in_cloze and node.matches(active_sel)
        if revealed:
            parts.append("\n")
        block = _is_block(node)
        if block:
            parts.append("\n")
        if not answer and node.matches("ol > li"):
            parts.append("\uE001")
        if node.tag == "details" and "open" not in node.attrs:
            summary = node.query_selector("summary")
            if summary is not None:
                visit(summary, in_cloze or revealed)
        else:
            for child in node.children:
                visit(child, in_cloze or revealed)
        if block:
            parts.append("\n")
        if node.tag in ("td", "th"):
            parts.append(" ")

    visit(root)
    text = "".join(parts).strip()
    if answer:
        return text, has_one_by_one

    # Collapse pure numbered cloze lists exactly as in read.js.
    m_first = _LIST_START.search(text)
    if m_first and "\uE000" not in text[: m_first.start()]:
        start = m_first.start() + (1 if text[m_first.start()] in "\n?:" else 0)
        lst = text[start:]
        count = len(_LIST_ITEM.findall(lst))
        if count and re.fullmatch(r"[\s,;.]*", _LIST_ITEM.sub("", lst)):
            word = _COUNT_WORDS[count] if count < len(_COUNT_WORDS) else str(count)
            summary = f"{word} {'Lücke' if count == 1 else 'Lücken'}"
            return (text[:start].rstrip() + "\n" + summary).strip(), has_one_by_one

    text = text.replace("\uE001", "")
    text = _ADJACENT_HINT.sub(", ", text).replace("\uE002", "")
    text = text.replace("\uE000", "Lücke").strip()
    return text, has_one_by_one


def extract_speech_lines(
    html: str,
    side: str,
    dictionary: dict[str, str],
    *,
    cloze_only: bool = True,
    selector: str = "#qa",
    ignore: str = DEFAULT_IGNORE,
) -> tuple[list[str], bool]:
    """Extract normalized German speech segments matching Sprechkarte's live pipeline."""
    text, has_one_by_one = extract_side_text(
        html, side, cloze_only=cloze_only, selector=selector, ignore=ignore
    )
    if not text:
        return [], has_one_by_one
    lines = [
        line for line in sentences(text, dictionary)
        if any(ch.isalnum() for ch in line)
    ]
    return lines, has_one_by_one


def sanitize_card_html(html: str, side: str) -> tuple[str, list[str]]:
    """Produce self-contained, script-free HTML for the offline AnkiMobile practice card.

    Returns (clean_html, referenced_local_media_filenames).
    """
    qa = _parse_qa(html)
    root = _select_root(qa, "#qa") or qa
    answer = side == "answer"
    media_files: list[str] = []
    seen_media: set[str] = set()

    def record_media(src: str) -> None:
        raw = src.strip()
        if not raw or raw.startswith(("http://", "https://", "data:", "//", "/")):
            return
        name = unquote(raw.split("?", 1)[0].split("#", 1)[0])
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            return
        if name not in seen_media:
            seen_media.add(name)
            media_files.append(name)

    def render(node: _Node, *, is_root: bool = False) -> str:
        if node.is_text:
            cleaned = _SOUND_PLACEHOLDER.sub("", node.text)
            return escape(cleaned, quote=False)
        if node.tag in _DROP_IN_HTML:
            return ""
        if node.matches(
            "button, .replay-button, .soundLink, .timer, #header-container, "
            "#container-buttons, [data-sprechkarte]"
        ):
            return ""
        if not answer and node.matches(".cloze-hidden"):
            return ""
        if node.tag == "img" and re.match(r"^(?:[a-z][a-z0-9+.-]*:|/)", node.attrs.get("src", "").strip(), re.I):
            return ""
        if answer and node.matches(".cloze-replacer"):
            return ""

        inner = "".join(render(ch) for ch in node.children)
        if is_root:
            return inner

        attrs: list[str] = []
        reveal_hidden = answer and node.matches(".cloze-hidden")
        for key, val in node.attrs.items():
            if key.startswith("on") or key == "srcset":
                continue
            if not answer and key == "data-cloze":
                continue
            if reveal_hidden and key == "hidden":
                continue
            if key == "class" and reveal_hidden:
                classes = [c for c in val.split() if c != "cloze-hidden"]
                if "cloze" not in classes:
                    classes.append("cloze-revealed")
                val = " ".join(classes)
            if key == "style" and reveal_hidden:
                css = _parse_style(val)
                css.pop("display", None)
                css.pop("visibility", None)
                css.pop("opacity", None)
                val = "; ".join(f"{k}: {v}" for k, v in css.items())
                if not val:
                    continue
            if key in ("href", "src") and val.strip().lower().startswith("javascript:"):
                continue
            if node.tag == "img" and key == "src":
                record_media(val)
            if val == "" and key in ("hidden", "open", "disabled", "checked", "controls"):
                attrs.append(key)
            else:
                attrs.append(f'{key}="{escape(val, quote=True)}"')

        attr_str = (" " + " ".join(attrs)) if attrs else ""
        if node.tag in _VOID_TAGS:
            return f"<{node.tag}{attr_str}>"
        return f"<{node.tag}{attr_str}>{inner}</{node.tag}>"

    return render(root, is_root=True).strip(), media_files


def resolve_terms(base_terms: dict[str, str], personal=None) -> tuple[dict[str, str], bool]:
    """Merge base lexicon/config pronunciation terms with personal Decisions safely.

    Returns (merged_terms, personal_ok).
    """
    if personal is None:
        return dict(base_terms), True
    try:
        return dict(personal.apply(base_terms)), True
    except (OSError, ValueError):
        return dict(base_terms), False


@dataclass(frozen=True)
class CardSnapshot:
    card_id: int
    note_id: int
    note_guid: str
    card_ord: int
    deck_name: str
    queue_kind: str  # "learning" | "review" | "new"
    due_sort: int
    front_html: str
    back_html: str
    question_lines: tuple[str, ...]
    answer_lines: tuple[str, ...]
    media_files: tuple[str, ...]
    has_one_by_one: bool


@dataclass(frozen=True)
class DeckSelection:
    source_deck_id: int
    source_deck_name: str
    due_days: int
    max_review: int
    max_new: int
    total_available_review: int
    total_available_new: int
    selected_review: int
    selected_new: int
    cards: tuple[CardSnapshot, ...]
    source_media_dir: Path | None
    personal_ok: bool = True
    cloze_only: bool = True

    @property
    def one_by_one_count(self) -> int:
        return sum(1 for c in self.cards if c.has_one_by_one)

    @property
    def empty_audio_count(self) -> int:
        return sum(1 for c in self.cards if not c.question_lines and not c.answer_lines)


def list_decks(col) -> list[tuple[int, str]]:
    """Return sorted (deck_id, deck_name) pairs from a collection without mutating it."""
    return [(int(d.id), str(d.name)) for d in col.decks.all_names_and_ids()]


def select_upcoming_cards(
    col,
    deck_id: int,
    *,
    due_days: int = 1,
    max_review: int = 25,
    max_new: int = 10,
    terms: dict[str, str] | None = None,
    personal=None,
    cloze_only: bool = True,
    question_selector: str = "#qa",
    answer_selector: str = "#qa",
    ignore: str = DEFAULT_IGNORE,
) -> DeckSelection:
    """Read-only selection of bounded upcoming learning/review and new cards.

    Must be called on the thread that owns `col`. Never writes to `col`.
    """
    due_days = max(0, int(due_days))
    max_review = max(0, int(max_review))
    max_new = max(0, int(max_new))

    deck_name = col.decks.name(deck_id)
    deck_ids = [int(d) for d in col.decks.deck_and_child_ids(deck_id)]
    if not deck_ids:
        deck_ids = [int(deck_id)]

    placeholders = ",".join("?" for _ in deck_ids)
    today = int(col.sched.today)
    day_cutoff = int(col.sched.day_cutoff)
    due_horizon = today + due_days

    # Intraday learning (queue=1, due is epoch seconds) and day-learning (queue=3, due is day#).
    # Review cards (queue=2, due is day#). Excludes suspended (-1) and buried (-2, -3).
    review_rows = col.db.all(
        f"""
        SELECT id, queue, due, ivl
        FROM cards
        WHERE did IN ({placeholders})
          AND (
            (queue = 1 AND due <= ?)
            OR (queue IN (2, 3) AND due <= ?)
          )
        ORDER BY
          CASE WHEN queue = 1 THEN 0 ELSE 1 END ASC,
          due ASC,
          ivl ASC,
          id ASC
        """,
        *deck_ids,
        day_cutoff,
        due_horizon,
    )

    new_rows = col.db.all(
        f"""
        SELECT id, queue, due
        FROM cards
        WHERE did IN ({placeholders})
          AND queue = 0
        ORDER BY due ASC, id ASC
        """,
        *deck_ids,
    )

    total_available_review = len(review_rows)
    total_available_new = len(new_rows)
    chosen_review = review_rows[:max_review]
    chosen_new = new_rows[:max_new]

    merged_terms, personal_ok = resolve_terms(terms or {}, personal)

    snapshots: list[CardSnapshot] = []
    ordered_picks: list[tuple[int, str, int]] = [
        (int(cid), "learning" if int(queue) in (1, 3) else "review", int(due))
        for cid, queue, due, _ivl in chosen_review
    ] + [
        (int(cid), "new", int(due))
        for cid, _queue, due in chosen_new
    ]

    for cid, queue_kind, due_val in ordered_picks:
        card = col.get_card(cid)
        note = card.note()
        rendered = card.render_output()
        raw_q = rendered.question_text
        raw_a = rendered.answer_text

        q_lines, q_obo = extract_speech_lines(
            raw_q,
            "question",
            merged_terms,
            cloze_only=cloze_only,
            selector=question_selector,
            ignore=ignore,
        )
        a_lines, a_obo = extract_speech_lines(
            raw_a,
            "answer",
            merged_terms,
            cloze_only=cloze_only,
            selector=answer_selector,
            ignore=ignore,
        )

        clean_front, front_media = sanitize_card_html(raw_q, "question")
        clean_back, back_media = sanitize_card_html(raw_a, "answer")
        all_media = tuple(dict.fromkeys(front_media + back_media))

        card_deck_name = col.decks.name(card.did)
        snapshots.append(
            CardSnapshot(
                card_id=int(card.id),
                note_id=int(note.id),
                note_guid=str(note.guid),
                card_ord=int(card.ord),
                deck_name=card_deck_name,
                queue_kind=queue_kind,
                due_sort=due_val,
                front_html=clean_front,
                back_html=clean_back,
                question_lines=tuple(q_lines),
                answer_lines=tuple(a_lines),
                media_files=all_media,
                has_one_by_one=q_obo or a_obo,
            )
        )

    media_dir = Path(col.media.dir()) if getattr(col, "media", None) else None
    return DeckSelection(
        source_deck_id=int(deck_id),
        source_deck_name=deck_name,
        due_days=due_days,
        max_review=max_review,
        max_new=max_new,
        total_available_review=total_available_review,
        total_available_new=total_available_new,
        selected_review=len(chosen_review),
        selected_new=len(chosen_new),
        cards=tuple(snapshots),
        source_media_dir=media_dir,
        personal_ok=personal_ok,
        cloze_only=bool(cloze_only),
    )
