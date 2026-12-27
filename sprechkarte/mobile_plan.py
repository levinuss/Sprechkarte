"""Read-only original ProjektAnkiCloze card selection and reveal text preparation.

Called on Anki's serialized background collection thread (`uses_collection=True`)
to select bounded upcoming/overdue learning + review cards and new cards across
a deck and its subdecks without ever mutating the user's collection.

Produces pre-normalized German speech sentence lists for:
- `q`: Question side (active blanks masked with safe hints; never leaks solutions)
- `a`: Normal answer side (respects `cfg["cloze_only"]`, main Ankizin `#text` only)
- `parts`: Per-cloze solutions for active multi-clozes (`parts[i]` = solution `i`)
- `steps`: Progressive One-by-One full-text steps (`steps[i]` reveals active clozes
  `0..i` and masks remaining active clozes `i+1..n-1` with safe hints, never leaking)
"""
from __future__ import annotations

import re
from typing import Sequence

if __package__:
    from .mobile_extract import (
        ANKIZIN_PROMPTS,
        DEFAULT_IGNORE,
        _ADJACENT_HINT,
        _CLOZE_HINT,
        _COUNT_WORDS,
        _DOTS_ONLY,
        _LIST_ITEM,
        _LIST_START,
        _Node,
        _SOUND_PLACEHOLDER,
        _is_block,
        _is_hidden,
        _parse_qa,
        _plain_text,
        _select_root,
        resolve_terms,
    )
    from .speech import sentences
else:
    from mobile_extract import (
        ANKIZIN_PROMPTS,
        DEFAULT_IGNORE,
        _ADJACENT_HINT,
        _CLOZE_HINT,
        _COUNT_WORDS,
        _DOTS_ONLY,
        _LIST_ITEM,
        _LIST_START,
        _Node,
        _SOUND_PLACEHOLDER,
        _is_block,
        _is_hidden,
        _parse_qa,
        _plain_text,
        _select_root,
        resolve_terms,
    )
    from speech import sentences

try:
    if __package__:
        from .mobile_template import card_key
    else:
        from mobile_template import card_key
except ImportError:  # Supplied by sibling module; tests may mock or inject it.
    card_key = None

TARGET_NOTETYPE = "ProjektAnkiCloze"
_MODEL_CLOZE = 1
_ACTIVE_CLOZE_SEL = ".cloze:not(.cloze-inactive)"
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_EXTERNAL_IMG_RE = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|/)", re.I)
_QUESTION_END_RE = re.compile(r"[^\s(]\?(?:[\"'”’»›])*(?:\s*\([^)\n]{1,40}\))?$")


def _resolve_card_key(raw_text: str, card_ord: int) -> str:
    """Invoke `mobile_template.card_key(raw_text, card_ord)` on raw HTML and 0-based ord."""
    fn = card_key
    if fn is None:
        if __package__:
            from .mobile_template import card_key as fn
        else:
            from mobile_template import card_key as fn
    return fn(raw_text, int(card_ord))


def _projekt_anki_cloze_models(col) -> dict[int, int]:
    """Return `{mid: text_field_ord}` for cloze `ProjektAnkiCloze` notetypes with a `Text` field."""
    models: dict[int, int] = {}
    for item in col.models.all_names_and_ids():
        if str(item.name) != TARGET_NOTETYPE:
            continue
        mid = int(item.id)
        model = col.models.get(mid)
        if not model:
            continue
        if int(model.get("type", 0)) != _MODEL_CLOZE:
            continue
        for idx, fld in enumerate(model.get("flds", ())):
            if fld.get("name") == "Text":
                models[mid] = int(fld.get("ord", idx))
                break
    return models


def _strip_scripts_and_styles(html: str) -> str:
    """Drop `<script>` and `<style>` blocks before HTML parsing to avoid wasted CPU."""
    if not html:
        return ""
    if "<script" not in html.lower() and "<style" not in html.lower():
        return html
    return _SCRIPT_STYLE_RE.sub("", html)


