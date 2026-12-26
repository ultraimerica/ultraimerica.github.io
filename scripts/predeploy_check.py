#!/usr/bin/env python3
"""Pre-deploy checks for the public GitHub Pages site."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlparse
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent.parent
SITE = "https://ultraimerica.github.io"
DATA_FILE = ROOT / "blocklist-checker" / "data.txt"
SKIP_DIRS = {".git", "scripts", "__pycache__"}
REQUIRED_META = (
    ("name", "description"),
    ("property", "og:title"),
    ("property", "og:description"),
    ("property", "og:url"),
    ("property", "og:type"),
    ("property", "og:site_name"),
    ("name", "twitter:card"),
    ("name", "twitter:title"),
    ("name", "twitter:description"),
    ("name", "twitter:creator"),
)
SECTION_RE = re.compile(r"^#([KLRCG]) (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)$")
ISO_HEAD_RE = re.compile(r"^#([A-Z]) ")
B36_RE = re.compile(r"^[0-9a-z]+$")
HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{0,20}$")
FETCH_RE = re.compile(r"""fetch\(\s*['"]([^'"]+)['"]""")
LOCAL_ATTRS = ("href", "src", "poster", "data-src")


class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.in_title = False
        self.metas: list[dict[str, str]] = []
        self.links: list[dict[str, str]] = []
        self.json_ld: list[str] = []
        self.in_json_ld = False
        self.json_buf: list[str] = []
        self.refs: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {k: (v or "") for k, v in attrs}
        if tag == "title":
            self.in_title = True
        elif tag == "meta":
            self.metas.append(ad)
        elif tag == "link":
            self.links.append(ad)
        elif tag == "script" and ad.get("type", "").lower() == "application/ld+json":
            self.in_json_ld = True
            self.json_buf = []
        for attr in LOCAL_ATTRS:
            if attr in ad and ad[attr]:
                self.refs.append((attr, ad[attr]))
        if tag == "script" and ad.get("src"):
            self.refs.append(("src", ad["src"]))

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        elif tag == "script" and self.in_json_ld:
            self.in_json_ld = False
            self.json_ld.append("".join(self.json_buf).strip())
            self.json_buf = []

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        if self.in_json_ld:
            self.json_buf.append(data)

    @property
    def title(self) -> str:
        return "".join(self.title_parts).strip()


def fail(errors: list[str], message: str) -> None:
    errors.append(message)


def public_html_pages() -> list[Path]:
    pages: list[Path] = []
    for path in sorted(ROOT.rglob("*.html")):
        if any(part in SKIP_DIRS or part.startswith(".") for part in path.relative_to(ROOT).parts[:-1]):
            continue
        pages.append(path)
    return pages


def page_url(path: Path) -> str:
    rel = path.relative_to(ROOT).as_posix()
    if rel == "index.html":
        return SITE + "/"
    if rel.endswith("/index.html"):
        return SITE + "/" + rel[: -len("index.html")]
    return SITE + "/" + rel


def meta_content(parser: PageParser, key: str, value: str) -> str:
    for meta in parser.metas:
        if meta.get(key) == value:
            return meta.get("content", "").strip()
    return ""


def canonical_href(parser: PageParser) -> str:
    for link in parser.links:
        rel = {part.strip().lower() for part in link.get("rel", "").split()}
        if "canonical" in rel:
            return link.get("href", "").strip()
    return ""


def is_external(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https", "mailto", "tel", "data", "javascript"} or url.startswith("//")


def resolve_local(page: Path, raw: str) -> Path | None:
    url = raw.strip()
    if not url or url.startswith("#") or is_external(url):
        return None
    parsed = urlparse(url)
    path = unquote(parsed.path)
    if not path:
        return None
    if path.startswith("/"):
        target = (ROOT / path.lstrip("/")).resolve()
    else:
        target = (page.parent / path).resolve()
    try:
        target.relative_to(ROOT)
    except ValueError:
        return target
    if target.is_dir() or url.endswith("/"):
        index = target / "index.html" if target.suffix == "" or target.is_dir() else target
        if target.is_dir():
            return target / "index.html"
        if not target.exists() and (target / "index.html").exists():
            return target / "index.html"
        return index if not target.exists() else target
    return target


def check_html_pages(errors: list[str]) -> list[Path]:
    pages = public_html_pages()
    if not pages:
        fail(errors, "No public HTML pages found.")
        return pages

    titles: dict[str, Path] = {}
    descriptions: dict[str, Path] = {}
    canonicals: dict[str, Path] = {}

    for page in pages:
        rel = page.relative_to(ROOT).as_posix()
        text = page.read_text(encoding="utf-8")
        parser = PageParser()
        parser.feed(text)
        expected = page_url(page)

        title = parser.title
        if not title:
            fail(errors, f"{rel}: missing <title>.")
        elif title in titles:
            fail(errors, f"{rel}: duplicate <title> also used by {titles[title].relative_to(ROOT).as_posix()}.")
        else:
            titles[title] = page

        description = meta_content(parser, "name", "description")
        if not description:
            fail(errors, f"{rel}: missing <meta name=\"description\">.")
        elif description in descriptions:
            fail(
                errors,
                f"{rel}: duplicate description also used by {descriptions[description].relative_to(ROOT).as_posix()}.",
            )
        else:
            descriptions[description] = page

        canonical = canonical_href(parser)
        if not canonical:
            fail(errors, f"{rel}: missing canonical URL.")
        elif canonical != expected:
            fail(errors, f"{rel}: canonical {canonical!r} does not match {expected!r}.")
        elif canonical in canonicals:
            fail(errors, f"{rel}: duplicate canonical also used by {canonicals[canonical].relative_to(ROOT).as_posix()}.")
        else:
            canonicals[canonical] = page

        for key, value in REQUIRED_META:
            content = meta_content(parser, key, value)
            if not content:
                fail(errors, f"{rel}: missing {key}={value}.")

        og_url = meta_content(parser, "property", "og:url")
        if og_url and og_url != expected:
            fail(errors, f"{rel}: og:url {og_url!r} does not match {expected!r}.")

        creator = meta_content(parser, "name", "twitter:creator")
        if creator and creator != "@UltrAimerica":
            fail(errors, f"{rel}: twitter:creator must be @UltrAimerica.")

        if not parser.json_ld:
            fail(errors, f"{rel}: missing JSON-LD structured data.")
        for i, blob in enumerate(parser.json_ld, start=1):
            try:
                data = json.loads(blob)
            except json.JSONDecodeError as exc:
                fail(errors, f"{rel}: JSON-LD block {i} is invalid ({exc}).")
                continue
            types = json_ld_types(data)
            if rel == "index.html" and "WebSite" not in types:
                fail(errors, f"{rel}: JSON-LD should include WebSite.")
            if rel == "blocklist-checker/index.html":
                if "WebApplication" not in types:
                    fail(errors, f"{rel}: JSON-LD should include WebApplication.")
                if "FAQPage" not in types:
                    fail(errors, f"{rel}: JSON-LD should include FAQPage.")

        refs = list(parser.refs)
        for match in FETCH_RE.finditer(text):
            refs.append(("fetch", match.group(1)))
        for attr, raw in refs:
            target = resolve_local(page, raw)
            if target is None:
                continue
            if not target.exists():
                fail(errors, f"{rel}: local {attr} {raw!r} does not resolve on disk.")

    return pages


def json_ld_types(data: object) -> set[str]:
    found: set[str] = set()
    if isinstance(data, dict):
        raw = data.get("@type")
        if isinstance(raw, str):
            found.add(raw)
        elif isinstance(raw, list):
            found.update(str(item) for item in raw)
        if "@graph" in data:
            found.update(json_ld_types(data["@graph"]))
        for value in data.values():
            if isinstance(value, (dict, list)):
                found.update(json_ld_types(value))
    elif isinstance(data, list):
        for item in data:
            found.update(json_ld_types(item))
    return found


def check_robots_and_sitemap(errors: list[str], pages: list[Path]) -> None:
    robots = ROOT / "robots.txt"
    sitemap = ROOT / "sitemap.xml"
    if not robots.is_file():
        fail(errors, "robots.txt is missing from the repo root.")
    else:
        text = robots.read_text(encoding="utf-8")
        if "Sitemap: https://ultraimerica.github.io/sitemap.xml" not in text:
            fail(errors, "robots.txt must point to https://ultraimerica.github.io/sitemap.xml.")
        if "Allow: /" not in text and "Disallow:" not in text:
            fail(errors, "robots.txt should allow crawling of the public site.")

    expected = {page_url(page) for page in pages}
    if not sitemap.is_file():
        fail(errors, "sitemap.xml is missing from the repo root.")
        return
    try:
        tree = ElementTree.parse(sitemap)
    except ElementTree.ParseError as exc:
        fail(errors, f"sitemap.xml is not valid XML ({exc}).")
        return
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [((el.text or "").strip()) for el in tree.findall("sm:url/sm:loc", ns)]
    if not locs:
        locs = [((el.text or "").strip()) for el in tree.findall("url/loc")]
    locset = set(locs)
    for url in sorted(expected):
        if url not in locset:
            fail(errors, f"sitemap.xml is missing {url}.")
    for url in sorted(locset):
        if not url.startswith(SITE + "/") and url != SITE:
            fail(errors, f"sitemap.xml has a non-site URL: {url}")
        if url not in expected:
            fail(errors, f"sitemap.xml lists {url}, which is not a public HTML page.")


def check_data_file(errors: list[str]) -> None:
    if not DATA_FILE.is_file():
        fail(errors, "blocklist-checker/data.txt is missing.")
        return
    raw = DATA_FILE.read_bytes()
    if not raw:
        fail(errors, "blocklist-checker/data.txt is empty.")
        return
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        fail(errors, "blocklist-checker/data.txt is not valid UTF-8.")
        return
    if "\x00" in text:
        fail(errors, "blocklist-checker/data.txt contains NUL bytes.")
        return

    sections: dict[str, dict[str, object]] = {}
    current = ""
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line:
            continue
        if line.startswith("#"):
            match = SECTION_RE.match(line)
            if not match:
                if ISO_HEAD_RE.match(line):
                    fail(errors, f"data.txt line {lineno}: unexpected section header {line!r}.")
                else:
                    fail(errors, f"data.txt line {lineno}: malformed header {line!r}.")
                current = ""
                continue
            current = match.group(1)
            info = sections.setdefault(current, {"headers": 0, "rows": 0, "as_of": match.group(2)})
            info["headers"] = int(info["headers"]) + 1
            info["as_of"] = match.group(2)
            continue
        if not current:
            fail(errors, f"data.txt line {lineno}: record found before a section header.")
            continue
        info = sections[current]
        info["rows"] = int(info["rows"]) + 1
        if current == "G":
            if line.startswith("since "):
                continue
            parts = line.split("|")
            if len(parts) < 4 or parts[0] not in {"b", "c", "k"} or parts[1] not in {"A", "R", "F"}:
                fail(errors, f"data.txt line {lineno}: invalid change-log record.")
                continue
            if parts[2] and not B36_RE.match(parts[2]):
                fail(errors, f"data.txt line {lineno}: invalid change-log account id.")
            if parts[3] and not B36_RE.match(parts[3]):
                fail(errors, f"data.txt line {lineno}: invalid change-log day.")
            continue
        parts = line.split("|")
        if len(parts) < 2:
            fail(errors, f"data.txt line {lineno}: record needs an id or handle field.")
            continue
        rec_id, handle = parts[0], parts[1]
        if not rec_id and not handle:
            fail(errors, f"data.txt line {lineno}: record is missing both id and handle.")
            continue
        if rec_id and not B36_RE.match(rec_id):
            fail(errors, f"data.txt line {lineno}: invalid base36 account id.")
        if handle and not HANDLE_RE.match(handle):
            fail(errors, f"data.txt line {lineno}: invalid handle {handle!r}.")

    for key, minimum in (("K", 1), ("L", 1), ("R", 1), ("C", 1), ("G", 1)):
        info = sections.get(key)
        if not info:
            fail(errors, f"data.txt is missing section #{key}.")
        elif int(info["rows"]) < minimum:
            fail(errors, f"data.txt section #{key} has no records.")

    digest = hashlib.sha256(raw).hexdigest()
    print(f"data.txt ok: {len(raw)} bytes, sha256 {digest}")
    for key in ("K", "L", "R", "C", "G"):
        info = sections.get(key)
        if info:
            print(f"  #{key}: {info['rows']} records, as of {info['as_of']}")


def main() -> int:
    errors: list[str] = []
    pages = check_html_pages(errors)
    check_robots_and_sitemap(errors, pages)
    check_data_file(errors)

    if errors:
        print("Pre-deploy check failed:")
        for item in errors:
            print(f"  - {item}")
        return 1

    print("Pre-deploy check passed.")
    print(f"Checked {len(pages)} HTML page(s):")
    for page in pages:
        print(f"  - {page.relative_to(ROOT).as_posix()} -> {page_url(page)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
