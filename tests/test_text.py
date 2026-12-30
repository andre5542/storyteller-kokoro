#!/usr/bin/env python
"""Tests of book_text.py on small made-up books. Run: python -I tests/test_text.py"""
import os, sys, tempfile, zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from book_text import fingerprint, load_tracks

LONG = "The lamp at the end of the pier had been dark for nine days, and nobody in the harbor would say why. " * 4


def book(*pages, title="Harbor Lights", author="Mock Author", nav=None, css=""):
    """Each page is the inside of <body>. Returns the path of the EPUB."""
    path = os.path.join(tempfile.mkdtemp(), "b.epub")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                   '<rootfile full-path="OEBPS/c.opf"/></rootfiles></container>')
        items = "".join(f'<item id="p{i}" href="t/p{i}.xhtml" media-type="application/xhtml+xml"'
                        f'{" properties=" + chr(34) + "nav" + chr(34) if i == nav else ""}/>' for i in range(len(pages)))
        z.writestr("OEBPS/c.opf", '<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   f'<metadata><dc:title>{title}</dc:title><dc:creator>{author}</dc:creator></metadata>'
                   f'<manifest>{items}</manifest><spine>'
                   + "".join(f'<itemref idref="p{i}"/>' for i in range(len(pages))) + '</spine></package>')
        z.writestr("OEBPS/s/main.css", css)
        link = '<link rel="stylesheet" type="text/css" href="../s/main.css"/>' if css else ""
        for i, p in enumerate(pages):
            z.writestr(f"OEBPS/t/p{i}.xhtml", '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" '
                       f'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>x</title>{link}</head><body>{p}</body></html>')
    return path


def said(*pages, **kw):
    """One list of spoken texts for each track; None is a scene break."""
    back = kw.pop("include_back", False)
    return [[t if k != "break" else None for k, t in tr["parts"]] for tr in load_tracks(book(*pages, **kw), back)[1]]


def same(got, want, what):
    print(("PASS " if got == want else "FAIL ") + what)
    if got != want:
        sys.exit(f"   got  {got}\n   want {want}")


L = LONG.strip()
same(said(f"<h1>Chapter 1</h1><h2>The Pier</h2><p>{LONG}</p>"), [["Chapter 1.", "The Pier.", L]], "the second title is read")
same(load_tracks(book(f"<h1>CHAPTER IV</h1><h2>THE PIER</h2><p>{LONG}</p>"))[1][0]["title"], "Chapter IV: The Pier",
     "the chapter list shows the number and the name")
same(said(f"<h1>I</h1><p>{LONG}</p><h2>II</h2><p>Later.</p>"), [["1.", L, "2.", "Later."]],
     "titles in the middle of a page are read where they stand")
same(said(f"<h1>Who Lit It?</h1><p>{LONG}</p>"), [["Who Lit It?", L]], "a title keeps its own question mark")
same(said(f"<h1>Chapter 1: Don't</h1><p>{LONG}</p>"), [["Chapter 1. Don't.", L]], "a title with a colon")

same(said(f"<h1>Chapter 1<br/>The Pier</h1><p>{LONG}</p>"), [["Chapter 1. The Pier.", L]], "a title on two lines")

same(said(f"<div>{LONG}</div><div class='x'>In a <i>div</i>.</div><ul><li>One</li><li><p>Two</p></li></ul>"
          "<blockquote>Quoted.<p>Again.</p></blockquote><table><tr><td>A</td><td>B</td></tr></table>loose"),
     [[L, "In a div.", "One", "Two", "Quoted.", "Again.", "A", "B", "loose"]], "text outside paragraphs is read, once")
same(said("<h1>Chapter 9</h1><p>He never came back.</p>"), [["Chapter 9.", "He never came back."]], "a short chapter is read")
same(said("<h1>Part Two</h1>", f"<p>{LONG}</p>"), [["Part Two."], [L]], "a page with only a title is read")
same(said("<p><i>For my mother.</i></p>", f"<p>{LONG}</p>"), [["For my mother."], [L]], "a dedication is read")

same(said('<p><span class="drop">T</span>he sea, the <b>sea</b>.<br/>Next line. mid\u00addle</p>'),
     [["The sea, the sea. Next line. middle"]], "a big first letter does not split the word")
same(said(f"<p>{LONG}</p><p>* * *</p><p>Later.</p><hr/>"), [[L, None, "Later."]], "a scene break is a pause, not words")
same(said("<p>Unclosed one<p>Unclosed two<div>Three</div>"), [["Unclosed one", "Unclosed two", "Three"]], "missing closing tags")

