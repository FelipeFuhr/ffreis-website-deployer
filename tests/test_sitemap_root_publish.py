#!/usr/bin/env python3
"""Contract tests for deploy.yml's sitemap-base-url pass-through and the
root-level robots.txt/sitemap.xml publish step — the `publish.base_url` and
`publish.root_sitemap_robots` inventory fields.

Background: every language-prefixed deployment (vanessa-sogari-website's
pt/en, petlook.app's pt/en/jp) publishes under a sub-prefix and never touches
its bucket root, so the domain root's /robots.txt and /sitemap.xml 403 even
though each language's own committed robots.txt already advertises absolute
`Sitemap:` URLs under /pt/sitemap.xml, /en/sitemap.xml. Separately, the build
step never passed `-sitemap-base-url` to the compiler at all, so a real
deploy generated NO sitemap.xml for any site relying on automatic generation
(a site with its own committed sitemap.yaml, e.g. flemming-website, was
unaffected — see test_sitemap_base_url_is_a_no_op_for_a_site_with_sitemap_yaml).

These tests run the REAL config-resolution script body extracted from
deploy.yml, not a reimplementation — the one thing this file must never do is
restate the script's logic.

Run with: make test   (or: python3 tests/test_sitemap_root_publish.py)
"""

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPLOY_YML = REPO_ROOT / ".github" / "workflows" / "deploy.yml"

CONFIG_STEP = "Parse inventory and resolve deployments"
DEPLOYMENTS_JSON_DELIM = "DEPLOYMENTS_JSON_EOF"

# Modeled on inventory/vanessa-sogari/vanessa-sogari.yaml: two deployments
# (pt/en) sharing one bucket, each under its own language prefix, neither at
# the bucket root.
BILINGUAL_INVENTORY = {
    "website": "example-bilingual",
    "github_environment": "example-prod",
    "sources": {
        "website": {"repo": "FelipeFuhr/example-website", "ref": "main"},
        "data": {"repo": "FelipeFuhr/example-data", "ref": "main"},
    },
    "compiler": {"repo": "FelipeFuhr/ffreis-website-compiler", "ref": "main"},
    "builds": {"bucket": "example-website-builds-prod", "region": "us-east-1"},
    "publish": {"bucket": "example-website-prod", "region": "us-east-1"},
    "deployments": {
        "pt": {"sources": {"data": {"subpath": "data/pt/"}}, "publish": {"prefix": "pt/"}},
        "en": {"sources": {"data": {"subpath": "data/en/"}}, "publish": {"prefix": "en/"}},
    },
}

# Modeled on inventory/forma/forma.yaml and inventory/knowalchemy/knowalchemy.yaml:
# no `deployments:` key at all -- the legacy single production entry, which
# publishes at the bucket root (publish.prefix unset -> "").
LEGACY_ROOT_INVENTORY = {
    "website": "example-legacy",
    "github_environment": "prod",
    "sources": {
        "website": {"repo": "FelipeFuhr/example-website", "ref": "main"},
    },
    "compiler": {"repo": "FelipeFuhr/ffreis-website-compiler", "ref": "main"},
    "builds": {"bucket": "example-legacy-builds", "region": "us-east-1"},
    "publish": {"bucket": "example-legacy-prod", "region": "us-east-1"},
}


def load_config_steps():
    with DEPLOY_YML.open() as f:
        doc = yaml.safe_load(f)
    return doc["jobs"]["config"]["steps"]


def find_step(steps, name):
    matches = [s for s in steps if s.get("name") == name]
    if len(matches) != 1:
        raise KeyError(f"expected exactly 1 step named {name!r}, found {len(matches)}")
    return matches[0]


