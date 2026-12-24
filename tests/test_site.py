"""The project page: two addresses that search engines can tell apart, and working links."""

import json
import re
import tomllib
from html.parser import HTMLParser
from pathlib import Path

import pytest

DOCS = Path("docs")
SITE = "https://amirhsafaei2001.github.io/ask-sql/"
PAGES = {"en": DOCS / "index.html", "fa": DOCS / "fa" / "index.html"}


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.tags, self.ids = [], set()
        self.text = path.read_text("utf-8")
        self.feed(self.text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        self.ids.add(attrs.get("id"))

    def all(self, tag, **wanted):
        return [
            a for t, a in self.tags if t == tag and all(a.get(k) == v for k, v in wanted.items())
        ]


@pytest.fixture(params=PAGES)
def language(request):
    return request.param


def test_each_language_has_its_own_address(language):
    page = Page(PAGES[language])
    own = SITE + ("fa/" if language == "fa" else "")
    assert page.all("html")[0]["lang"] == language and len(page.all("h1")) == 1
    assert page.all("link", rel="canonical")[0]["href"] == own
    versions = {a["hreflang"]: a["href"] for a in page.all("link", rel="alternate")}
    assert versions == {"en": SITE, "fa": SITE + "fa/", "x-default": SITE}
    title = re.search("<title>(.+)</title>", page.text)[1]
    assert len(title) <= 60 and len(page.all("meta", name="description")[0]["content"]) <= 175
    data = json.loads(re.search(r'ld\+json">(.+?)</script>', page.text, re.DOTALL)[1])
    assert data["url"] == own and "aggregateRating" not in data


def test_only_the_first_page_sends_visitors_on():
    assert "location.replace" in Page(PAGES["en"]).text
    assert "location.replace" not in Page(PAGES["fa"]).text


def test_local_links_and_images_exist(language):
    path = PAGES[language]
    page = Page(path)
    for _, attrs in page.tags:
        target = attrs.get("href") or attrs.get("src") or ""
        if target.startswith("#"):
            assert target[1:] in page.ids, target
        elif target.startswith(SITE):
            assert (DOCS / target.removeprefix(SITE)).exists(), target
        elif target and not target.startswith("http"):
            assert (path.parent / target).exists(), target


def test_pages_have_the_same_structure():
    shapes = [
        [
            (t, a.get("id"), a.get("data-view"))
            for t, a in Page(p).tags
            if t in ("section", "button")
        ]
        for p in PAGES.values()
    ]
    assert shapes[0] == shapes[1]


def test_install_commands_match_everywhere():
    for command in (
        f'powershell -c "irm {SITE}install.ps1 | iex"',
        f"curl -fsSL {SITE}install.sh | sh",
    ):
        for path in (Path("README.md"), Path("README.fa.md"), DOCS / "llms.txt", *PAGES.values()):
            assert command in path.read_text("utf-8").replace("&quot;", '"'), (path, command)
    scripts = tomllib.loads(Path("pyproject.toml").read_text("utf-8"))["project"]["scripts"]
    assert {"ask-sql", "ask-sql-mcp"} <= scripts.keys()


@pytest.mark.parametrize("name", ["README.md", "README.fa.md"])
def test_readme_links_exist(name):
    links = re.findall(r"\]\(([^)#]+)\)", Path(name).read_text("utf-8"))
    assert links and not [x for x in links if not x.startswith("http") and not Path(x).exists()]