def _select_ankizin_text_root(qa: _Node, selector: str, ignore: str) -> _Node | None:
    """Select only the main Ankizin `#text` node, excluding headers, buttons, extra, and editcloze."""
    sel = (selector or "#qa").strip()
    if sel and sel != "#qa":
        root = _select_root(qa, sel)
        if root is None or _is_hidden(root) or (ignore and root.closest(ignore)):
            return None
        return root

    for text_sel in ("#container-content #text", "#text"):
        candidates = qa.query_selector_all(text_sel)
        if not candidates:
            continue
        visible = [
            cand
            for cand in candidates
            if not _is_hidden(cand) and not (ignore and cand.closest(ignore))
        ]
        if not visible:
            continue
        non_edit = [cand for cand in visible if "editcloze" not in cand.classes]
        return non_edit[0] if non_edit else visible[0]

    root = _select_root(qa, "#qa")
    if root is None or _is_hidden(root) or (ignore and root.closest(ignore)):
        return None
    return root


def _is_active_cloze(node: _Node, expected_ordinal: int) -> bool:
    """Return True if `node` is an active cloze aligned with 1-based `expected_ordinal`."""
    if not node.matches(_ACTIVE_CLOZE_SEL):
        return False
    raw_ord = node.attrs.get("data-ordinal", "").strip()
    if raw_ord:
        try:
            return int(raw_ord) == expected_ordinal
        except ValueError:
            return False
    return True


def _visible_active_clozes(
    root: _Node,
    *,
    answer: bool,
    expected_ordinal: int,
    ignore: str,
) -> list[_Node]:
    """Collect visible active cloze nodes inside `root` in document order."""
    found: list[_Node] = []

    def walk(cur: _Node) -> None:
        if cur.is_text or cur.tag == "template":
            return
        if ignore and cur.matches(ignore):
            return
        reveal_hidden = answer and cur.matches(".cloze-hidden")
        if not reveal_hidden and _is_hidden(cur):
            return
        if _is_active_cloze(cur, expected_ordinal):
            found.append(cur)
            return
        if cur.tag == "details" and "open" not in cur.attrs:
            summary = cur.query_selector("summary")
            if summary is not None:
                walk(summary)
            return
        for ch in cur.children:
            walk(ch)

    walk(root)
    return found


def _cloze_placeholder(node: _Node, *, ignore: str = "") -> str:
    """Extract safe placeholder token with optional Ankizin hint; never leaks solution text."""
    skip_hidden = f"{ignore}, .cloze-hidden" if ignore else ".cloze-hidden"
    label = node.query_selector(".cloze-replacer.cloze-hint")
    if node.query_selector(".cloze-hidden"):
        if label is not None and not _is_hidden(label) and not (ignore and label.closest(ignore)):
            visible = _plain_text(label, skip_selector=ignore)
        else:
            visible = _plain_text(node, skip_selector=skip_hidden)
    else:
        visible = _plain_text(node, skip_selector=ignore)
    m = _CLOZE_HINT.match(visible)
    hint = m.group(1).strip() if m else ""
    if hint and not _DOTS_ONLY.match(hint):
        return " \uE000: " + ANKIZIN_PROMPTS.get(hint, hint) + "\uE002 "
    return " \uE000 "


def _format_placeholders(text: str) -> str:
    """Format placeholder tokens identically to `read.js` / `mobile_extract.py`."""
    if "\uE000" not in text:
        return text.replace("\uE001", "").replace("\uE002", "").strip()

    m_first = _LIST_START.search(text)
    if m_first and "\uE000" not in text[: m_first.start()]:
        start = m_first.start() + (1 if text[m_first.start()] in "\n?:" else 0)
        lst = text[start:]
        count = len(_LIST_ITEM.findall(lst))
        if count and re.fullmatch(r"[\s,;.]*", _LIST_ITEM.sub("", lst)):
            word = _COUNT_WORDS[count] if count < len(_COUNT_WORDS) else str(count)
            summary = f"{word} {'Lücke' if count == 1 else 'Lücken'}"
            return (text[:start].rstrip() + "\n" + summary).strip()

    text = text.replace("\uE001", "")
    text = _ADJACENT_HINT.sub(", ", text).replace("\uE002", "")
    return text.replace("\uE000", "Lücke").strip()


