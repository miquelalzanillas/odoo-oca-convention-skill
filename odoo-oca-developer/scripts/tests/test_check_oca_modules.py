"""Offline tests of check_oca_modules.py: a fake Web answers instead of GitHub and PyPI."""
import importlib.util
import json
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "check_oca_modules.py"
spec = importlib.util.spec_from_file_location("check_oca_modules", SCRIPT)
oca = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oca)

RAW, API, PYPI = oca.RAW, oca.API, oca.PYPI


class FakeWeb:
    def __init__(self, pages):
        self.pages = pages
        self.asked = []

    def get(self, url):
        self.asked.append(url)
        page = self.pages.get(url, 404)
        return (page, "") if isinstance(page, int) or page is None else (200, page)

    def save(self):
        pass


def package(repo, releases):
    return json.dumps({"info": {"home_page": f"https://github.com/OCA/{repo}", "project_urls": {}},
                       "releases": {release: [] for release in releases}})


PAGES = {
    f"{RAW}/OCA/sale-workflow/19.0/sale_order_type/__manifest__.py": "{'name': 'Type', 'version': '19.0.1.6.2'}",
    f"{RAW}/OCA/sale-workflow/19.0/sale_old/__manifest__.py": "# comment\n{'name': 'Old', 'installable': False}",
    f"{RAW}/OCA/sale-workflow/19.0/README.md": "# sale-workflow",
    f"{RAW}/odoo/odoo/19.0/addons/project/__manifest__.py": "{'name': 'Project'}",
    f"{PYPI}/odoo-addon-project-task-default-stage/json": package("project", ["18.0.1.0.0", "19.0.1.0.0.6"]),
    f"{RAW}/OCA/project/19.0/project_task_default_stage/__manifest__.py": "{'name': 'Stage'}",
    f"{PYPI}/odoo-addon-connector-ecommerce/json": package("connector-ecommerce", ["16.0.1.0.0"]),
    f"{API}/repos/OCA/connector-ecommerce/branches/19.0": "{}",
    f"{API}/repos/OCA/old-repo": "{}",
    f"{API}/repos/OCA/offline": None,
    # Not migrated to 19.0 yet: installable in 18.0 (same repository), in 17.0 under the real repository, or only in 15.0.
    f"{RAW}/OCA/sale-workflow/18.0/sale_order_priority/__manifest__.py": "{'name': 'Priority', 'version': '18.0.1.0.0'}",
    f"{RAW}/OCA/sale-workflow/18.0/sale_old/__manifest__.py": "{'name': 'Old', 'version': '18.0.1.0.0'}",
    f"{PYPI}/odoo-addon-crm-lead-code/json": package("crm", ["17.0.1.0.0"]),
    f"{RAW}/OCA/crm/17.0/crm_lead_code/__manifest__.py": "{'name': 'Code'}",
    f"{RAW}/OCA/sale-workflow/15.0/sale_ancient/__manifest__.py": "{'name': 'Ancient'}",
    f"{PYPI}/odoo-addon-sale-ancient/json": package("sale-workflow", ["15.0.1.0.0"]),
    f"{API}/repos/OCA/sale-workflow/branches/19.0": "{}",
    f"{RAW}/OCA/old-repo/18.0/README.md": "# old-repo",
}


