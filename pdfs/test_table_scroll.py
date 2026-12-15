from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import SimpleTestCase


class TableScrollMarkupParser(HTMLParser):
    VOID_TAGS = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }

    def __init__(self):
        super().__init__()
        self.stack = []
        self.unwrapped_tables = []
        self.pagination_inside_scroll = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        in_scroll = any(is_scroll for _, is_scroll in self.stack)

        if tag == "table" and not in_scroll:
            self.unwrapped_tables.append(self.getpos())
        if tag == "nav" and "pagination-controls" in classes and in_scroll:
            self.pagination_inside_scroll.append(self.getpos())

        if tag not in self.VOID_TAGS:
            self.stack.append((tag, tag == "div" and "market-table-scroll" in classes))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break


class SharedTableScrollTests(SimpleTestCase):
    def test_every_template_data_table_uses_the_shared_scroll_wrapper(self):
        template_root = Path(settings.BASE_DIR) / "templates"
        table_templates = []

        for template_path in template_root.rglob("*.html"):
            source = template_path.read_text(encoding="utf-8-sig")
            if "<table" not in source:
                continue

            parser = TableScrollMarkupParser()
            parser.feed(source)
            table_templates.append(template_path)
            self.assertFalse(
                parser.unwrapped_tables,
                f"Unwrapped table in {template_path}: {parser.unwrapped_tables}",
            )
            self.assertFalse(
                parser.pagination_inside_scroll,
                f"Pagination is inside a scroll wrapper in {template_path}",
            )

        self.assertTrue(table_templates, "Expected to audit at least one data table.")

    def test_paginated_table_templates_close_scroll_area_before_controls(self):
        template_root = Path(settings.BASE_DIR) / "templates"

        for template_path in template_root.rglob("*.html"):
            source = template_path.read_text(encoding="utf-8-sig")
            if "<table" not in source or "includes/pagination.html" not in source:
                continue

            table_end = source.index("</table>")
            scroll_area_end = source.index("</div>", table_end)
            pagination_include = source.index("includes/pagination.html")
            self.assertLess(
                scroll_area_end,
                pagination_include,
                f"Pagination must be outside the table scroll area in {template_path}",
            )

    def test_versioned_shared_styles_support_internal_scroll_and_grouped_sticky_headers(self):
        stylesheet = finders.find("css/market-table-scroll.v1.css")
        self.assertIsNotNone(stylesheet)
        css = Path(stylesheet).read_text(encoding="utf-8")

        self.assertIn(".table-card", css)
        self.assertIn("overflow: visible;", css)
        self.assertIn("max-height: 450px;", css)
        self.assertIn("max-height: min(450px, 70vh)", css)
        self.assertRegex(css, r"\.market-table-scroll\s*\{[^}]*min-height:\s*0")
        self.assertRegex(css, r"\.market-table-scroll\s*\{[^}]*overflow-x:\s*auto")
        self.assertRegex(css, r"\.market-table-scroll\s*\{[^}]*overflow-y:\s*auto")
        self.assertRegex(css, r"\.market-table-scroll th\s*\{[^}]*position:\s*sticky")
        self.assertRegex(
            css,
            r"\.market-table-scroll thead tr:nth-child\(2\) th\s*\{[^}]*top:\s*45px",
        )

    def test_base_template_loads_versioned_scroll_stylesheet_after_shared_styles(self):
        base_template = Path(settings.BASE_DIR, "templates", "base.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("{% static 'css/market-table-scroll.v1.css' %}", base_template)
        self.assertLess(
            base_template.index("{% static 'css/styles.css' %}"),
            base_template.index("{% static 'css/market-table-scroll.v1.css' %}"),
        )