same(said('<p>Dark<sup><a href="#n1">1</a></sup> and cold<a href="#n2"><sup>2</sup></a>, she said.<a href="n.xhtml#x">[3]</a> '
          'So<a epub:type="noteref" href="#n4">4</a>. End.<sup>5</sup> Fin.⁶</p>'
          '<aside epub:type="footnote" id="n1">Note one.</aside><p id="n2"><a href="#r2">2</a> Note two.</p>'
          '<p><a id="n4"></a>4. Note four.</p>'),
     [["Dark and cold, she said. So. End. Fin."]], "footnotes and their numbers are not read")
same(said('<p>About m<sup>2</sup>, 10<sup>6</sup> and the 2<sup>nd</sup> <a href="#z">chapter 2</a>.</p><p id="z">Stays.</p>'),
     [["About m2, 10 6 and the 2nd chapter 2.", "Stays."]], "other raised text and other links stay")
same(said(f'<p>{LONG}<sup><a id="r1" href="p1.xhtml#n1">1</a></sup></p>',
          f'<h2>After</h2><p>{LONG}</p><p><sup><a id="n1" href="p0.xhtml#r1">1</a></sup> The note.</p>'),
     [[L], ["After.", L]], "a note in another file is not read, and the paragraph it belongs to is")
same(said('<p>One <span epub:type="pagebreak" id="p5">5</span>two<span role="doc-pagebreak">6</span>.</p>'), [["One two."]],
     "printed page numbers are not read")

legal = "<p>Copyright © 2020 Mock Author. All rights reserved. ISBN 1234.</p>"
same(said('<img src="cover.jpg"/>', "<h1>Harbor Lights</h1><p>Mock Author</p>", legal, f"<h1>Chapter 1</h1><p>{LONG}</p>"),
     [["Harbor Lights. By Mock Author."], ["Chapter 1.", L]], "the title and the author are said once")
same(said(f"<p>{LONG} He owned the copyright. {LONG}</p>"), [[f"{L} He owned the copyright. {L}"]],
     "a chapter that uses the word copyright is read")
links = "".join(f'<li><a href="p{i}.xhtml">Chapter {i}</a></li>' for i in range(9))
same(said(f"<h1>Contents</h1><ol>{links}</ol>", f"<ol>{links}</ol>", f"<nav epub:type='toc'><ol>{links}</ol></nav>",
          f"<p>{LONG}</p>", nav=2), [[L]], "contents pages are not read")
pages = (f"<h1>Chapter 1</h1><p>{LONG}</p>", f"<h1>GLOSSARY</h1><p>{LONG}</p>", f"<h1>Remerciements</h1><p>{LONG}</p>")
same(said(*pages), [["Chapter 1.", L]], "the glossary and the thanks are not read")
same(len(said(*pages, include_back=True)), 3, "--include-back reads them")
same([(n, w) for n, w, _ in load_tracks(book(*pages))[2]],
     [("OEBPS/t/p1.xhtml", "glossary"), ("OEBPS/t/p2.xhtml", "remerciements")], "what is left out is listed, with the reason")

t = load_tracks(book(f"<p>{LONG}</p>"))[1][0]
same(fingerprint(t, "af_bella", 1.0) != fingerprint(t, "af_heart", 1.0) and fingerprint(t, 1) == fingerprint(t, 1), True,
     "a recording is only used again for the same words and voice")
CSS = """/* .shown { display: none } */ @media print { .shown { display: none } } @font-face { font-family: x }
.off, div.gone > p { display: none; } p.on { display: block } .chapter .off2 { display:none }"""
same(said(f"<h1>One</h1><p>{LONG}</p><p class='off'>For the printer.</p><p class='shown'>Shown.</p>"
          "<p style='color:red; display:none'>Draft.</p><p>The <span class='off'>secret </span>door.</p>", css=CSS),
     [["One.", L, "Shown.", "The door."]], "text that the style hides is not read")
same(said(f"<h1>One</h1><p>{LONG}</p><p class='off on'>Back again.</p><p class='off' style='display:block'>And this.</p>"
          "<p class='off2'>Too complicated.</p>", css=CSS),
     [["One.", L, "Back again.", "And this.", "Too complicated."]], "in doubt, the text is read")
same(said(f"<h1 class='off'>Chapter 1</h1><p>{LONG}</p>", css=CSS), [["Chapter 1.", L]],
     "a hidden title is read if the page shows no other")
same(said(f"<h1 class='off'>Chapter 1</h1><h2>The Pier</h2><p>{LONG}</p>", css=CSS), [["The Pier.", L]],
     "and is not read twice")
same(load_tracks(book(f"<h1>One</h1><p>{LONG}</p><p class='off'>For the printer.</p>", css=CSS))[2],
     [("OEBPS/t/p0.xhtml", "hidden by the book's style", 16)], "hidden text is on the list")

print("\nALL PASSED")