def _strip_question_stem(raw_text: str, first_active_offset: int | None) -> str:
    """Omit a separate question stem before the first active cloze on full-text answers/steps.

    Keeps full sentence context for inline sentence clozes (e.g.
    `Bei Kreuzschmerz erfolgt eine {{c1::konservative}} Therapie.`) and for clozes
    inside the question stem itself, while stripping standalone Ankizin question
    stems ending with `?` before the answer section.
    """
    if first_active_offset is None or first_active_offset <= 0:
        return raw_text

    prefix = raw_text[:first_active_offset]
    cut_pos: int | None = None
    offset = 0
    for line in prefix.splitlines(keepends=True):
        offset += len(line)
        if not line.endswith(("\n", "\r")):
            continue
        cleaned = line.replace("\xa0", " ").replace("\u202f", " ").strip()
        if cleaned and _QUESTION_END_RE.search(cleaned):
            cut_pos = offset

    if cut_pos is None:
        cleaned_prefix = prefix.replace("\xa0", " ").replace("\u202f", " ").strip()
        if cleaned_prefix and _QUESTION_END_RE.search(cleaned_prefix):
            cut_pos = first_active_offset

    if cut_pos is None:
        return raw_text

    remainder = raw_text[cut_pos:].lstrip(" \t\r\n")
    return remainder if remainder else raw_text


def _collect_root_text(
    root: _Node,
    *,
    answer: bool,
    cloze_only: bool,
    expected_ordinal: int,
    ignore: str,
    active_clozes: Sequence[_Node],
    revealed_limit: int | None = None,
    active_index: dict[int, int] | None = None,
    placeholders: Sequence[str] = (),
    use_placeholders: bool = False,
    omit_question_stem: bool = False,
) -> str:
    """Walk `root` to produce question, answer, or progressive-reveal step text."""
    raw_divider = root.query_selector("#answer") if answer else None
    if raw_divider is not None and (
        not active_clozes or any(c.order > raw_divider.order for c in active_clozes)
    ):
        divider = raw_divider
    else:
        divider = None
    divider_order = divider.order if divider is not None else -1
    post_clozes = (
        [c for c in active_clozes if c.order > divider_order]
        if divider is not None
        else list(active_clozes)
    )
    only_clozes = bool(cloze_only and answer and post_clozes and revealed_limit is None)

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
    parts_len = 0
    first_active_offset: int | None = None

    def append(chunk: str) -> None:
        nonlocal parts_len
        if chunk:
            parts.append(chunk)
            parts_len += len(chunk)

    def visit(node: _Node, in_cloze: bool = False) -> None:
        nonlocal first_active_offset
        if divider is not None and node is not root:
            if not contains_divider(node) and node.order <= divider_order:
                return
        if node.is_text:
            if only_clozes and not in_cloze:
                return
            cleaned = _SOUND_PLACEHOLDER.sub(" ", node.text)
            append(re.sub(r"\s+", " ", cleaned))
            return
        if node.tag == "template":
            return
        if ignore and node.matches(ignore):
            return
        if not answer and node.matches(".cloze-hidden"):
            return
        if node.tag == "img" and _EXTERNAL_IMG_RE.match(node.attrs.get("src", "").strip()):
            return
        if answer and node.matches(".cloze-replacer"):
            return
        reveal_hidden = answer and node.matches(".cloze-hidden")
        if not reveal_hidden and _is_hidden(node):
            return

        is_active = _is_active_cloze(node, expected_ordinal)
        if is_active and first_active_offset is None:
            first_active_offset = parts_len

        if not answer and is_active:
            append(_cloze_placeholder(node, ignore=ignore))
            return

        if answer and revealed_limit is not None and active_index is not None:
            idx = active_index.get(id(node))
            if idx is not None and idx >= revealed_limit:
                placeholder = placeholders[idx] if idx < len(placeholders) else " \uE000 "
                append(placeholder)
                return

        revealed = only_clozes and not in_cloze and is_active
        if revealed:
            append("\n")
        block = _is_block(node)
        if block:
            append("\n")
        if (not answer or use_placeholders) and node.matches("ol > li"):
            append("\uE001")
        if node.tag == "details" and "open" not in node.attrs:
            summary = node.query_selector("summary")
            if summary is not None:
                visit(summary, in_cloze or revealed)
        else:
            for child in node.children:
                visit(child, in_cloze or revealed)
        if block:
            append("\n")
        if node.tag in ("td", "th"):
            append(" ")

    visit(root)
    raw = "".join(parts)
    if answer and omit_question_stem and not only_clozes:
        raw = _strip_question_stem(raw, first_active_offset)
    text = raw.strip()
    if not answer or use_placeholders:
        return _format_placeholders(text)
    return text


