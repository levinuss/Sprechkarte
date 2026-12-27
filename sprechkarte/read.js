({marker, side, selector, ignore, readPrompt = true, clozeOnly = true, promptOnly = false}) => {
    const qa = document.getElementById("qa");
    if (!qa || !qa.querySelector('[data-sprechkarte="' + marker + '"]')) return null;
    if (window.sprechkarteObserver && window.sprechkarteMarker !== marker) {
        window.sprechkarteObserver.disconnect();
        window.sprechkarteObserver = null;
    }
    if (getComputedStyle(qa).opacity === "0") return "";
    let root = qa.matches(selector) ? qa : qa.querySelector(selector);
    if (!root || !root.getClientRects().length || root.closest(ignore)) return "";
    // ProjektAnki puts the timer, source controls and hints outside the card text.
    if (root === qa && qa.querySelector("#header-container") && qa.querySelector("#container-buttons"))
        root = [...qa.querySelectorAll("#container-content #text")]
            .find(el => el.getClientRects().length && getComputedStyle(el).visibility === "visible") || root;
    const isAnswer = side === "answer";
    // Anki marks only the current deletion with .cloze. Other indices use
    // .cloze-inactive. Walk from the root to respect hidden parent elements.
    const active = ".cloze:not(.cloze-inactive)";
    const isShown = el => {
        for (let cur = el; cur && cur !== root.parentElement; cur = cur.parentElement) {
            if (cur.matches(ignore)) return false;
            if (cur !== root && cur.parentElement?.matches("details:not([open])") && !cur.matches("summary")) return false;
            const css = getComputedStyle(cur);
            if (css.display === "none" || css.visibility !== "visible" || css.opacity === "0") return false;
            if (cur === root) break;
        }
        return true;
    };
    const hasHidden = el =>
        (el.matches(".cloze-hidden") && el.textContent.trim().length > 0) ||
        [...el.querySelectorAll(".cloze-hidden")].some(h => h.textContent.trim().length > 0);
    const allActive = [
        ...(root.matches(active) ? [root] : []),
        ...root.querySelectorAll(active),
    ].filter(isShown);
    const rawDivider = isAnswer ? root.querySelector("#answer") : null;
    const afterDivider = el => Boolean(rawDivider.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING);
    // Keep #answer for ordinary non-cloze cards and for cloze templates that
    // repeat FrontSide before #answer and render revealed clozes after it.
    // Ignore #answer when active clozes appear only before it (e.g. {{cloze:Text}}<hr id="answer">{{Extra}}).
    const divider = rawDivider && (!allActive.length || allActive.some(afterDivider)) ? rawDivider : null;
    const clozes = divider ? allActive.filter(afterDivider) : allActive;
    const onlyClozes = Boolean(clozeOnly && isAnswer && clozes.length);
    // These are prompts in Ankizin. Outside a hint they can mean other things.
    const prompts = new Map(Object.entries({
        "Di.": "Diagnose oder Diagnostik", "Ko.": "Komplikation", "Lok.": "Lokalisation",
        "PPh.": "Pathophysiologie", "Sympt.": "Symptom", "Th.": "Therapie",
        "Ind.": "Indikation", "Ät.": "Ätiologie", "Path.": "Pathologie", "Pg.": "Pathogenese",
        "h": "Stunden", "s": "Sekunden", "g": "Gramm", "↔": "unverändert", "Prg.": "Prognose", "+/-": "plus oder minus",
        "↑/↓": "erhöht oder erniedrigt", "↓/↑": "erniedrigt oder erhöht",
        "↑ / ↓ / ↔": "erhöht, erniedrigt oder unverändert",
        "Ja / Nein": "ja oder nein", "eine / keine": "eine oder keine"
    }));
    function placeholder(node) {
        // Only the visible bracketed hint is safe to read. Anki stores
        // the unrevealed solution in data-cloze, even on the question.
        const label = node.querySelector(".cloze-replacer.cloze-hint");
        const visible = (node.querySelector(".cloze-hidden")
            ? (label && isShown(label) ? label.innerText : "")
            : node.innerText).replace(/\s+/g, " ").trim();
        const hint = visible.match(/^\[(.*)\]$/)?.[1].trim();
        if (hint && !/^[. …]+$/.test(hint)) {
            return " \uE000: " + (prompts.get(hint) || hint) + "\uE002 ";
        }
        return " \uE000 ";
    }
    function format(text) {
        if (!text.includes("\uE000")) return text.replaceAll("\uE001", "").trim();
        // Keep actual clozes distinct from the literal word "Lücke". Only
        // collapse an entire numbered list, never a suffix of a mixed list.
        const first = text.search(/(?:^|[\n?:])\s*(?:①|1[.)]|\(1\)|\uE001)/);
        if (first >= 0 && !text.slice(0, first).includes("\uE000")) {
            const start = first + (/[\n?:]/.test(text[first]) ? 1 : 0);
            const list = text.slice(start);
            const item = /(?:[①-⑳]|\d+[.)]|\(\d+\)|\uE001)\s*\uE000/g;
            const count = (list.match(item) || []).length;
            if (count && /^[\s,;.]*$/.test(list.replace(item, ""))) {
                const numbers = ["", "eine", "zwei", "drei", "vier", "fünf", "sechs",
                    "sieben", "acht", "neun", "zehn", "elf", "zwölf"];
                const summary = (numbers[count] || count) + (count === 1 ? " Lücke" : " Lücken");
                return (text.slice(0, start).trimEnd() + "\n" + summary).trim();
            }
        }
        return text.replaceAll("\uE001", "")
            .replace(/\uE002[ \t]+(?=\uE000)/g, ", ")
            .replaceAll("\uE002", "")
            .replaceAll("\uE000", "Lücke").trim();
    }
    function collect(startNode, {asAnswer, onlyActive, useDivider, placeholders, inCloze = false}) {
        const parts = [];
        const activeDivider = useDivider ? divider : null;
        let beforeFirst = true;
        function visit(node, insideCloze) {
            if (asAnswer && !onlyActive && beforeFirst && node === clozes[0]) {
                // Keep the sentence around an inline cloze, skip a separate question.
                beforeFirst = false;
                const prefix = parts.join("");
                parts.splice(0, parts.length, prefix.slice(prefix.lastIndexOf("?") + 1));
            }
            if (activeDivider && node !== startNode && !node.contains(activeDivider) &&
                !(activeDivider.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING)) return;
            if (node.nodeType === Node.TEXT_NODE) {
                if (onlyActive && !insideCloze) return;
                parts.push(node.data.replace(/\s+/g, " "));
                return;
            }
            if (node.nodeType !== Node.ELEMENT_NODE || node.matches(ignore)) return;
            if (node.matches(".cloze-hidden")) return;
            if (asAnswer && node.matches(".cloze-replacer")) return;
            const css = getComputedStyle(node);
            if (css.display === "none" || css.visibility !== "visible" || css.opacity === "0") return;
            if (!asAnswer && node.matches(active)) {
                parts.push(placeholder(node));
                return;
            }
            const revealed = onlyActive && !insideCloze && node.matches(active);
            if (revealed) parts.push("\n");
            const block = /^(block|list-item|table-row|flex|grid)$/.test(css.display) || node.matches("br,hr");
            if (block) parts.push("\n");
            if ((!asAnswer || placeholders) && node.matches("ol > li")) parts.push("\uE001");
            if (node.matches("details:not([open])")) {
                const summary = node.querySelector("summary");
                if (summary) visit(summary, insideCloze || revealed);
            } else node.childNodes.forEach(child => visit(child, insideCloze || revealed));
            if (asAnswer && placeholders && node.matches(active) && hasHidden(node)) {
                parts.push(placeholder(node));
            }
            if (block) parts.push("\n");
            if (node.matches("td,th")) parts.push(" ");
        }
        visit(startNode, inCloze);
        return parts.join("").trim();
    }
    const prompt = () => format(collect(root, {
        asAnswer: false,
        onlyActive: false,
        useDivider: true,
        placeholders: false,
    }));
    // Ankizin changes the current answer in place, without a reviewer hook.
    // Observe only the affected clozes. Never inspect hidden answer text.
    if (isAnswer && clozes.some(hasHidden)) {
        const visible = el => collect(el, {
            asAnswer: true,
            onlyActive: false,
            useDivider: false,
            placeholders: false,
            inCloze: true,
        }).replace(/\s+/g, " ").trim();
        const before = clozes.map(visible);
        window.sprechkarteObserver?.disconnect();
        if (promptOnly) {
            return readPrompt && clozes.every(hasHidden) && !before.some(Boolean)
                ? prompt() : {skip: true};
        }
        const observer = new MutationObserver(() => {
            if (!qa.querySelector('[data-sprechkarte="' + marker + '"]')) {
                observer.disconnect();
                return;
            }
            const changes = [];
            clozes.forEach((el, i) => {
                if (!el.isConnected) return;
                const now = visible(el);
                if (now.length > before[i].length && now.startsWith(before[i]))
                    changes.push(now.slice(before[i].length).trim());
                before[i] = now;
            });
            if (!changes.length) return;
            const spoken = clozeOnly || clozes.some(hasHidden)
                ? changes.join("\n")
                : format(collect(root, {
                    asAnswer: true,
                    onlyActive: false,
                    useDivider: true,
                    placeholders: true,
                }));
            if (spoken) pycmd("sprechkarte-reveal:" + marker + ":" + spoken);
        });
        for (const el of clozes) observer.observe(el, {
            childList: true,
            subtree: true,
            characterData: true,
            attributes: true,
            attributeFilter: ["class", "style", "hidden"],
        });
        window.sprechkarteMarker = marker;
        window.sprechkarteObserver = observer;
        if (!before.some(Boolean)) {
            // Auto-flip hides the front before Anki can read it.
            if (!readPrompt) return {waiting: true};
            return prompt();
        }
        return format(collect(root, {
            asAnswer: true,
            onlyActive: true,
            useDivider: true,
            placeholders: false,
        }));
    }
    if (promptOnly) return {skip: true};
    const text = collect(root, {
        asAnswer: isAnswer,
        onlyActive: onlyClozes,
        useDivider: isAnswer,
        placeholders: false,
    });
    return isAnswer ? text : format(text);
}
