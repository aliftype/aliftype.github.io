"""Site specific bits that used to live in Jekyll layouts and plugins."""

import json
import os
import shutil
import unicodedata
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import icu
import imagesize
import sass
from markdown.extensions import Extension
from markdown.treeprocessors import Treeprocessor
from pelican import signals
from pelican.contents import Article

# Characters Ruby’s /\p{Word}/ matches, used by kramdown’s GFM parser to build
# heading IDs.
WORD_CATEGORIES = frozenset(
    ("Lu", "Ll", "Lt", "Lm", "Lo", "Mn", "Mc", "Me", "Nd", "Nl", "Pc")
)

def slugify(value, separator):
    """Generate heading IDs the way kramdown’s GFM parser does."""
    value = value.lower()
    value = "".join(
        c
        for c in value
        if c in "- \t" or unicodedata.category(c) in WORD_CATEGORIES
    )
    return value.replace(" ", separator).replace("\t", separator)


class ArtworkImages(Treeprocessor):
    """Keep artwork sizing and loading hints out of the page text."""

    def run(self, root):
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for image in root.iter("img"):
            url = urlsplit(image.get("src", ""))
            path = unquote(url.path)
            if url.scheme or url.netloc or not path.startswith("/assets/images/artwork/"):
                continue
            width, height = imagesize.get(os.path.join(base, path.lstrip("/")))
            if width > 0 and height > 0:
                image.attrib.setdefault("width", str(round(width)))
                image.attrib.setdefault("height", str(round(height)))
                image.attrib.setdefault("loading", "lazy")


class AlifTypeExtension(Extension):
    """Apply the site's Markdown rendering conventions."""

    def extendMarkdown(self, md):
        md.block_level_elements.append("picture")
        md.treeprocessors.register(ArtworkImages(md), "artwork_images", 5)


def picture(src, alt=None, ext="svg"):
    """A light/dark aware <picture>, was the “picture” Jekyll include."""
    src = escape("/" + src.lstrip("/"), quote=True)
    ext = escape(ext, quote=True)
    attrs = f' alt="{alt}" title="{alt}"' if alt else ""
    return (
        f'<picture><source srcset="{src}_dark.{ext}"'
        f' media="screen and (prefers-color-scheme: dark)" />'
        f'<img src="{src}.{ext}"{attrs} /></picture>'
    )


def long_date(date, locale):
    calendar = icu.GregorianCalendar(icu.TimeZone.getGMT())
    calendar.set(date.year, date.month - 1, date.day)
    when = calendar.getTime()

    gregorian = icu.Locale(locale)
    hijri = icu.Locale(locale)
    hijri.setKeywordValue("calendar", "islamic-umalqura")
    pattern = icu.DateTimePatternGenerator.createInstance(gregorian).getBestPattern("yMMMMd")

    def written(locale):
        formatter = icu.SimpleDateFormat(pattern, locale)
        formatter.setTimeZone(icu.TimeZone.getGMT())
        return formatter.format(when)

    return f"{written(hijri)} — {written(gregorian)}"