def _collect_single_cloze_text(cloze_node: _Node, *, ignore: str) -> str:
    """Extract only the revealed solution text inside one active cloze element."""
    parts: list[str] = []

    def visit(node: _Node) -> None:
        if node.is_text:
            cleaned = _SOUND_PLACEHOLDER.sub(" ", node.text)
            parts.append(re.sub(r"\s+", " ", cleaned))
            return
        if node.tag == "template":
            return
        if ignore and node.matches(ignore):
            return
        if node.tag == "img" and _EXTERNAL_IMG_RE.match(node.attrs.get("src", "").strip()):
            return
        if node.matches(".cloze-replacer"):
            return
        reveal_hidden = node.matches(".cloze-hidden")
        if not reveal_hidden and _is_hidden(node):
            return
        block = _is_block(node)
        if block:
            parts.append("\n")
        if node.tag == "details" and "open" not in node.attrs:
            summary = node.query_selector("summary")
            if summary is not None:
                visit(summary)
        else:
            for child in node.children:
                visit(child)
        if block:
            parts.append("\n")
        if node.tag in ("td", "th"):
            parts.append(" ")

    for child in cloze_node.children:
        visit(child)
    return "".join(parts).strip()


def _to_speech_lines(text: str, dictionary: dict[str, str]) -> list[str]:
    """Normalize text into non-empty speakable German sentences via `speech.sentences`."""
    if not text:
        return []
    return [line for line in sentences(text, dictionary) if any(ch.isalnum() for ch in line)]


def _aligned_placeholders(
    q_clozes: Sequence[_Node],
    a_clozes: Sequence[_Node],
    *,
    ignore: str,
) -> list[str]:
    """Build safe placeholders aligned 1-to-1 with `a_clozes`, never reading revealed text."""
    if len(q_clozes) == len(a_clozes):
        return [_cloze_placeholder(node, ignore=ignore) for node in q_clozes]

    placeholders: list[str] = []
    for idx, a_node in enumerate(a_clozes):
        if a_node.query_selector(".cloze-replacer.cloze-hint") is not None:
            placeholders.append(_cloze_placeholder(a_node, ignore=ignore))
        elif idx < len(q_clozes):
            placeholders.append(_cloze_placeholder(q_clozes[idx], ignore=ignore))
        else:
            placeholders.append(" \uE000 ")
    return placeholders


