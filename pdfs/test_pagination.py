from pathlib import Path

from django.contrib.auth.models import AnonymousUser
from django.contrib.staticfiles import finders
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase

from .pagination import paginate


class SharedPaginationTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_default_and_supported_page_sizes_use_real_slices(self):
        records = list(range(125))
        default = paginate(self.factory.get("/records/"), records)
        twenty = paginate(self.factory.get("/records/?page_size=20"), records)
        fifty = paginate(self.factory.get("/records/?page_size=50"), records)

        self.assertEqual(default["pagination_page_size"], 10)
        self.assertEqual(len(default["page_obj"].object_list), 10)
        self.assertEqual(twenty["pagination_page_size"], 20)
        self.assertEqual(len(twenty["page_obj"].object_list), 20)
        self.assertEqual(fifty["pagination_page_size"], 50)
        self.assertEqual(len(fifty["page_obj"].object_list), 50)
        self.assertEqual(twenty["paginator"].num_pages, 7)
        self.assertEqual(fifty["paginator"].num_pages, 3)

    def test_page_windows_first_middle_last_and_ellipses(self):
        records = list(range(390))
        cases = (
            ("page=1", [1, 2, 3, 4, 5], False, True),
            ("page=18", [16, 17, 18, 19, 20], True, True),
            ("page=39", [35, 36, 37, 38, 39], True, False),
        )

        for query, numbers, first_ellipsis, last_ellipsis in cases:
            with self.subTest(page=query):
                result = paginate(self.factory.get(f"/records/?{query}"), records)
                self.assertEqual(result["pagination_page_numbers"], numbers)
                self.assertEqual(result["pagination_first_ellipsis"], first_ellipsis)
                self.assertEqual(result["pagination_last_ellipsis"], last_ellipsis)

    def test_invalid_page_and_size_are_safe_and_empty_ranges_are_zero(self):
        records = list(range(25))
        invalid = paginate(
            self.factory.get("/records/?page=not-a-number&page_size=15"),
            records,
        )
        out_of_range = paginate(self.factory.get("/records/?page=999"), records)
        empty = paginate(self.factory.get("/records/"), [])

        self.assertEqual(invalid["pagination_page_size"], 10)
        self.assertEqual(invalid["page_obj"].number, 1)
        self.assertEqual(out_of_range["page_obj"].number, 3)
        self.assertEqual((empty["pagination_start"], empty["pagination_end"]), (0, 0))
        self.assertEqual(empty["paginator"].count, 0)

    def test_page_size_form_resets_to_first_page_and_keeps_filters(self):
        request = self.factory.get(
            "/records/?date=2026-10-08&page=2&page_size=20&status=existing"
        )
        context = paginate(request, list(range(45)))
        context.update(request=request)
        html = render_to_string("includes/pagination.html", context)

        self.assertIn('name="page" value="1"', html)
        self.assertIn('name="page_size"', html)
        self.assertIn('<option value="20" selected>20 / page</option>', html)
        self.assertIn('name="date" value="2026-10-08"', html)
        self.assertIn('name="status" value="existing"', html)
        self.assertIn("Showing <strong>21–40</strong> of <strong>45</strong>", html)

    def test_shared_markup_and_loaded_stylesheet_provide_horizontal_layout(self):
        request = self.factory.get("/records/?page=2")
        context = paginate(request, list(range(30)))
        context.update(request=request)
        html = render_to_string("includes/pagination.html", context)
        base_html = render_to_string(
            "base.html",
            {"user": AnonymousUser(), "messages": []},
        )

        self.assertIn('<nav class="pagination-controls"', html)
        self.assertIn('<ul class="pagination-pages">', html)
        self.assertIn('class="pagination-page is-current"', html)
        self.assertIn('class="pagination-size-form"', html)
        self.assertIn('href="/static/css/pagination.css"', base_html)
        self.assertLess(base_html.index("styles.css"), base_html.index("pagination.css"))

        stylesheet = finders.find("css/pagination.css")
        self.assertIsNotNone(stylesheet)
        css = Path(stylesheet).read_text(encoding="utf-8")
        self.assertRegex(css, r"\.pagination-pages\s*\{[^}]*display:\s*flex")
        self.assertRegex(css, r"\.pagination-pages\s*\{[^}]*list-style:\s*none")
        self.assertRegex(css, r"\.pagination-pages\s*\{[^}]*margin:\s*0")
        self.assertRegex(css, r"\.pagination-pages\s*\{[^}]*padding:\s*0")
        self.assertIn(".pagination-size-form select", css)
