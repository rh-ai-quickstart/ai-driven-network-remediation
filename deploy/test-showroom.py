# /// script
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Offline contracts: Showroom guide stays aligned with Shared RHDP FSC."""
from pathlib import Path
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONTENT = ROOT / "content"
PAGES = CONTENT / "modules" / "ROOT" / "pages"
IMAGES = CONTENT / "modules" / "ROOT" / "images"
PARTIALS = CONTENT / "modules" / "ROOT" / "partials"


class ShowroomRhdpContracts(unittest.TestCase):
    def test_seat_namespaces_match_fsc(self):
        text = (PARTIALS / "seat-namespaces.adoc").read_text()
        self.assertIn("adnr-{guid}-{user}", text)
        self.assertIn("adnr-{guid}-{user}-edge", text)
        self.assertNotIn("dark-noc-edge", text)
        self.assertNotIn(":app_namespace: hub", text)

    def test_ui_config_tabs_match_seat_urls(self):
        cfg = yaml.safe_load((ROOT / "ui-config.yml").read_text())
        self.assertEqual(cfg["type"], "showroom")
        tabs = {t["name"]: t for t in cfg["tabs"]}
        self.assertEqual(
            tabs["Dashboard"]["url"],
            "https://hub-frontend-adnr-${GUID}-${USER}.${DOMAIN}/",
        )
        self.assertEqual(tabs["AAP"]["url"], "https://aap-aap.${DOMAIN}/")
        self.assertEqual(
            tabs["OpenShift"]["url"],
            "https://console-openshift-console.${DOMAIN}/k8s/ns/adnr-${GUID}-${USER}/pods",
        )
        self.assertTrue(tabs["OpenShift"].get("external"))

    def test_site_and_antora_layout(self):
        site = yaml.safe_load((ROOT / "site.yml").read_text())
        self.assertEqual(site["site"]["start_page"], "modules::index.adoc")
        self.assertEqual(site["content"]["sources"][0]["start_path"], "content")
        self.assertEqual(site["output"]["dir"], "./www")
        requires = {ext["require"] for ext in site["antora"]["extensions"]}
        self.assertIn("@sntke/antora-mermaid-extension", requires)
        self.assertIn("@andrew-jones/antora-tabs-extension", requires)
        antora = yaml.safe_load((CONTENT / "antora.yml").read_text())
        self.assertEqual(antora["name"], "modules")
        self.assertEqual(antora["nav"], ["modules/ROOT/nav.adoc"])

    def test_nav_pages_and_images_exist(self):
        nav = (CONTENT / "modules" / "ROOT" / "nav.adoc").read_text()
        pages = []
        for line in nav.splitlines():
            if "xref:" not in line:
                continue
            page = line.split("xref:", 1)[1].split("[", 1)[0]
            pages.append(page)
            self.assertTrue((PAGES / page).is_file(), page)
        self.assertCountEqual(pages, [page.name for page in PAGES.glob("*.adoc")])
        for name in (
            "incident-response.svg",
            "network-integration-matrix.png",
            "ran-dashboard.png",
            "network-crashloop-trigger.png",
            "network-cpu-trigger.png",
            "ran-antenna-incident.png",
        ):
            self.assertTrue((IMAGES / name).is_file(), name)

    def test_guide_references_shared_secrets_and_namespaces(self):
        details = (PAGES / "02-details.adoc").read_text()
        self.assertIn("adnr-aap-console", details)
        self.assertIn("hub-frontend-{app_namespace}", details)
        ran = (PAGES / "08-ran-workflow.adoc").read_text()
        self.assertIn("{edge_namespace}", ran)
        self.assertIn("adnr-ran-state", ran)
        for page in PAGES.glob("*.adoc"):
            text = page.read_text()
            self.assertNotIn("dark-noc-edge", text, page.name)
            self.assertNotIn("hub-frontend-hub.", text, page.name)


if __name__ == "__main__":
    quiet = "-q" in sys.argv
    verbosity = 0 if quiet else 2
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ShowroomRhdpContracts)
    result = unittest.TextTestRunner(verbosity=verbosity).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