def prepare_card_plan(
    question_html: str,
    answer_html: str,
    *,
    card_ord: int,
    terms: dict[str, str],
    cloze_only: bool = True,
    question_selector: str = "#qa",
    answer_selector: str = "#qa",
    ignore: str = DEFAULT_IGNORE,
) -> dict[str, list] | None:
    """Prepare normalized `{'q', 'a', 'parts', 'steps'}` speech lists from rendered card HTML.

    `card_ord` is Anki's 0-based ordinal (active cloze `c{card_ord + 1}`).
    Returns `None` for orphaned/empty cloze cards with no active clozes or no speakable text.
    """
    expected_ordinal = int(card_ord) + 1
    q_qa = _parse_qa(_strip_scripts_and_styles(question_html))
    a_qa = _parse_qa(_strip_scripts_and_styles(answer_html))

    q_root = _select_ankizin_text_root(q_qa, question_selector, ignore)
    a_root = _select_ankizin_text_root(a_qa, answer_selector, ignore)
    if q_root is None and a_root is None:
        return None

    q_clozes = (
        _visible_active_clozes(q_root, answer=False, expected_ordinal=expected_ordinal, ignore=ignore)
        if q_root is not None
        else []
    )
    a_clozes = (
        _visible_active_clozes(a_root, answer=True, expected_ordinal=expected_ordinal, ignore=ignore)
        if a_root is not None
        else []
    )

    # Skip orphaned cloze cards where this ordinal has no active cloze in `#text`
    # (avoids speaking Anki's "No cloze N found on card" placeholder error).
    if not q_clozes and not a_clozes:
        return None

    q_text = (
        _collect_root_text(
            q_root,
            answer=False,
            cloze_only=False,
            expected_ordinal=expected_ordinal,
            ignore=ignore,
            active_clozes=q_clozes,
        )
        if q_root is not None
        else ""
    )
    a_text = (
        _collect_root_text(
            a_root,
            answer=True,
            cloze_only=bool(cloze_only),
            expected_ordinal=expected_ordinal,
            ignore=ignore,
            active_clozes=a_clozes,
            omit_question_stem=True,
        )
        if a_root is not None
        else ""
    )

    q_lines = _to_speech_lines(q_text, terms)
    a_lines = _to_speech_lines(a_text, terms)

    parts: list[list[str]] = []
    steps: list[list[str]] = []
    if a_root is not None and len(a_clozes) > 1:
        placeholders = _aligned_placeholders(q_clozes, a_clozes, ignore=ignore)
        active_index = {id(node): idx for idx, node in enumerate(a_clozes)}
        total = len(a_clozes)
        for idx, cloze_node in enumerate(a_clozes):
            part_text = _collect_single_cloze_text(cloze_node, ignore=ignore)
            parts.append(_to_speech_lines(part_text, terms))

            step_text = _collect_root_text(
                a_root,
                answer=True,
                cloze_only=False,
                expected_ordinal=expected_ordinal,
                ignore=ignore,
                active_clozes=a_clozes,
                revealed_limit=idx + 1,
                active_index=active_index,
                placeholders=placeholders,
                use_placeholders=(idx + 1 < total),
                omit_question_stem=True,
            )
            steps.append(_to_speech_lines(step_text, terms))

    if not q_lines and not a_lines and not any(parts) and not any(steps):
        return None

    return {
        "q": q_lines,
        "a": a_lines,
        "parts": parts,
        "steps": steps,
    }


