"""Slice C contract tests: SPEC.md + self-contained web demo.

Stdlib only. These tests assert the demo stays self-contained (zero
external resources), carries the required simulation/synthetic labels and
scenario names, and that SPEC.md contains the custody handshake terms,
the RFC 9171 disclaimer, and the not-an-IETF note.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
INDEX = WEB / "index.html"
CSS = WEB / "tide.css"
JS = WEB / "tide.js"
SPEC = ROOT / "SPEC.md"


def read(path):
    return path.read_text(encoding="utf-8")


class TestWebFilesExist(unittest.TestCase):
    def test_web_files_exist_and_nonempty(self):
        for path in (INDEX, CSS, JS):
            self.assertTrue(path.is_file(), f"missing {path}")
            self.assertGreater(path.stat().st_size, 0, f"empty {path}")

    def test_spec_exists_and_nonempty(self):
        self.assertTrue(SPEC.is_file(), "missing SPEC.md")
        self.assertGreater(SPEC.stat().st_size, 0, "empty SPEC.md")

    def test_index_links_local_assets_only(self):
        html = read(INDEX)
        self.assertIn('href="tide.css"', html)
        self.assertIn('src="tide.js"', html)


class TestNoExternalResources(unittest.TestCase):
    """Zero external resources: no http/https references at all."""

    def test_no_external_urls_in_web_files(self):
        for path in (INDEX, CSS, JS):
            text = read(path)
            # The SVG XML namespace identifier in the inline favicon data
            # URI is a name, not a fetched resource; exempt exactly it.
            text = text.replace("http://www.w3.org/2000/svg", "svg-namespace")
            self.assertNotIn("http://", text, f"external URL in {path.name}")
            self.assertNotIn("https://", text, f"external URL in {path.name}")
            self.assertNotIn("//cdn", text, f"CDN reference in {path.name}")

    def test_no_external_resource_attributes(self):
        html = read(INDEX)
        # Every src=/href= must be a local relative reference.
        for attr, value in re.findall(r'(src|href)="([^"]+)"', html):
            self.assertFalse(
                value.startswith(("http:", "https:", "//")),
                f"external {attr}={value!r}",
            )

    def test_css_has_no_imports_or_remote_urls(self):
        css = read(CSS)
        self.assertNotIn("@import", css)
        self.assertNotIn("url(", css)

    def test_js_fetches_only_local_results(self):
        js = read(JS)
        fetches = re.findall(r'fetch\(\s*"([^"]+)"', js)
        self.assertEqual(fetches, ["../bench/results.json"])


class TestRequiredLabels(unittest.TestCase):
    def test_simulation_and_synthetic_labels_present(self):
        combined = (read(INDEX) + read(JS)).lower()
        self.assertIn("simulation", combined)
        self.assertIn("synthetic", combined)
        self.assertIn("synthetic contact patterns", combined)

    def test_scenario_names_present(self):
        combined = read(INDEX) + read(JS)
        for name in ("satellite", "rural", "ship"):
            self.assertIn(name, combined, f"scenario {name} missing")

    def test_controls_present(self):
        html = read(INDEX)
        for element_id in ("play-pause", "step", "reset", "speed", "loading"):
            self.assertIn(f'id="{element_id}"', html, f"missing #{element_id}")
        self.assertIn('name="scenario"', html)

    def test_accessibility_and_motion_hooks(self):
        html = read(INDEX)
        js = read(JS)
        css = read(CSS)
        # Loading state first, status in words, keyboard-native controls.
        self.assertIn('id="loading"', html)
        self.assertIn("window OPEN", js)
        self.assertIn("window CLOSED", js)
        self.assertIn("EXPIRED", js)
        self.assertIn("<button", html)
        self.assertIn("<select", html)
        # prefers-reduced-motion respected in both CSS and JS.
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn("prefers-reduced-motion", js)

    def test_fallback_numbers_marked_as_fallback(self):
        js = read(JS)
        self.assertIn("FALLBACK_RESULTS", js)
        self.assertIn("Fallback numbers", js)
        self.assertIn("../bench/results.json", js)


class TestSpecContent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = read(SPEC)

    def test_not_an_ietf_document(self):
        self.assertIn("not an IETF document", self.spec)

    def test_custody_handshake_terms(self):
        for term in ("OFFER", "ACCEPT", "REFUSE", "CUSTODY_ACK"):
            self.assertIn(term, self.spec, f"handshake term {term} missing")

    def test_custody_state_rules(self):
        lowered = self.spec.lower()
        self.assertIn("custody moves only on accept", lowered)
        self.assertIn("refusal keeps custody", lowered)
        self.assertIn("seen set", lowered)
        self.assertIn("dedupe", lowered.replace("deduplication", "dedupe"))

    def test_bundle_field_table(self):
        for field in (
            "bundle_id", "source", "destination", "payload", "created_at",
            "expires_at", "priority", "custody_history", "hops",
            "HEADER_BYTES",
        ):
            self.assertIn(field, self.spec, f"bundle field {field} missing")

    def test_scheduling_and_priority(self):
        lowered = self.spec.lower()
        self.assertIn("contact plan", lowered)
        self.assertIn("destination-first", lowered)
        self.assertIn("priority by expiry", lowered)
        for priority in ("BULK", "NORMAL", "URGENT"):
            self.assertIn(priority, self.spec)

    def test_security_considerations(self):
        lowered = self.spec.lower()
        self.assertIn("security considerations", lowered)
        self.assertIn("no authentication", lowered)
        self.assertIn("no encryption", lowered.replace("no authentication and no\nencryption", "no encryption"))
        self.assertIn("cooperative, not enforced", lowered)
        self.assertIn("spoofing", lowered)
        self.assertIn("flooding", lowered)

    def test_rfc9171_disclaimer(self):
        self.assertIn("RFC 9171", self.spec)
        lowered = self.spec.lower()
        self.assertIn("not compliant", lowered)
        self.assertIn("not interoperable", lowered)
        self.assertIn("inspired by", lowered)

    def test_synthetic_and_honest_limits(self):
        lowered = self.spec.lower()
        self.assertIn("synthetic", lowered)
        self.assertIn("honest limits", lowered)
        self.assertIn("abstract", lowered)
        self.assertIn("terminology", lowered)


if __name__ == "__main__":
    unittest.main()
