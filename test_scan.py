import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from project import Project

HERE = Path(__file__).resolve().parent
CODE = ("specx", "scan.py", "serve.py", "project.py", "notes.py", "view.html", "review.js", "review.css")


class SpecxCase(unittest.TestCase):
    """A copy of Specx pointed at a small project, to run the way a person does."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.specx = Path(temp.name) / "specx"
        self.app = Path(temp.name) / "my-app"
        self.specx.mkdir()
        for name in CODE:
            shutil.copy(HERE / name, self.specx)
        for name in ("shared", "server", "web"):
            self.write(f"{name}/package.json", json.dumps({"name": f"@my-app/{name}"}))
        self.write("shared/src/index.ts", "export const limit = 1;\n")
        self.write("server/src/index.ts", 'import { limit } from "@my-app/shared";\nexport const port = limit;\n')
        self.write("web/src/index.ts", 'import { port } from "@my-app/server";\nexport const url = port;\n')
        self.write("docker-compose.yml", "services:\n  app:\n    image: my-app:dev\n  db:\n    image: postgres:16\n")
        subprocess.run(["git", "init", "-q", str(self.app)], check=True)
        self.config = json.loads((HERE / "specx.example.json").read_text())
        self.config["repo"] = str(self.app)

    def write(self, name, text):
        file = self.app / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def run_specx(self, script="scan.py"):
        return subprocess.run([sys.executable, script], cwd=self.specx, capture_output=True, text=True, timeout=30)

    def scan(self):
        (self.specx / "specx.local.json").write_text(json.dumps(self.config))
        result = self.run_specx()
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads((self.specx / "graph.json").read_text())


class ScanTests(SpecxCase):
    def test_the_example_config_draws_its_packages_and_the_import_that_breaks_a_rule(self):
        graph = self.scan()
        self.assertEqual([p["id"] for p in graph["packages"]], ["@my-app/shared", "@my-app/server", "@my-app/web"])
        self.assertEqual(graph["packages"][0]["at"], [390, 40])
        self.assertEqual(graph["packages"][0]["path"], "shared/")
        self.assertEqual([(row["from"], row["to"]) for row in graph["outside"]], [("@my-app/web", "@my-app/server")])
        self.assertEqual(graph["name"], "my-app")

    def test_an_empty_list_allows_nothing_and_no_list_is_no_rule(self):
        self.config["packages"][2]["may_import"] = []
        self.assertEqual(len(self.scan()["outside"]), 1)
        del self.config["packages"][2]["may_import"]
        self.assertEqual(self.scan()["outside"], [])

    def test_an_export_for_tests_is_flagged_only_outside_a_test_file(self):
        self.write("shared/src/testing.ts", "export const fake = 1;\n")
        for name in ("server/src/live.ts", "server/src/live.test.ts"):
            self.write(name, 'import { fake } from "@my-app/shared/testing";\nexport const x = fake;\n')
        flagged = [row for row in self.scan()["outside"] if row["from"] == "@my-app/server"]
        self.assertEqual([(row["file"], row["why"]) for row in flagged],
                         [("server/src/live.ts", "production file imports @my-app/shared/testing")])

    def test_the_count_on_a_line_tells_a_known_import_from_a_new_one(self):
        self.write("server.specx.md", '---\npackage: "@my-app/server"\nmay_import: ["@my-app/shared"]\n---\n')
        self.write("web.specx.md", '---\npackage: "@my-app/web"\nmay_import: ["@my-app/shared"]\nknown: [web/src/index.ts]\n---\n')
        self.write("server/src/page.ts", 'import { url } from "@my-app/web";\nexport const page = url;\n')
        self.write("shared/src/old.ts", 'import { port } from "@my-app/server";\nexport const a = port;\n')
        self.write("shared/src/new.ts", 'import { port } from "@my-app/server";\nexport const b = port;\n')
        self.write("shared.specx.md", '---\npackage: "@my-app/shared"\nmay_import: []\nknown: [shared/src/old.ts]\n---\n')
        edges = {(edge["from"], edge["to"]): edge for edge in self.scan()["edges"]}
        counts = {key: (edge["imports"], edge["outside"], edge["known"]) for key, edge in edges.items()}
        self.assertEqual(counts[("@my-app/web", "@my-app/server")], (1, 1, 1), "only known")
        self.assertEqual(counts[("@my-app/server", "@my-app/web")], (1, 1, 0), "only new")
        self.assertEqual(counts[("@my-app/shared", "@my-app/server")], (2, 2, 1), "one of each")
        self.assertEqual(counts[("@my-app/server", "@my-app/shared")], (1, 0, 0), "inside the rules")
        files = {row["file"]: row["known_why"] for row in edges[("@my-app/shared", "@my-app/server")]["files"]}
        self.assertEqual([len(files["shared/src/old.ts"]), len(files["shared/src/new.ts"])], [1, 0])

    def test_an_import_that_breaks_a_known_rule_and_a_new_one_is_new(self):
        self.write("web.specx.md", '---\npackage: "@my-app/web"\nmay_import: ["@my-app/shared"]\nknown: [web/src/index.ts]\n---\n')
        self.write("server.specx.md", '---\npackage: "@my-app/server"\n---\n')
        self.write("server/src/index.ts.specx.md", "---\nonly_tests: true\n---\n")
        edge = next(edge for edge in self.scan()["edges"] if (edge["from"], edge["to"]) == ("@my-app/web", "@my-app/server"))
        self.assertEqual((edge["outside"], edge["known"]), (1, 0))
        self.assertEqual(len(edge["files"][0]["why"]), 2)
        self.assertEqual(len(edge["files"][0]["known_why"]), 1)

    def test_the_projects_own_image_is_not_a_dependency(self):
        images = [row["name"] for row in self.scan()["project"]["runtime"]]
        self.assertIn("Postgres", images)
        self.assertNotIn("My App", images)

    def test_without_a_config_or_a_project_it_says_what_to_do(self):
        for script in ("scan.py", "serve.py"):
            result = self.run_specx(script)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Copy specx.example.json", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        self.config["repo"] = str(self.app / "gone")
        (self.specx / "specx.local.json").write_text(json.dumps(self.config))
        self.assertIn("does not exist", self.run_specx().stderr)


def private_names(config):
    """What must not appear here: who the project is, and its packages with their roles, wherever they are written."""
    packages = config.get("packages", []) + Project(Path(config["repo"]).expanduser(), config).packages
    names = {config["id"], str(Path.home())}
    names.update(item["name"] for item in packages if item.get("name", "").startswith("@"))
    names.update(item["role"] for item in packages if item.get("role"))
    return names


def private_project():
    """The configured project, when its settings say it is private and this copy is a git checkout."""
    file = HERE / "specx.local.json"
    config = json.loads(file.read_text()) if file.is_file() else {}
    return config if config.get("private") and (HERE / ".git").exists() else None


@unittest.skipUnless(private_project(), "no private project configured here")
class PublicTests(unittest.TestCase):
    """This repository is public. The project it draws may not be."""

    def test_nothing_in_git_names_the_private_project(self):
        names = private_names(private_project())
        self.assertGreater(len(names), 2, "No package of the private project was found, so this test would check almost nothing")
        tracked = subprocess.run(["git", "ls-files", "-z"], cwd=HERE, capture_output=True, text=True, check=True).stdout
        for file in filter(None, tracked.split("\0")):
            text = (HERE / file).read_text(errors="replace")
            for name in names:
                self.assertNotIn(name, text, f"{file} names the private project")


if __name__ == "__main__":
    unittest.main()
