"""Reads an EPUB and returns what should be said aloud, chapter by chapter.

Uses only the standard library, so it can be tested without Kokoro.

Everything in the book is read, in its own order, except:
  - pages that are not the story: contents, copyright, index, glossary, notes, acknowledgments
  - footnotes, the small numbers that point to them, and printed page numbers
  - text that the book's style sheet hides
Each page that is left out is returned with the reason, so nothing disappears in silence.
"""
import hashlib, posixpath, re, string, zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import unquote

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
INLINE = {"a", "abbr", "acronym", "b", "bdi", "bdo", "big", "cite", "code", "data", "del", "dfn", "em", "font", "i",
          "ins", "kbd", "label", "mark", "q", "rb", "ruby", "s", "samp", "small", "span", "strike", "strong", "sub",
          "sup", "time", "tt", "u", "var", "wbr"}
NEVER = {"head", "script", "style", "template", "noscript", "rt", "rp", "svg", "math", "audio", "video", "object",
         "iframe", "select", "button"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}

# Pages left out by their title, in English and French.
BACK = {
    "glossary", "references", "acknowledgments", "acknowledgements", "about the author", "about the authors",
    "copyright", "notes", "endnotes", "footnotes", "index", "bibliography", "contents", "table of contents",
    "glossaire", "références", "remerciements", "à propos de l'auteur", "à propos de l'autrice", "bibliographie",
    "table des matières", "sommaire", "du même auteur", "de la même autrice", "notes de bas de page",
}
NOTE_TYPES = {"footnote", "footnotes", "endnote", "endnotes", "rearnote", "rearnotes",
              "doc-footnote", "doc-endnote", "doc-endnotes"}
PAGE_TYPES = {"pagebreak", "page-list", "doc-pagebreak", "doc-pagelist"}
REF_TYPES = {"noteref", "doc-noteref", "doc-backlink", "backlink"}
TOC_TYPES = {"toc", "landmarks", "loi", "lot", "doc-toc"}
NOTE_MARK = re.compile(r"^[\[(]?(\d{1,4}|[ivxl]{1,6}|[a-z]|[*†‡§¶]+)[\])]?\.?$")
NOTE_SYMBOL = re.compile(r"^([\[(]\d{1,4}[\])]|[*†‡§¶]+)$")
AFTER_WORDS = ".,;:!?…\"'”’»)"
RAISED = re.compile(rf"(?<=[{re.escape(AFTER_WORDS)}])[¹²³⁰⁴-⁹]+")
LEGAL = [re.compile(p, re.I) for p in (
    r"\bISBN\b", r"©|\(c\)|\bcopyright\b", r"all rights reserved|tous droits réservés",
    r"library of congress|british library|dépôt légal", r"first (published|edition)|published by|publié par")]

DATE_ONLY = re.compile(r"^(\d{1,2} \w+ \d+)")          # "15 May 2975, 11:03:17.154 UTC" -> "15 May 2975"
COORD = re.compile(r"CST\s*$")                         # "23 387 025 000 000 CST" -> not read
NUMBERED = re.compile(r"^(chapter|part|book|section|act|scene|chapitre|partie|livre|tome|acte|scène)\s+(\S+)$", re.I)
ROMAN = re.compile(r"^(?=[IVXLC])(C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})$")


class Node:
    __slots__ = ("tag", "attrs", "kids")

    def __init__(self, tag, attrs=()):
        self.tag, self.attrs, self.kids = tag, dict(attrs), []

    def types(self):
        """The values of epub:type and role."""
        return set(f'{self.attrs.get("epub:type") or ""} {self.attrs.get("role") or ""}'.lower().split())