def plan_cards(
    col,
    deck_id: int,
    *,
    due_days: int = 1,
    max_review: int = 25,
    max_new: int = 10,
    cfg: dict | None = None,
    terms: dict | None = None,
    personal=None,
) -> dict[str, dict]:
    """Select bounded upcoming/overdue learning+review and new ProjektAnkiCloze cards.

    Strictly read-only. Must be called on Anki's serialized collection thread.
    Filters suspended/buried cards, irrelevant queues, and non-`ProjektAnkiCloze`
    notetypes in SQL before applying `max_review` / `max_new` limits.
    """
    due_days = max(0, int(due_days))
    max_review = max(0, int(max_review))
    max_new = max(0, int(max_new))
    if max_review == 0 and max_new == 0:
        return {}

    if col.decks.get(int(deck_id), default=False) is None:
        return {}
    deck_ids = [int(d) for d in col.decks.deck_and_child_ids(int(deck_id))]
    if not deck_ids:
        return {}

    model_text_idx = _projekt_anki_cloze_models(col)
    if not model_text_idx:
        return {}

    mids = list(model_text_idx.keys())
    deck_placeholders = ",".join("?" for _ in deck_ids)
    mid_placeholders = ",".join("?" for _ in mids)

    selected_rows: list[tuple[int, int, int, str]] = []
    if max_review > 0:
        today = int(col.sched.today)
        day_cutoff = int(col.sched.day_cutoff)
        intraday_horizon = day_cutoff + due_days * 86400
        day_horizon = today + due_days
        review_rows = col.db.all(
            f"""
            SELECT c.id, n.mid, c.ord, n.flds
            FROM cards c
            JOIN notes n ON n.id = c.nid
            WHERE c.did IN ({deck_placeholders})
              AND n.mid IN ({mid_placeholders})
              AND (
                (c.queue = 1 AND c.due <= ?)
                OR (c.queue IN (2, 3) AND c.due <= ?)
              )
            ORDER BY
              CASE WHEN c.queue = 1 THEN 0 ELSE 1 END ASC,
              c.due ASC,
              CASE WHEN c.queue = 3 THEN 0 ELSE 1 END ASC,
              c.ivl ASC,
              c.id ASC
            LIMIT ?
            """,
            *deck_ids,
            *mids,
            intraday_horizon,
            day_horizon,
            max_review,
        )
        selected_rows.extend(
            (int(cid), int(mid), int(ord_), str(flds))
            for cid, mid, ord_, flds in review_rows
        )

    if max_new > 0:
        new_rows = col.db.all(
            f"""
            SELECT c.id, n.mid, c.ord, n.flds
            FROM cards c
            JOIN notes n ON n.id = c.nid
            WHERE c.did IN ({deck_placeholders})
              AND n.mid IN ({mid_placeholders})
              AND c.queue = 0
            ORDER BY c.due ASC, c.id ASC
            LIMIT ?
            """,
            *deck_ids,
            *mids,
            max_new,
        )
        selected_rows.extend(
            (int(cid), int(mid), int(ord_), str(flds))
            for cid, mid, ord_, flds in new_rows
        )

    if not selected_rows:
        return {}

    cfg_map = cfg or {}
    base_terms: dict[str, str] = {}
    if isinstance(cfg_map.get("pronunciation"), dict):
        base_terms.update(cfg_map["pronunciation"])
    if terms:
        base_terms.update(terms)
    merged_terms, _personal_ok = resolve_terms(base_terms, personal)

    cloze_only = bool(cfg_map.get("cloze_only", True))
    ignore = cfg_map.get("ignore") or DEFAULT_IGNORE
    question_selector = cfg_map.get("question_selector") or "#qa"
    answer_selector = cfg_map.get("answer_selector") or "#qa"

    planned: dict[str, dict] = {}
    for cid, mid, card_ord, flds in selected_rows:
        text_idx = model_text_idx.get(mid, 0)
        fields = flds.split("\x1f")
        if text_idx >= len(fields):
            continue
        raw_text = fields[text_idx]
        key = _resolve_card_key(raw_text, card_ord)
        if not key or key in planned:
            continue

        card = col.get_card(cid)
        rendered = card.render_output()
        entry = prepare_card_plan(
            rendered.question_text,
            rendered.answer_text,
            card_ord=int(card.ord),
            terms=merged_terms,
            cloze_only=cloze_only,
            question_selector=question_selector,
            answer_selector=answer_selector,
            ignore=ignore,
        )
        if entry is not None:
            planned[key] = entry

    return planned