class TestSitemapAndRootPublishResolve(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = find_step(load_config_steps(), CONFIG_STEP)["run"]

    def test_locator_is_not_vacuous(self):
        with self.assertRaises(KeyError):
            find_step(load_config_steps(), "No Such Step In This Workflow")

    def run_resolve(self, inventory, deployment_name="", expect_failure=False):
        """Write a synthetic inventory fixture, run the REAL config step's
        script against it, and return (deployments_by_name, result).

        deployments_by_name is None when expect_failure is True."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        workspace = Path(tmp.name)
        (workspace / f"{inventory['website']}.yaml").write_text(yaml.safe_dump(inventory))

        github_output = workspace / "github_output"
        github_output.write_text("")

        env = dict(os.environ)
        env.update(
            WEBSITE_NAME=inventory["website"],
            DEPLOYMENT_NAME=deployment_name,
            GITHUB_EVENT_NAME="workflow_dispatch",
            GITHUB_OUTPUT=str(github_output),
        )
        result = subprocess.run(
            ["bash", "-c", self.script], cwd=workspace, env=env, capture_output=True, text=True
        )

        if expect_failure:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            return None, result

        self.assertEqual(result.returncode, 0, result.stderr)
        output = github_output.read_text()
        marker = f"deployments_json<<{DEPLOYMENTS_JSON_DELIM}\n"
        start = output.index(marker) + len(marker)
        end = output.index(f"\n{DEPLOYMENTS_JSON_DELIM}", start)
        deployments = json.loads(output[start:end])
        return {d["name"]: d for d in deployments}, result

    # ── no opt-in: must be a pure no-op for every existing site ────────────

    def test_no_base_url_is_a_no_op_for_every_field(self):
        deployed, _ = self.run_resolve(BILINGUAL_INVENTORY)
        for name, d in deployed.items():
            self.assertEqual(d["base_url"], "", name)
            self.assertEqual(d["sitemap_base_url"], "", name)
            self.assertEqual(d["root_sitemap_robots"], "", name)
            self.assertEqual(d["root_sitemap_entries"], "", name)

    # ── sitemap_base_url: mirrors each site's own Makefile pattern ─────────

    def test_sitemap_base_url_carries_each_deployments_own_prefix(self):
        inv = copy.deepcopy(BILINGUAL_INVENTORY)
        inv["publish"]["base_url"] = "https://example.com"
        deployed, _ = self.run_resolve(inv)
        self.assertEqual(deployed["pt"]["sitemap_base_url"], "https://example.com/pt")
        self.assertEqual(deployed["en"]["sitemap_base_url"], "https://example.com/en")

    def test_sitemap_base_url_has_no_prefix_suffix_for_a_root_deployment(self):
        inv = copy.deepcopy(LEGACY_ROOT_INVENTORY)
        inv["publish"]["base_url"] = "https://example.com"
        deployed, _ = self.run_resolve(inv)
        self.assertEqual(deployed["production"]["sitemap_base_url"], "https://example.com")

    def test_trailing_slash_on_base_url_does_not_double_up(self):
        inv = copy.deepcopy(BILINGUAL_INVENTORY)
        inv["publish"]["base_url"] = "https://example.com/"
        deployed, _ = self.run_resolve(inv)
        self.assertEqual(deployed["pt"]["sitemap_base_url"], "https://example.com/pt")

    # ── root_sitemap_robots: the opt-in guard and its consequences ─────────

    def test_root_sitemap_robots_without_base_url_fails_the_config_job(self):
        inv = copy.deepcopy(BILINGUAL_INVENTORY)
        inv["publish"]["root_sitemap_robots"] = True
        _, result = self.run_resolve(inv, expect_failure=True)
        self.assertIn("publish.base_url is not set", result.stderr)

    def test_root_sitemap_robots_with_base_url_resolves_entries_for_every_sibling(self):
        inv = copy.deepcopy(BILINGUAL_INVENTORY)
        inv["publish"]["base_url"] = "https://example.com"
        inv["publish"]["root_sitemap_robots"] = True
        deployed, _ = self.run_resolve(inv)
        expected_entries = "https://example.com/en/sitemap.xml https://example.com/pt/sitemap.xml"
        for name in ("pt", "en"):
            self.assertEqual(deployed[name]["root_sitemap_robots"], "true")
            self.assertEqual(deployed[name]["root_sitemap_entries"], expected_entries)
            self.assertEqual(deployed[name]["root_is_managed"], "")

    def test_a_partial_dispatch_still_sees_the_sibling_it_did_not_select(self):
        # The exact scenario the orphan-scan's managed_prefixes already solves
        # for: `deployment_name=en` must still carry pt's sitemap URL in its
        # own root_sitemap_entries, or a single-language redeploy would
        # silently drop the other language from the published index.
        inv = copy.deepcopy(BILINGUAL_INVENTORY)
        inv["publish"]["base_url"] = "https://example.com"
        inv["publish"]["root_sitemap_robots"] = True
        deployed, _ = self.run_resolve(inv, deployment_name="en")
        self.assertEqual(list(deployed), ["en"])
        self.assertIn("https://example.com/pt/sitemap.xml", deployed["en"]["root_sitemap_entries"])
        self.assertIn("https://example.com/en/sitemap.xml", deployed["en"]["root_sitemap_entries"])

    def test_exactly_one_sibling_is_the_root_sitemap_owner(self):
        inv = copy.deepcopy(BILINGUAL_INVENTORY)
        inv["publish"]["base_url"] = "https://example.com"
        inv["publish"]["root_sitemap_robots"] = True
        deployed, _ = self.run_resolve(inv)
        owners = [name for name, d in deployed.items() if d["is_root_sitemap_owner"] == "true"]
        self.assertEqual(owners, ["en"])  # alphabetically first of "en"/"pt"

    def test_a_legacy_root_publishing_site_is_already_root_is_managed(self):
        # root_sitemap_robots is meaningless (and harmless) here: the single
        # deployment already owns the bucket root through its ordinary sync,
        # so the promote job's publish step is gated off by root_is_managed.
        inv = copy.deepcopy(LEGACY_ROOT_INVENTORY)
        inv["publish"]["base_url"] = "https://example.com"
        inv["publish"]["root_sitemap_robots"] = True
        deployed, _ = self.run_resolve(inv)
        self.assertEqual(deployed["production"]["root_is_managed"], "true")


if __name__ == "__main__":
    sys.exit(0 if unittest.main(exit=False, verbosity=2).result.wasSuccessful() else 1)