class _Tree(HTMLParser):
    """A small tree. Closing tags that are missing or in the wrong order do not lose text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root")
        self.open = [self.root]

    def handle_starttag(self, tag, attrs):
        tag = tag.rpartition(":")[2]
        # HTML closes a paragraph by itself when the next block starts
        if self.open[-1].tag == "p" and tag not in INLINE and tag not in VOID and tag not in NEVER:
            self.open.pop()
        n = Node(tag, attrs)
        self.open[-1].kids.append(n)
        if tag not in VOID:
            self.open.append(n)

    def handle_startendtag(self, tag, attrs):
        self.open[-1].kids.append(Node(tag.rpartition(":")[2], attrs))

    def handle_endtag(self, tag):
        tag = tag.rpartition(":")[2]
        for i in range(len(self.open) - 1, 0, -1):
            if self.open[i].tag == tag:
                del self.open[i:]
                return

    def handle_data(self, data):
        self.open[-1].kids.append(data)


def parse(html):
    t = _Tree()
    t.feed(html)
    t.close()
    return t.root


def css_rules(css):
    """The rules of a style sheet that show or hide something: [(tag, id, classes, weight, hides)].

    Only the last part of a selector is looked at. A rule with more parts than that never hides, so
    a selector that is too complicated here can't take text away.
    """
    css = re.sub(r"/\*.*?\*/", " ", css, flags=re.S)
    css = re.sub(r"@[\w-]+[^{};]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}|@[^{};]*;", " ", css)     # @media print and others
    rules = []
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        shown = re.findall(r"(?:^|;)\s*display\s*:\s*([\w-]+)\s*(!\s*important)?", body, re.I)
        if not shown:
            continue
        hides = shown[-1][0].lower() == "none"
        for sel in selectors.split(","):
            *before, last = re.split(r"[\s>+~]+", sel.strip())
            m = re.fullmatch(r"([a-zA-Z][\w-]*|\*)?((?:[.#][\w-]+)*)", last)
            if not m or not last or (before and hides):
                continue
            names = re.findall(r"([.#])([\w-]+)", m[2])
            ids, classes = [n for c, n in names if c == "#"], {n for c, n in names if c == "."}
            tag = None if m[1] in (None, "*") else m[1].lower()
            weight = (bool(shown[-1][1]), len(ids), len(classes) + len(before), tag is not None, len(rules))
            rules.append((tag, ids[0] if ids else None, classes, weight, hides))
    return rules


def hide(root, rules):
    """Marks what the style sheet hides, so that it is not read. Returns the number of characters.

    A hidden title is still read if the page shows no other: a picture often takes its place.
    """
    def hidden(n):
        own = re.findall(r"(?:^|;)\s*display\s*:\s*([\w-]+)", n.attrs.get("style") or "", re.I)
        if own:
            return own[-1].lower() == "none"
        mine = set((n.attrs.get("class") or "").split())
        hits = [(weight, hides) for tag, i, classes, weight, hides in rules
                if tag in (None, n.tag) and i in (None, n.attrs.get("id")) and classes <= mine]
        return max(hits)[1] if hits else False

    gone, titles, shown_title = [], [], False

    def visit(n):
        nonlocal shown_title
        if n.tag in NEVER or "hidden" in n.attrs:
            return
        if n.tag not in ("root", "html", "body") and hidden(n):
            (titles if n.tag in HEADINGS else gone).append(n)
            return
        if n.tag in HEADINGS and has_words(clean(raw_text(n))):
            shown_title = True
        for k in n.kids:
            if isinstance(k, Node):
                visit(k)

    visit(root)
    if shown_title:
        gone += titles
    for n in gone:
        n.attrs["hidden"] = ""
    return sum(len(clean(raw_text(n))) for n in gone)


def walk(node):
    yield node
    for k in node.kids:
        if isinstance(k, Node):
            yield from walk(k)


def raw_text(node):
    return "".join(k if isinstance(k, str) else raw_text(k) for k in node.kids)


def clean(t):
    t = re.sub("[\u00ad\u200b\u200c\u200d\u2060\ufeff]", "", t)      # soft hyphens and invisible marks
    return re.sub(r"\s+", " ", RAISED.sub("", t)).strip()


def has_words(t):
    return any(c.isalnum() for c in t)


# --------------------------------------------------------------------------- one page
def is_note_link(node, in_sup=False):
    """A link such as a small raised 1, [1] or *, that points to a note."""
    if node.tag != "a":
        return False
    if node.types() & REF_TYPES:
        return True
    if "#" not in (node.attrs.get("href") or ""):
        return False
    t = clean(raw_text(node))
    raised = in_sup or any(n.tag == "sup" for n in walk(node))
    return bool(NOTE_SYMBOL.match(t) or (raised and NOTE_MARK.match(t)))


def note_targets(node, name, in_sup=False):
    """(file, id) of each place that a note number points to."""
    out = set()
    if is_note_link(node, in_sup):
        path, _, frag = node.attrs.get("href", "").partition("#")
        path = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(path))) if path else name
        if frag:
            out.add((path, unquote(frag)))
    for k in node.kids:
        if isinstance(k, Node):
            out |= note_targets(k, name, in_sup or node.tag == "sup")
    return out


def starts_with_target(node, ids):
    """True if one of the ids is on the block itself, or on the first thing in it."""
    while True:
        if node.attrs.get("id") in ids or (node.tag == "a" and node.attrs.get("name") in ids):
            return True
        kids = [k for k in node.kids if isinstance(k, Node) or k.strip()]
        if not kids or isinstance(kids[0], str):
            return False
        if kids[0].tag not in INLINE and node.tag not in ("li", "dd", "dt", "aside", "div"):
            return False
        node = kids[0]


def blocks(root, note_ids=frozenset()):
    """The page as a list of ("h1".."h6", text), ("text", text) and ("break", "") in reading order."""
    out, line = [], []

    def flush(kind="text"):
        t = clean("".join(line))
        line.clear()
        if has_words(t):
            out.append((kind, t))
        elif t and kind == "text" and len(t) <= 20:      # * * *
            out.append(("break", ""))

    def visit(node, kind, in_sup):
        if node.tag in NEVER or "hidden" in node.attrs:
            return
        types = node.types()
        if types & (NOTE_TYPES | PAGE_TYPES | TOC_TYPES) or is_note_link(node, in_sup):
            return
        if node.tag == "br":
            # <h1>Chapter 1<br/>The Pier</h1>
            line.append(": " if kind in HEADINGS and is_number_only(clean("".join(line))) else " ")
            return
        if node.tag == "hr":
            flush(kind)
            out.append(("break", ""))
            return
        if node.tag == "sup" and all(isinstance(k, Node) and is_note_link(k, True) for k in node.kids
                                     if isinstance(k, Node) or k.strip(" ,\n")):
            return
        if node.tag == "sup" and NOTE_MARK.match(clean(raw_text(node))):
            before = "".join(line).rstrip()[-1:]
            if before and before in AFTER_WORDS:       # a note number without a link
                return
            if before.isdigit():                       # 10 to the 6 is not 106
                line.append(" ")
        block = node.tag not in INLINE and node.tag not in VOID
        if block:
            if (note_ids and node.tag not in ("root", "html", "body", "section", "article", "main")
                    and starts_with_target(node, note_ids) and len(clean(raw_text(node))) < 3000):
                return
            flush(kind)
            if node.tag in HEADINGS:
                kind = node.tag
        for k in node.kids:
            if isinstance(k, str):
                line.append(k)
            else:
                visit(k, kind, in_sup or node.tag == "sup")
        if block:
            flush(kind)

    visit(root, "text", False)
    flush()
    return out


# --------------------------------------------------------------------------- titles
def roman(t):
    m = ROMAN.match(t)
    if not m:
        return None
    vals = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}
    n = [vals[c] for c in t]
    return sum(-v if v < max(n[i:]) else v for i, v in enumerate(n))


def title_case(t):
    """CHAPTER IV -> Chapter IV. Other titles stay as they are."""
    if not t.isupper() or not has_words(t) or ROMAN.match(t):
        return t
    return " ".join(w if i and ROMAN.match(w.strip(".:,")) else string.capwords(w)
                    for i, w in enumerate(t.split()))


def spoken_title(t):
    """What to say for a title: "Chapter IV: The Sea" -> "Chapter 4. The Sea." """
    first, sep, rest = t.partition(":")
    m = NUMBERED.match(first.rstrip(". "))
    if m and roman(m[2]):
        first = f"{m[1]} {roman(m[2])}"
    elif roman(t.rstrip(". ")):
        first, sep = str(roman(t.rstrip(". "))), ""
    t = f"{first.strip()}. {rest.strip()}" if sep and NUMBERED.match(first.strip()) else first + sep + rest
    return t if t[-1:] in ".!?…" else t.rstrip(",:; ") + "."


def is_number_only(t):
    t = t.rstrip(". ")
    return bool(NUMBERED.match(t) or roman(t) or t.isdigit())


# --------------------------------------------------------------------------- the book
def read_epub(path):
    """(metadata, [(file name, html, manifest properties, style sheets)]) in reading order."""
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        container = ET.fromstring(z.read("META-INF/container.xml"))
        opf = next(e.get("full-path") for e in container.iter() if e.tag.endswith("rootfile"))
        pkg = ET.fromstring(z.read(opf))

        def first(tag):
            return next((clean(e.text or "") for e in pkg.iter() if e.tag.rpartition("}")[2] == tag and e.text), "")
        meta = {"title": first("title") or "Book", "author": first("creator")}
        items = {e.get("id"): e for e in pkg.iter() if e.tag.rpartition("}")[2] == "item"}
        pages = []
        for ref in (e for e in pkg.iter() if e.tag.rpartition("}")[2] == "itemref"):
            item = items.get(ref.get("idref"))
            if item is None or "html" not in (item.get("media-type") or "html"):
                continue
            name = posixpath.normpath(posixpath.join(posixpath.dirname(opf), unquote(item.get("href", ""))))
            if name not in names:
                continue
            data = z.read(name)
            enc = re.search(rb"""encoding=["']([\w-]+)""", data[:200])
            try:
                html = data.decode(enc[1].decode() if enc else "utf-8")
            except (LookupError, UnicodeDecodeError):
                html = data.decode("utf-8", "replace")
            css = []
            for link in re.findall(r"<link\b[^>]*>", html, re.I):
                href = re.search(r"""\bhref\s*=\s*["']([^"']+)""", link)
                sheet = href and posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(href[1])))
                if sheet in names and re.search(r"stylesheet", link, re.I) and not re.search(r"\balternate\b", link, re.I):
                    css.append(z.read(sheet).decode("utf-8", "replace"))
            css += re.findall(r"<style\b[^>]*>(.*?)</style>", html, re.S | re.I)
            pages.append((name, html, (item.get("properties") or "").split(), "\n".join(css)))
    return meta, pages


