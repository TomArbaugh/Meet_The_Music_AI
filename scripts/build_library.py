"""Turn the saved LibreTexts pages of Open Music Theory 2e into the library file.

    python -I scripts/fetch_libretexts.py <empty folder>          # once: saves the pages
    python -I scripts/build_library.py <that folder> kb/omt2.jsonl

Only the article text is kept: images, scripts, "interactive" boxes and navigation are dropped. Text is cut
at the book's headings into passages of at most 1,400 characters. Each passage records the page title, the
section heading (prefixed with the book part, such as "Jazz"), and the page's public URL.
"""
from __future__ import annotations

import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

ROOT = "https://human.libretexts.org/Bookshelves/Music/Music_Theory/Open_Music_Theory_2e_(Gotham_et_al.)"
MAX_CHARS = 1400
MIN_CHARS = 120
VOID = {"img", "br", "hr", "meta", "link", "input", "source", "wbr"}
SKIP_TAGS = {"script", "style", "img", "iframe", "svg", "audio", "video", "footer", "nav", "button"}
BLOCKS = {"p", "li", "figcaption", "h1", "h2", "h3", "h4", "td", "th"}


class Extract(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.skip_at: int | None = None  # stack depth where a skipped element began
        self.parts: list[str] = []
        self.sections: list[list] = [["", []]]  # [heading, [paragraphs]]
        self.h1 = ""
        self.heading_level = 0

    def handle_starttag(self, tag, attrs):
        cls = dict(attrs).get("class") or ""
        if tag in VOID:
            if tag == "br":
                self.parts.append(" ")
            return
        self.stack.append(tag)
        if self.skip_at is None and (tag in SKIP_TAGS or "interactive-content" in cls):
            self.skip_at = len(self.stack)
        if self.skip_at is None and tag in BLOCKS:
            self.parts = []
            self.heading_level = int(tag[1]) if tag[0] == "h" and len(tag) == 2 else 0

    def handle_endtag(self, tag):
        if tag in VOID or tag not in self.stack:
            return
        while self.stack:  # close any unclosed inner tags too
            top = self.stack.pop()
            if self.skip_at is not None and len(self.stack) < self.skip_at:
                self.skip_at = None
                self.parts = []
            if top == tag:
                break
        if self.skip_at is None and tag in BLOCKS:
            text = re.sub(r"\s+", " ", "".join(self.parts)).strip()
            self.parts = []
            if not text:
                return
            if self.heading_level:
                if self.heading_level == 1:
                    self.h1, heading = text, text
                else:
                    heading = f"{self.h1}: {text}" if self.h1 else text
                self.sections.append([heading, []])
                self.heading_level = 0
            elif text == "Key Takeaways":
                self.sections.append(["Key takeaways", []])
            else:
                self.sections[-1][1].append(("- " if tag == "li" else "") + text)

    def handle_data(self, data):
        if self.skip_at is None:
            self.parts.append(data)


def pieces(text: str):
    """Split into paragraphs, then pack them into passages no longer than MAX_CHARS."""
    paras = [re.sub(r"\s*\n\s*", " ", p).strip() for p in re.split(r"\n\s*\n", text)]
    cur = ""
    for p in (p for p in paras if p):
        while len(p) > MAX_CHARS:  # a very long paragraph: cut at a sentence boundary
            cut = p.rfind(". ", 0, MAX_CHARS)
            cut = cut + 1 if cut > MIN_CHARS else MAX_CHARS
            if cur:
                yield cur
                cur = ""
            yield p[:cut].strip()
            p = p[cut:].strip()
        if cur and len(cur) + len(p) + 1 > MAX_CHARS:
            yield cur
            cur = ""
        cur = f"{cur}\n{p}".strip()
    if cur:
        yield cur


def page_title(html: str) -> str:
    m = re.search(r"<h1[^>]*>\s*(.*?)\s*</h1>", html, re.S)
    title = re.sub(r"<[^>]+>", "", m.group(1)) if m else ""
    return re.sub(r"^\d+(\.\d+)*:\s*", "", re.sub(r"\s+", " ", title)).strip()


def part_label(stem: str) -> str:
    return re.sub(r"^\d+:_?", "", unquote(stem.split("__")[0])).replace("_", " ").strip()


def build(src: Path, out: Path) -> None:
    passages = []
    for path in sorted(src.glob("*.html")):
        html = path.read_text(encoding="utf-8", errors="replace")
        start = html.find('<section class="mt-content-container">')
        if start < 0:
            continue
        parser = Extract()
        parser.feed(html[start : html.index("</section>", start)])
        parser.close()
        title, part = page_title(html), part_label(path.stem)
        url = f"{ROOT}/{path.stem.replace('__', '/')}"
        slug = path.stem.split("__")[-1]
        for heading, paras in parser.sections:
            text = "\n\n".join(paras)
            if len(text) < MIN_CHARS:
                continue
            for chunk in pieces(text):
                if len(chunk) >= MIN_CHARS:
                    passages.append({"id": f"omt2:{slug}:{len(passages)}", "page": title or part,
                                     "section": f"{part}: {heading}" if heading else part, "url": url, "text": chunk})
    with out.open("w", encoding="utf-8") as f:
        for p in passages:
            f.write(json.dumps(p, ensure_ascii=False) + "\n")
    print(f"{len(passages)} passages from {len({p['url'] for p in passages})} pages, "
          f"{sum(len(p['text']) for p in passages):,} characters -> {out}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    build(Path(sys.argv[1]), Path(sys.argv[2]))
