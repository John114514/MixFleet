"""Architecture fitness: desktop-specific logic stays behind adapters; contracts stay platform-free."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ALLOWLIST_PATH = ROOT / "contracts" / "desktop-specific-allowlist.v1.json"
MATRIX_PATH = ROOT / "contracts" / "capability-matrix.v1.json"
CASES_DIR = ROOT / "contracts" / "cases"
SCHEMA_DIR = ROOT / "contracts" / "schema"
GOLDEN_DIR = ROOT / "contracts" / "golden"
DOCS_DIR = ROOT / "docs"

FORBIDDEN_IMPORTS = {"subprocess", "sys", "ctypes", "winreg"}
FORBIDDEN_ATTR_CHAINS = {"os.name", "os.startfile", "sys.platform"}
FORBIDDEN_LITERALS = (
    "C:/Windows",
    "C:\\Windows",
    "msyh",
    "PingFang",
    "CREATE_NO_WINDOW",
    "PLAYWRIGHT_BROWSERS_PATH",
    "chrome.exe",
    "chrome-win",
    "sau.exe",
    "sau.cmd",
    "sau.bat",
    "xdg-open",
    "ffmpeg.exe",
    "ffprobe.exe",
    ".cmd",
    ".bat",
)

REQUIRED_CAPABILITIES = {
    "import_materials",
    "probe_media",
    "mix_plan",
    "render_mix",
    "preview_sample",
    "qr_login",
    "publish_video",
    "schedule_publish",
    "task_queue_retry",
    "crash_recovery",
    "notification",
}


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def scan_platform_markers(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                docstrings.add(id(body[0].value))
    hits: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_IMPORTS:
                    hits.add(f"import:{root}")
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                root = node.module.split(".")[0]
                if root in FORBIDDEN_IMPORTS:
                    hits.add(f"import:{root}")
        elif isinstance(node, ast.Attribute):
            chain = _dotted(node)
            if chain in FORBIDDEN_ATTR_CHAINS:
                hits.add(f"attr:{chain}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            for literal in FORBIDDEN_LITERALS:
                if literal in node.value:
                    hits.add(f"literal:{literal}")
    return hits


def production_modules() -> list[Path]:
    files = [p for p in (ROOT / "mixfleet").rglob("*.py") if "__pycache__" not in p.parts]
    files.append(ROOT / "app.py")
    return sorted(files)


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


class ArchitectureFitnessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.allowlist = load_json(ALLOWLIST_PATH)
        cls.allowed_modules = {entry["module"] for entry in cls.allowlist["allowed"]}
        cls.shared_core = list(cls.allowlist["shared_core"])

    def test_allowlist_structure(self):
        data = self.allowlist
        self.assertEqual(data["contract"], "mixfleet.desktop-specific-allowlist")
        self.assertEqual(data["version"], 1)
        self.assertTrue(data["allowed"])
        for entry in data["allowed"]:
            with self.subTest(module=entry["module"]):
                self.assertTrue((ROOT / entry["module"]).is_file())
                self.assertTrue(entry["role"].strip())
                self.assertTrue(entry["reasons"])
                self.assertTrue(all(str(r).strip() for r in entry["reasons"]))
        for module in self.shared_core:
            self.assertTrue((ROOT / module).is_file(), module)
        self.assertFalse(set(self.shared_core) & self.allowed_modules)
        for entry in data["test_support"]:
            self.assertTrue((ROOT / entry["module"]).is_file(), entry["module"])

    def test_shared_core_modules_have_no_platform_markers(self):
        for module in self.shared_core:
            with self.subTest(module=module):
                hits = scan_platform_markers(ROOT / module)
                self.assertEqual(sorted(hits), [], f"{module} must stay platform-neutral, found {sorted(hits)}")

    def test_platform_markers_only_in_allowlisted_adapters(self):
        offenders: dict[str, list[str]] = {}
        scanned: dict[str, list[str]] = {}
        for path in production_modules():
            hits = sorted(scan_platform_markers(path))
            if hits:
                scanned[rel(path)] = hits
                if rel(path) not in self.allowed_modules:
                    offenders[rel(path)] = hits
        self.assertEqual(offenders, {}, f"desktop-specific logic outside allowlist: {offenders}")
        stale = sorted(self.allowed_modules - set(scanned))
        self.assertEqual(stale, [], f"allowlist entries with no desktop markers left: {stale}")

    def test_desktop_adapter_holds_the_expected_knowledge(self):
        hits = scan_platform_markers(ROOT / "mixfleet" / "adapters" / "desktop.py")
        for expected in ("literal:C:/Windows", "literal:ffmpeg.exe", "attr:os.name", "attr:os.startfile", "attr:sys.platform"):
            self.assertIn(expected, hits)

    def test_contract_artifacts_are_platform_free(self):
        literals = self.allowlist["forbidden_literals_in_platform_free_artifacts"]
        for directory in self.allowlist["platform_free_dirs"]:
            base = ROOT / directory
            self.assertTrue(base.is_dir(), directory)
            for path in sorted(base.rglob("*")):
                if not path.is_file():
                    continue
                text = path.read_text(encoding="utf-8")
                for literal in literals:
                    with self.subTest(file=rel(path), literal=literal):
                        self.assertNotIn(literal, text)

    def test_case_and_schema_files_are_well_formed(self):
        case_files = sorted(CASES_DIR.glob("*.json"))
        self.assertGreaterEqual(len(case_files), 7)
        for path in case_files:
            with self.subTest(case_file=path.name):
                data = load_json(path)
                self.assertTrue(str(data.get("contract", "")).startswith("mixfleet.contract-cases."))
                self.assertEqual(data.get("version"), 1)
                self.assertTrue(data.get("kind"))
                self.assertTrue(data.get("notes"))
        schema_files = sorted(SCHEMA_DIR.glob("*.json"))
        expected_schemas = {
            "mix-plan.v1.schema.json",
            "render-spec.v1.schema.json",
            "settings.v1.schema.json",
            "state.v1.schema.json",
            "task-log-event.v1.schema.json",
            "publish-receipt.v1.schema.json",
            "migration-manifest.v1.schema.json",
            "golden-artifact.v1.schema.json",
        }
        self.assertTrue(expected_schemas.issubset({p.name for p in schema_files}))
        for path in schema_files:
            with self.subTest(schema_file=path.name):
                schema = load_json(path)
                self.assertEqual(schema.get("$schema"), "http://json-schema.org/draft-07/schema#")
                self.assertEqual(schema.get("type"), "object")

    def test_capability_matrix_covers_required_abilities(self):
        matrix = load_json(MATRIX_PATH)
        self.assertEqual(matrix["contract"], "mixfleet.capability-matrix")
        self.assertEqual(matrix["version"], 1)
        legend = matrix["status_legend"]
        self.assertEqual(set(legend), {"yes", "partial", "no", "restricted"})
        capabilities = matrix["capabilities"]
        ids = [cap["id"] for cap in capabilities]
        self.assertEqual(len(ids), len(set(ids)), "capability ids must be unique")
        self.assertTrue(REQUIRED_CAPABILITIES.issubset(set(ids)), REQUIRED_CAPABILITIES - set(ids))
        for cap in capabilities:
            with self.subTest(capability=cap["id"]):
                self.assertTrue(cap["name"].strip())
                self.assertTrue(cap["acceptance"].strip())
                for platform in ("desktop", "android"):
                    for phase in ("current", "target"):
                        cell = cap[platform][phase]
                        self.assertIn(cell["status"], legend)
                        self.assertTrue(cell["note"].strip())
                self.assertIsInstance(cap["constraints"], list)
                for constraint in cap["constraints"]:
                    self.assertIn(constraint["platform"], ("desktop", "android", "both"))
                    self.assertTrue(constraint["reason"].strip())
        # Every non-trivial gap must name a constraint reason.
        for cap in capabilities:
            if cap["android"]["current"]["status"] in ("no", "partial", "restricted"):
                self.assertTrue(cap["constraints"], f"{cap['id']} needs at least one recorded constraint")

    def test_capability_matrix_markdown_is_up_to_date(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "contracts" / "tools" / "render_capability_matrix.py"), "--check"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertTrue((DOCS_DIR / "architecture" / "capability-matrix.md").is_file())

    def test_contract_and_architecture_docs_exist(self):
        expected = [
            DOCS_DIR / "contracts" / "README.md",
            DOCS_DIR / "contracts" / "task-state-machine.md",
            DOCS_DIR / "contracts" / "mix-plan-and-render.md",
            DOCS_DIR / "contracts" / "publish-and-accounts.md",
            DOCS_DIR / "contracts" / "storage-schema-v1.md",
            DOCS_DIR / "contracts" / "migration-package.md",
            DOCS_DIR / "architecture" / "capability-matrix.md",
            DOCS_DIR / "architecture" / "ports-and-adapters.md",
            DOCS_DIR / "architecture" / "legacy-conformance.md",
            ROOT / "contracts" / "README.md",
        ]
        for path in expected:
            with self.subTest(doc=rel(path)):
                self.assertTrue(path.is_file(), rel(path))
                self.assertGreater(len(path.read_text(encoding="utf-8")), 200)


if __name__ == "__main__":
    unittest.main()
