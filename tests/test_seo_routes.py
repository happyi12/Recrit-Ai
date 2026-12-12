import json
import re
import unittest

from app import PUBLIC_SITE_URL, app


class SeoRouteTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True)
        self.client = app.test_client()

    def test_robots_txt_points_to_sitemap(self):
        response = self.client.get("/robots.txt")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/plain")
        self.assertIn(b"User-agent: *", response.data)
        self.assertIn(f"Sitemap: {PUBLIC_SITE_URL}/sitemap.xml".encode(), response.data)

    def test_sitemap_contains_public_about_and_jobs_pages(self):
        response = self.client.get("/sitemap.xml")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/xml")
        self.assertIn(f"{PUBLIC_SITE_URL}/about".encode(), response.data)
        self.assertIn(f"{PUBLIC_SITE_URL}/jobs".encode(), response.data)

    def test_about_page_has_public_search_metadata(self):
        response = self.client.get("/about")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Recruit AI 1", response.data)
        self.assertIn(b'name="robots" content="index, follow"', response.data)
        self.assertIn(b"recruit-ai-icon.png", response.data)
        self.assertIn(b"recruit-ai-social.png", response.data)
        self.assertIn(b'application/ld+json', response.data)

        html = response.get_data(as_text=True)
        structured_data = re.search(
            r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(structured_data)
        organization = json.loads(structured_data.group(1))
        self.assertEqual(organization["name"], "Recruit AI 1")
        self.assertEqual(
            organization["logo"],
            f"{PUBLIC_SITE_URL}/static/images/recruit-ai-logo.png",
        )

    def test_logo_assets_are_served(self):
        for filename in ("recruit-ai-icon.png", "recruit-ai-logo.png", "recruit-ai-social.png"):
            with self.subTest(filename=filename):
                response = self.client.get(f"/static/images/{filename}")
                self.addCleanup(response.close)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, "image/png")


if __name__ == "__main__":
    unittest.main()