def jsonify(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def page_metadata(generator, metadata):
    """Fill in what Jekyll used to derive from the page path."""
    fonts = generator.settings["FONTS"]
    parts = metadata["slug"].split("/")
    project = None
    if len(parts) > 2 and parts[0] == "fonts" and parts[1] in fonts:
        project = parts[1]

    metadata["project"] = project
    metadata["dir"] = "/".join(["", *parts[:-1], ""])

    if project:
        # These were the per-path defaults in Jekyll's _config.yml.
        metadata.setdefault("template", "font")
        metadata.setdefault("title", fonts[project]["title"])

    if parts[-1] == "index":
        metadata["url"] = "/".join([*parts[:-1], ""])


def article_metadata(generator, metadata):
    """Posts are a directory: index.md is the Arabic one, english.md the other.

    Both share a slug, which is what pairs them as translations, and either can
    stand alone.
    """
    parts = metadata["slug"].split("/")
    metadata["slug"] = "/".join(parts[:-1])
    metadata["dir"] = "/".join(["", *parts[:-1], ""])
    if parts[-1] == "index":
        metadata["url"] = "/".join([*parts[:-1], ""])
        metadata["save_as"] = "/".join(parts) + ".html"


def collect_posts(generator):
    """Every post in every language. The context carries only the originals,
    so a translated post would otherwise be missing from its own index."""
    posts = [p for a in generator.articles for p in (a, *a.translations)]
    generator.context["posts"] = sorted(posts, key=lambda p: p.date, reverse=True)


def redirect_path(url):
    """The file that serves a URL."""
    path = url.strip("/")
    if url.endswith("/"):
        return f"{path}/index.html"
    if path.endswith(".html"):
        return path
    return f"{path}.html"


def write_redirects(generator, writer):
    """Redirect pages for the old URLs, was jekyll-redirect-from."""
    template = generator.get_template("redirect")
    for page in generator.pages:
        sources = page.metadata.get("redirect_from", [])
        if isinstance(sources, str):
            sources = [sources]
        for source in sources:
            writer.write_file(
                redirect_path(source),
                template,
                generator.context,
                target=f"{generator.settings['SITEURL']}/{page.url}",
            )


class AppHead(HTMLParser):
    """Insert tags without reformatting the app's HTML."""

    def __init__(self, page):
        super().__init__()
        self.title = ""
        self.description = ""
        self.in_title = False
        self.end = None
        self.page = page
        self.html = page.read_bytes().decode("utf-8")
        self.feed(self.html)
        self.close()
        if not self.end:
            raise ValueError(f"Missing </head> in {page}")
        if not self.title.strip():
            raise ValueError(f"Missing page title in {page}")

    def handle_starttag(self, tag, attrs):
        if self.end:
            return
        if tag == "title":
            self.in_title = True
        elif tag == "meta":
            attrs = dict(attrs)
            if attrs.get("name") == "description":
                self.description = attrs.get("content", "")

    def handle_data(self, data):
        if self.in_title:
            self.title += data

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag == "head" and not self.end:
            self.end = self.getpos()

    def insert(self, tags):
        line, column = self.end
        lines = self.html.split("\n")
        closing = lines[line - 1]
        lines[line - 1] = closing[:column] + tags + closing[column:]
        self.page.write_bytes("\n".join(lines).encode("utf-8"))


def include_apps(generator):
    """Copy published apps and list their pages in the sitemap."""
    generator.context["app_urls"] = []
    template = generator.get_template("app-head")
    builds = Path(generator.settings["CACHE_PATH"]) / "apps"
    for source in sorted(builds.glob("*/")):
        target = Path(generator.output_path) / "apps" / source.name
        shutil.copytree(source, target, ignore=shutil.ignore_patterns(".git"))
        for lang, messages in generator.settings["MESSAGES"].items():
            suffix = messages["suffix"]
            url = f"apps/{source.name}/{suffix}"
            head = AppHead(target / f"{suffix or 'index'}.html")
            tags = template.render(
                generator.context, app=source.name, lang=lang, url=url, head=head
            )
            head.insert(tags)
            generator.context["app_urls"].append(url)


def compile_sass(pelican):
    """Compile the stylesheets, was jekyll-sass-converter."""
    settings = pelican.settings
    source = os.path.join(settings["PATH"], "assets", "css")
    output = os.path.join(settings["OUTPUT_PATH"], "assets", "css")
    os.makedirs(output, exist_ok=True)
    for name in sorted(os.listdir(source)):
        stem, ext = os.path.splitext(name)
        if ext != ".scss" or name.startswith("_"):
            continue
        css = sass.compile(
            filename=os.path.join(source, name),
            include_paths=[os.path.join(settings["PATH"], "_sass")],
            output_style="expanded",
        )
        with open(os.path.join(output, stem + ".css"), "w", encoding="utf-8") as f:
            f.write(css)


def forget_default_author(content):
    if isinstance(content, Article) and "author" not in content.metadata:
        for attribute in ("author", "authors"):
            if hasattr(content, attribute):
                delattr(content, attribute)


def register():
    signals.content_object_init.connect(forget_default_author)
    signals.page_generator_context.connect(page_metadata)
    signals.article_generator_context.connect(article_metadata)
    signals.article_generator_finalized.connect(collect_posts)
    signals.page_writer_finalized.connect(write_redirects)
    signals.page_generator_finalized.connect(include_apps)
    signals.finalized.connect(compile_sass)