class CheckTests(unittest.TestCase):
    def row(self, repo, module, lang="en"):
        return oca.check(FakeWeb(PAGES), repo, module, "19.0", lang)

    def test_migrated_pending_core_and_moved_modules(self):
        self.assertEqual(self.row("sale-workflow", "sale_order_type")[2:4], (oca.OK, "migrated to 19.0 (version 19.0.1.6.2)"))
        self.assertEqual(self.row("sale-workflow", "sale_old")[2], oca.WARN)
        self.assertEqual(self.row("project", "project")[2:4], (oca.FAIL, "standard Odoo module (core), not OCA"))
        moved = self.row("project-task-default-stage", "project_task_default_stage")
        self.assertEqual(moved[2:4], (oca.FAIL, "not in OCA/project-task-default-stage: it is in OCA/project, migrated to 19.0"))
        self.assertEqual(self.row("connector-ecommerce", "connector_ecommerce")[3], "not migrated to 19.0; latest release 16.0")

    def test_modules_from_the_three_previous_versions_are_migration_candidates(self):
        priority = self.row("sale-workflow", "sale_order_priority")
        self.assertEqual(priority[2:4], (oca.WARN, "not migrated to 19.0; available in 18.0: migration candidate"))
        self.assertEqual(priority[4]["module"], "https://github.com/OCA/sale-workflow/tree/18.0/sale_order_priority")
        pending = self.row("sale-workflow", "sale_old")
        self.assertEqual(pending[2:4], (oca.WARN, "in the 19.0 branch but not installable; installable in 18.0: migration candidate"))
        moved = self.row("sale-workflow", "crm_lead_code", "es")
        self.assertEqual(moved[2:4], (oca.WARN, "no está en OCA/sale-workflow: es de OCA/crm, sin migrar a 19.0; "
                                                "disponible en 17.0: candidato a migración"))
        self.assertEqual(moved[4], {"repo": None, "module": "https://github.com/OCA/crm/tree/17.0/crm_lead_code"})
        # Four versions back is too old: not a candidate.
        self.assertEqual(self.row("sale-workflow", "sale_ancient")[2:4], (oca.FAIL, "not migrated to 19.0; latest release 15.0"))
        self.assertEqual(oca.previous_versions("19.0"), ["18.0", "17.0", "16.0"])

    def test_a_lookup_that_could_not_be_done_is_not_a_no(self):
        pages = dict(PAGES, **{f"{RAW}/OCA/sale-workflow/18.0/sale_rate_limited/__manifest__.py": None})
        self.assertEqual(oca.check(FakeWeb(pages), "sale-workflow", "sale_rate_limited", "19.0")[2], oca.UNKNOWN)
        # Before 10.0 the manifest is __openerp__.py.
        pages = {f"{RAW}/OCA/web/9.0/web_old/__openerp__.py": "{'name': 'Old web'}"}
        self.assertEqual(oca.check(FakeWeb(pages), "web", "web_old", "11.0")[3], "not migrated to 11.0; available in 9.0: migration candidate")

    def test_links_only_to_what_was_found(self):
        text = oca.run([("sale-workflow", "sale_order_type"), ("sale-workflow", "sale_order_priority"), ("project", "project"),
                        ("invented-repo", "invented_module"), ("old-repo", None)], "19.0", FakeWeb(PAGES), "es")
        self.assertIn("| [OCA/sale-workflow](https://github.com/OCA/sale-workflow/tree/19.0) | "
                      "[`sale_order_type`](https://github.com/OCA/sale-workflow/tree/19.0/sale_order_type) | ✅", text)
        self.assertIn("[`sale_order_priority`](https://github.com/OCA/sale-workflow/tree/18.0/sale_order_priority) | ⚠️", text)
        self.assertIn("[`project`](https://github.com/odoo/odoo/tree/19.0/addons/project) | ❌", text)
        self.assertIn("| OCA/invented-repo | `invented_module` | ❌", text)
        self.assertIn("| [OCA/old-repo](https://github.com/OCA/old-repo/tree/18.0) | — | ⚠️ el repositorio aún no tiene rama 19.0; "
                      "última rama 18.0", text)
        self.assertTrue(text.endswith("OCA_CHECK: 5 checked, 1 ok, 2 to migrate, 2 wrong, 0 unverified"))

    def test_repositories_and_branches(self):
        self.assertEqual(self.row("sale-workflow", None)[2], oca.OK)
        self.assertEqual(self.row("old-repo", None)[3], "the repository has no 19.0 branch yet; latest branch 18.0: its modules need migration")
        self.assertEqual(self.row("old-repo", None)[2], oca.WARN)
        self.assertEqual(self.row("invented-repo", None)[3], "the repository does not exist in the OCA")
        self.assertEqual(self.row("offline", None)[2], oca.UNKNOWN)
        self.assertEqual(self.row("invented-repo", "invented_module")[3], "the repository does not exist in the OCA")

    def test_spanish_table_and_summary(self):
        text = oca.run([("sale-workflow", "sale_order_type"), ("project", "project")], "19.0", FakeWeb(PAGES), "es")
        self.assertIn("| Repositorio | Módulo | Rama 19.0 |", text)
        self.assertIn("migrado a 19.0", text)
        self.assertIn("módulo estándar de Odoo", text)
        self.assertTrue(text.endswith("OCA_CHECK: 2 checked, 1 ok, 0 to migrate, 1 wrong, 0 unverified"))


class ExtractTests(unittest.TestCase):
    def test_tables_lists_and_paths(self):
        text = "\n".join([
            "| **OCA/sale-workflow** | `sale_order_type`, `sale_automatic_workflow` | tipos |",
            "- OCA/queue (queue_job)",
            "- OCA/event → event_registration_partner_unique, event_sale_reservation",
            "| OCA/contract | contratos |",
            "Ver OCA/project/project_task_default_stage y OCA/web: `web_responsive`",
            "OCA/sale-workflow repetido",
        ])
        self.assertEqual(oca.extract(text), [
            ("sale-workflow", "sale_order_type"), ("sale-workflow", "sale_automatic_workflow"), ("queue", "queue_job"),
            ("event", "event_registration_partner_unique"), ("event", "event_sale_reservation"), ("contract", None),
            ("project", "project_task_default_stage"), ("web", "web_responsive")])

    def test_a_table_copied_from_this_script_is_read_back(self):
        text = ("| [OCA/sale-workflow](https://github.com/OCA/sale-workflow/tree/19.0) | "
                "[`sale_order_type`](https://github.com/OCA/sale-workflow/tree/19.0/sale_order_type) | ✅ |")
        self.assertEqual(oca.extract(text), [("sale-workflow", "sale_order_type")])

    def test_github_urls_name_repositories_and_modules(self):
        text = "\n".join([
            "- [Sale workflow](https://github.com/OCA/sale-workflow/tree/19.0) para tipos de pedido",
            "- https://github.com/OCA/contract/tree/19.0/contract",
            "- https://github.com/OCA/web.git y https://example.com/OCA/fake",
        ])
        self.assertEqual(oca.extract(text), [("sale-workflow", None), ("contract", "contract"), ("web", None)])

    def test_arguments(self):
        self.assertEqual(oca.parse_item("OCA/sale-workflow/sale_order_type"), ("sale-workflow", "sale_order_type"))
        self.assertEqual(oca.parse_item("contract"), ("contract", None))
        for bad in ("OCA/a/b/c", "OCA/../x", "OCA/repo/Bad-Name", "https://evil/x"):
            with self.assertRaises(ValueError):
                oca.parse_item(bad)
        self.assertEqual(oca.main(["--version", "17.5", "OCA/contract"]), 2)


if __name__ == "__main__":
    unittest.main()