def link_share(root):
    """How much of a page is links to other places in the book."""
    def linked(n):
        if n.tag == "a" and n.attrs.get("href"):
            return len(clean(raw_text(n)))
        return sum(linked(k) for k in n.kids if isinstance(k, Node))
    body = next((n for n in walk(root) if n.tag == "body"), root)
    return linked(body) / max(1, len(clean(raw_text(body))))


def letters(t):
    return "".join(c for c in t.lower() if c.isalnum())


def why_not(meta, root, props, found, include_back):
    """The reason to leave a page out, or None. "title" means: say only the title and the author."""
    text = " ".join(t for k, t in found if k != "break")
    if not text:
        return "no text"
    if "nav" in props or any(n.types() & {"toc", "doc-toc"} for n in walk(root)) or link_share(root) > 0.6:
        return "table of contents"
    heads = [t for k, t in found if k != "text" and k != "break"]
    if heads and letters(heads[0]) in {letters(b) for b in BACK}:
        return None if include_back else heads[0].lower()
    marks = sum(bool(r.search(text)) for r in LEGAL)
    if (marks >= 2 and len(text) < 8000) or (marks and len(text) < 600 and not heads):
        return "title"
    title, author = letters(meta["title"]), letters(meta["author"])
    page = letters(text)
    if len(text) < 200 and title and title in page and len(page) <= len(title) + len(author) + 60 \
            and not any(k == "text" and re.search(r"[.!?…]$", t) and letters(t) not in (title, author)
                        for k, t in found):
        return "title"
    return None


def load_tracks(path, include_back=False):
    """(metadata, tracks, left out).

    A track has a "title", for the chapter list, and "parts": ("head" | "text" | "break", what to say).
    "left out" is a list of (file name, reason, number of characters).
    """
    meta, pages = read_epub(path)
    trees = [(name, parse(html), props) for name, html, props, _ in pages]
    unseen, rules = {}, {}
    for (name, root, _), (_, _, _, css) in zip(trees, pages):
        if css not in rules:
            rules[css] = css_rules(css)
        unseen[name] = hide(root, rules[css])
    targets = set()
    for name, root, _ in trees:
        targets |= note_targets(root, name)
    tracks, left_out, titled = [], [], False
    for name, root, props in trees:
        found = blocks(root, frozenset(i for f, i in targets if f == name))
        reason = why_not(meta, root, props, found, include_back)
        size = sum(len(t) for _, t in found)
        if unseen[name] and (not reason or reason == "no text"):
            left_out.append((name, "hidden by the book's style", unseen[name]))
        if reason == "title" and not titled:
            titled = True
            card = meta["title"] + (f". By {meta['author']}" if meta["author"] else "") + "."
            tracks.append({"title": "Title", "parts": [("text", card)]})
        if reason:
            if reason != "no text":
                left_out.append((name, "title or copyright page" if reason == "title" else reason, size))
            continue
        parts, names = [], []
        for kind, text in found:
            if kind == "break":
                if parts and parts[-1][0] != "break":
                    parts.append(("break", ""))
                continue
            if kind == "text":
                parts.append(("text", text))
                continue
            if kind in ("h4", "h5", "h6"):
                if COORD.search(text):
                    continue
                m = DATE_ONLY.match(text)
                text = m[1] if m else text
            else:
                text = title_case(text)
                if not any(k == "text" for k, _ in parts):
                    names.append(text)
            parts.append(("head", spoken_title(text)))
        while parts and parts[-1][0] == "break":
            parts.pop()
        if not parts:
            continue
        title = names[0] if names else f"Section {len(tracks) + 1}"
        if len(names) > 1 and is_number_only(names[0]):
            title = f"{names[0].rstrip('. ')}: {names[1]}"
        tracks.append({"title": title, "parts": parts})
    return meta, tracks, left_out


def fingerprint(track, *settings):
    """Changes when the words or the voice change, so an old recording is never used for new text."""
    return hashlib.sha256(repr((track["parts"], settings)).encode()).hexdigest()[:8]
