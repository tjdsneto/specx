import json
import os
import re
import subprocess
import sys
import unittest

from notes import read_note
from test_scan import SpecxCase, private_names

SERVER = 'import { port } from "@my-app/server";\n'


class CheckCase(SpecxCase):
    """The small project with a note for each package. Everything agrees until a test changes something."""

    def setUp(self):
        super().setUp()
        self.write("web/src/index.ts", 'import { limit } from "@my-app/shared";\nexport const url = limit;\n')
        self.write("shared.specx.md", '---\npackage: "@my-app/shared"\nmay_import: []\n---\nThe types everyone uses.\n')
        for name in ("server", "web"):
            self.write(f"{name}.specx.md", f'---\npackage: "@my-app/{name}"\nmay_import: ["@my-app/shared"]\n---\nThe {name}.\n')

    def check(self, *args, **options):
        """Returns the exit code, the disagreements, and everything it printed."""
        result = subprocess.run([str(self.specx / "specx"), "check", *map(str, args or [self.app])],
                                capture_output=True, text=True, timeout=30, **options)
        self.assertNotIn("Traceback", result.stderr)
        rows = [line for line in result.stdout.splitlines() if re.match(r"[^ ]+:\d+: ", line)]
        return result.returncode, rows, result.stdout + result.stderr

    def assertDisagrees(self, *rows):
        code, found, output = self.check()
        self.assertEqual(found, list(rows), output)
        self.assertEqual(code, 1, output)

    def assertAgrees(self):
        code, _, output = self.check()
        self.assertEqual(code, 0, output)
        self.assertRegex(output, r"^/.* TypeScript files\. Everything agrees\.\n$")

    def assertNotChecked(self, *lines, code=0):
        """What it lists as not checked, and that it does not say that everything agrees."""
        found, rows, output = self.check()
        self.assertEqual((found, rows if code == 0 else []), (code, []), output)
        self.assertEqual([line[2:] for line in output.splitlines() if line.startswith("  ")], list(lines), output)
        self.assertNotIn("Everything agrees", output)

    def lock(self, path):
        """Nobody can open this file or folder until the test ends."""
        if os.geteuid() == 0:
            self.skipTest("the administrator can open everything")
        self.addCleanup((self.app / path).chmod, 0o755)
        (self.app / path).chmod(0)


class RuleTests(CheckCase):
    def test_it_says_what_it_checked_and_ends_with_0(self):
        code, _, output = self.check()
        self.assertEqual(code, 0, output)
        self.assertIn("3 notes, 3 rules, 3 TypeScript files. Everything agrees.", output)

    def test_every_way_to_import_another_package_follows_the_rule(self):
        for text, line in (
            (SERVER, 1),
            ('import {\n    port,\n} from "@my-app/server";\n', 3),
            ('export const a = 1;\nexport { port } from "@my-app/server";\n', 2),
            ('const a = await import("@my-app/server");\n', 1),
            ('import a = require("@my-app/server");\n', 1),
            ('import "@my-app/server";\n', 1),
            ('import "react"; import { port } from "@my-app/server";\n', 1),
            ('export const a = {\n}import { port } from "@my-app/server";\n', 2),
            ('import {port}from "@my-app/server";\n', 1),
            ('import{port} from"@my-app/server";\n', 1),
            ('import type { Port } from "@my-app/server";\n', 1),
            ('import server, * as all from "@my-app/server";\n', 1),
            ('export * as server from "@my-app/server";\n', 1),
            ('import { "a b" as port } from "@my-app/server";\n', 1),
            ('\ufeffimport { port } from "@my-app/server";\n', 1),
            ('const a = await import(`@my-app/server`);\n', 1),
            ('const a = await import(/* later */ "@my-app/server");\n', 1),
            ('const all = [...require("@my-app/server")];\n', 1),
            ('/*\n Who\n*/ import { port } from "@my-app/server";\n', 3),
            ('import {\n    limit, // was from "./old"\n    port,\n} from "@my-app/server";\n', 4),
            ('export const all = "src/**";\nimport "@my-app/server"; // */\n', 2),
            ('export const page = `https://a.example/${1}`; import "@my-app/server";\n', 1),
        ):
            with self.subTest(text):
                self.write("web/src/other.ts", text)
                self.assertDisagrees(f"web/src/other.ts:{line}: imports @my-app/server. web.specx.md:3 allows only @my-app/shared")

    def test_a_comment_is_not_an_import(self):
        self.write("web/src/other.ts", """export const a = 1;
// moved here from "@my-app/server"
// const b = await import("@my-app/server");
/* import "@my-app/server"; */
/**
 * @type {import("@my-app/server").Port}
 */
import {
    limit,
    // this one came from "../old"
    limits,
} from "@my-app/server";
/* eslint-disable */ import "@my-app/server";
""")
        why = "imports @my-app/server. web.specx.md:3 allows only @my-app/shared"
        self.assertDisagrees(f"web/src/other.ts:12: {why}", f"web/src/other.ts:13: {why}")

    def test_what_only_looks_like_an_import(self):
        for text in (
            '/*\nimport { port } from "@my-app/server";\n*/\n',
            'export const a = 1; // it came from "@my-app/server"\n',
            'export const a = 1;\nthrow new Error("never take it from \'@my-app/server\'");\n',
            'export const a = 1;\nthrow new Error(`import "@my-app/server"`);\n',
            'export const a = tools.require("@my-app/server");\n',
            'export const a = await import(`@my-app/server/${name}`);\n',
            'export const tick = /`/;\n// was `import("@my-app/server")\n',
            'export const tick = (text) => /`/.test(text);\n// was `import("@my-app/server")\n',
        ):
            with self.subTest(text):
                self.write("web/src/other.ts", text)
                self.assertAgrees()

    def test_both_kinds_of_typescript_file_are_read_and_both_kinds_of_test(self):
        self.write("web/src/page.tsx", SERVER)
        self.assertDisagrees("web/src/page.tsx:1: imports @my-app/server. web.specx.md:3 allows only @my-app/shared")
        self.write("web/src/page.tsx", "export const page = 1;\n")
        self.write("web/src/page.tsx.specx.md", "---\nonly_tests: true\n---\n")
        for name in ("a.test.ts", "b.test.tsx", "c.tsx"):
            self.write(f"web/src/{name}", 'import { page } from "./page.jsx";\n')
        self.assertDisagrees("web/src/c.tsx:1: imports ./page.jsx, which only a test may import (web/src/page.tsx.specx.md:2)")

    def test_an_import_that_breaks_two_rules_is_two_disagreements(self):
        self.write("server/src/index.ts.specx.md", "---\nonly_tests: true\n---\n")
        self.write("web/src/other.ts", SERVER)
        self.assertDisagrees("web/src/other.ts:1: imports @my-app/server, which only a test may import (server/src/index.ts.specx.md:2)",
                             "web/src/other.ts:1: imports @my-app/server. web.specx.md:3 allows only @my-app/shared")

    def test_the_name_in_the_note_is_enough_to_know_a_package(self):
        self.write("web/src/other.ts", SERVER)
        for manifest in ('{"name": "old-server"}', "{}", None):
            with self.subTest(manifest):
                if manifest:
                    self.write("server/package.json", manifest)
                else:
                    (self.app / "server/package.json").unlink()
                self.assertDisagrees("web/src/other.ts:1: imports @my-app/server. web.specx.md:3 allows only @my-app/shared")
        self.write("server/package.json", '{"name": "old-server"}')
        self.write("web/src/other.ts", 'import "old-server";\n')
        self.assertDisagrees("web/src/other.ts:1: imports old-server, in @my-app/server. web.specx.md:3 allows only @my-app/shared")

    def test_what_node_brings_is_not_a_package_of_the_project(self):
        self.write("events.specx.md", "---\npackage: events\n---\n")
        self.write("events/index.ts", "export const a = 1;\n")
        self.write("web/src/other.ts", 'import "events";\nimport "node:fs";\nimport "fs/promises";\n')
        self.assertAgrees()

    def test_a_folder_called_dist_or_coverage_is_source_when_git_knows_it(self):
        self.write("web/src/dist/a.ts", SERVER)
        self.write("web/src/coverage/b.ts", "export const b = 1;\n")
        self.write("web/src/coverage/b.ts.specx.md", "---\nonly_test: true\n---\n")
        self.assertDisagrees('web/src/coverage/b.ts.specx.md:2: "only_test" is not a key Specx knows. Did you mean only_tests?',
                             "web/src/dist/a.ts:1: imports @my-app/server. web.specx.md:3 allows only @my-app/shared")

    def test_installed_packages_are_not_opened_even_when_git_does_not_ignore_them(self):
        self.write("node_modules/kit/a.ts", SERVER)
        self.write("node_modules/kit/a.js", "")
        self.write("node_modules/kit/package.json", "{")
        self.assertAgrees()

    def test_a_path_into_another_package_is_an_import_of_it_even_when_the_file_is_not_there(self):
        for path in ("../../server/src/index.js", "../../server/src/not-built.js"):
            with self.subTest(path):
                self.write("web/src/other.ts", f'import {{ port }} from "{path}";\n')
                self.assertDisagrees(f"web/src/other.ts:1: imports {path}, in @my-app/server. web.specx.md:3 allows only @my-app/shared")

    def test_a_package_nobody_wrote_a_note_for_is_still_another_package(self):
        self.write("jobs/package.json", '{"name": "@my-app/jobs"}')
        self.write("web/package.json", '{"name": "@my-app/web", "dependencies": {"react": "19"}}')
        self.write("web/src/other.ts", 'import "@my-app/jobs";\nimport "react";\n')
        self.assertDisagrees("web/src/other.ts:1: imports @my-app/jobs, outside every package. web.specx.md:3 allows only @my-app/shared")

    def test_an_empty_list_allows_nothing_and_no_key_is_no_rule(self):
        self.write("shared/src/other.ts", SERVER)
        self.assertDisagrees("shared/src/other.ts:1: imports @my-app/server. shared.specx.md:3 allows no other package")
        self.write("shared.specx.md", '---\npackage: "@my-app/shared"\n---\n')
        self.assertAgrees()

    def test_the_nearest_note_decides(self):
        self.write("web/src/admin/page.ts", SERVER)
        self.write("web/src/admin/list.ts", SERVER)
        allows = '---\nmay_import: ["@my-app/server"]\n---\nIt needs the port. See the decision of March.\n'
        both = [f"web/src/admin/{name}.ts:1: imports @my-app/server. web.specx.md:3 allows only @my-app/shared" for name in ("list", "page")]
        self.assertDisagrees(*both)
        self.write("web/src/admin/page.ts.specx.md", allows)
        self.assertDisagrees(both[0])
        self.write("web/src/admin.specx.md", allows)
        self.assertAgrees()
        self.write("web/src/admin/page.ts.specx.md", "---\nmay_import: []\n---\n")
        self.assertDisagrees("web/src/admin/page.ts:1: imports @my-app/server. web/src/admin/page.ts.specx.md:2 allows no other package")

    def test_the_note_of_the_project_decides_where_no_nearer_note_does(self):
        self.write("specx.md", "---\nmay_import: []\n---\n")
        self.write("tool.ts", SERVER)
        self.assertDisagrees("tool.ts:1: imports @my-app/server. specx.md:2 allows no other package")

    def test_root_in_a_list_is_what_no_package_holds(self):
        self.write("tool.ts", "export const tool = 1;\n")
        self.write("web/src/other.ts", 'import { tool } from "../../tool.js";\n')
        self.assertDisagrees("web/src/other.ts:1: imports ../../tool.js, outside every package. web.specx.md:3 allows only @my-app/shared")
        self.write("web.specx.md", '---\npackage: "@my-app/web"\nmay_import: ["@my-app/shared", root]\n---\n')
        self.assertAgrees()

    def test_the_note_of_an_inner_package_decides_for_it(self):
        self.write("web/kit/src/index.ts", 'import "@my-app/server";\n')
        self.write("web/kit.specx.md", '---\npackage: "@my-app/kit"\nmay_import: ["@my-app/server"]\n---\n')
        self.write("web/src/other.ts", 'import "../kit/src/index.js";\n')
        self.assertDisagrees("web/src/other.ts:1: imports ../kit/src/index.js, in @my-app/kit. web.specx.md:3 allows only @my-app/shared")

    def test_only_a_test_imports_a_file_marked_only_tests(self):
        self.write("shared/package.json", json.dumps({"name": "@my-app/shared", "exports": {
            ".": "./dist/index.js", "./testing": {"types": "./dist/index.d.ts", "default": "./dist/fakes.js"}}}))
        self.write("shared/src/fakes.ts", "export const fake = 1;\n")
        self.write("shared/src/fakes.ts.specx.md", "---\nonly_tests: true\n---\n")
        for name in ("server/src/live.ts", "server/src/live.test.ts"):
            self.write(name, 'import { fake } from "@my-app/shared/testing";\n')
        self.write("shared/src/index.ts", 'export const limit = 1;\nexport * from "./fakes.js";\n')
        why = "which only a test may import (shared/src/fakes.ts.specx.md:2)"
        self.assertDisagrees(f"server/src/live.ts:1: imports @my-app/shared/testing, {why}",
                             f"shared/src/index.ts:2: imports ./fakes.js, {why}")
        self.write("shared/src/fakes.ts.specx.md", "---\nonly_tests: false\n---\n")
        self.assertAgrees()

    def test_an_export_that_is_a_pattern_still_leads_to_the_file(self):
        self.write("shared/package.json", '{"name": "@my-app/shared", "exports": {"./*": "./dist/*.js"}}')
        self.write("shared/src/fakes.ts", "export const fake = 1;\n")
        self.write("shared/src/fakes.ts.specx.md", "---\nonly_tests: true\n---\n")
        self.write("server/src/live.ts", 'import { fake } from "@my-app/shared/fakes";\n')
        self.assertDisagrees("server/src/live.ts:1: imports @my-app/shared/fakes, which only a test may import (shared/src/fakes.ts.specx.md:2)")
        self.write("server/src/live.ts", 'import { fake } from "@my-app/shared/unknown";\n')
        self.assertNotChecked("@my-app/shared/unknown in server/src/live.ts:1")

    def test_a_file_of_the_package_at_the_top(self):
        self.write("specx.md", "---\npackage: my-app\n---\n")
        self.write("server.specx.md", '---\npackage: "@my-app/server"\nmay_import: ["@my-app/shared", my-app]\n---\n')
        for name in ("index.ts", "tools/a.ts", "src/b.ts"):
            self.write(name, "export const fake = 1;\n")
            self.write(f"{name}.specx.md", "---\nonly_tests: true\n---\n")
        self.write("server/src/live.ts", 'import "my-app/tools/a.js";\nimport "my-app/b";\nimport "../..";\n')
        self.write("top.ts", 'import ".";\n')
        self.assertDisagrees(
            "server/src/live.ts:1: imports my-app/tools/a.js, which only a test may import (tools/a.ts.specx.md:2)",
            "server/src/live.ts:2: imports my-app/b, which only a test may import (src/b.ts.specx.md:2)",
            "server/src/live.ts:3: imports ../.., which only a test may import (index.ts.specx.md:2)",
            "top.ts:1: imports ., which only a test may import (index.ts.specx.md:2)")

    def test_an_import_names_the_file_that_will_be_built(self):
        for file, spec in (("fakes.tsx", "fakes.js"), ("fakes.tsx", "fakes.jsx"), ("fakes.mts", "fakes.mjs"), ("fakes.cts", "fakes.cjs"), ("fakes.js", "fakes.js"),
                           ("fakes.d.ts", "fakes.js"), ("fakes.ts", "fakes.ts?raw"), ("fakes.ts", "fakes"), ("fakes/index.ts", "fakes"), ("fakes.data.ts", "fakes.data")):
            with self.subTest(file):
                self.write(f"web/src/{file}", "export const fake = 1;\n")
                self.write(f"web/src/{file}.specx.md", "---\nonly_tests: true\n---\n")
                self.write("web/src/live.ts", f'import {{ fake }} from "./{spec}";\n')
                self.assertDisagrees(f"web/src/live.ts:1: imports ./{spec}, which only a test may import (web/src/{file}.specx.md:2)")
                (self.app / f"web/src/{file}").unlink()
                (self.app / f"web/src/{file}.specx.md").unlink()


class NotCheckedTests(CheckCase):
    """What Specx cannot follow is said. It never passes as checked."""

    def test_a_name_that_no_package_json_has(self):
        self.write("web/package.json", '{"name": "@my-app/web", "dependencies": {"react": "19"}, "devDependencies": {"@types/estree": "1", "@types/a__b": "1"}}')
        self.write("web/src/other.ts", 'import "react/jsx-runtime";\nimport "estree";\nimport "@a/b/c";\nimport "node:fs";\nimport "https://a.example/b.js";\n')
        self.assertAgrees()
        self.write("web/src/other.ts", 'import "@/server/port";\nimport "@/server/url";\nimport "@/other";\n')
        self.assertNotChecked("@/server in web/src/other.ts:1 and 1 more", "@/other in web/src/other.ts:3")
        self.assertIn("No disagreement; 3 imports could not be checked.", self.check()[2])

    def test_only_an_import_that_a_rule_may_be_about(self):
        self.write("web.specx.md", '---\npackage: "@my-app/web"\n---\n')
        self.write("web/src/other.ts", 'import "@/server";\nimport "./gone.js";\n')
        self.assertAgrees()
        self.write("server/src/index.ts.specx.md", "---\nonly_tests: true\n---\n")
        self.assertNotChecked("@/server in web/src/other.ts:1", "./gone.js in web/src/other.ts:2")
        (self.app / "web/src/other.ts").rename(self.app / "web/src/other.test.ts")
        self.assertAgrees()

    def test_a_long_list_stays_short(self):
        self.write("web/src/other.ts", "".join(f'import "@/part{i}";\n' for i in range(100)) + 'import "@/part42";\n')
        self.assertNotChecked("@/part42 in web/src/other.ts:43 and 1 more", *(f"@/part{i} in web/src/other.ts:{i + 1}" for i in range(9)), "and 90 other names")

    def test_beside_a_disagreement(self):
        self.write("web/src/other.ts", SERVER + 'import "@/server";\n')
        code, rows, output = self.check()
        self.assertEqual((code, len(rows)), (1, 1), output)
        self.assertIn("1 disagreement; 1 import could not be checked.", output)

    def test_javascript_is_counted_not_opened(self):
        for name in ("a.js", "b.js", "c.jsx", "d.mjs", "e.cjs", "f.mts", "g.cts"):
            self.write(f"web/src/{name}", SERVER)
        self.write("old/copy.js", "")
        self.write("node_modules/kit/index.js", "")
        self.write("specx.md", "---\ngenerated: [old]\n---\n")
        self.assertNotChecked()
        self.assertIn("No disagreement; 7 other source files not opened, because Specx reads only .ts and .tsx (2 .js, ", self.check()[2])

    def test_no_file_read_is_not_a_pass(self):
        for name in ("shared", "server", "web"):
            (self.app / name / "src/index.ts").rename(self.app / name / "src/index.js")
        self.assertNotChecked(code=2)
        self.assertIn("0 TypeScript files. No code was checked, because no .ts or .tsx file was read; 3 other source files not opened", self.check()[2])

    def test_a_folder_that_cannot_be_opened_is_not_gone(self):
        self.write("web/src/deep/a.ts", "export const a = 1;\n")
        self.write("web/src/deep.specx.md", "It is deep.\n")
        self.write("web/src/deep/a.ts.specx.md", "It is a.\n")
        self.assertAgrees()
        self.lock("web/src/deep")
        self.assertEqual(self.check()[:2], (2, ["web/src/deep:1: could not be read, so it was not checked"]))
        (self.app / "web/src/deep").chmod(0o755)
        subprocess.run(["git", "-C", str(self.app), "add", "-A"], check=True)
        (self.app / "web/src/deep").chmod(0)
        self.assertEqual(self.check()[:2], (2, [f"web/src/{name}:1: could not be read, so it was not checked" for name in ("deep", "deep/a.ts.specx.md", "deep/a.ts")]))


class NoteTests(CheckCase):
    def test_a_note_that_describes_nothing(self):
        self.write("server/src/gone.ts.specx.md", "---\nabout: server/src/gone.ts\n---\n")
        self.write("server/specx.md", "---\nmay_import: []\n---\n")
        self.assertDisagrees(
            "server/specx.md:1: is not beside anything. The note of a folder is <folder>.specx.md, next to the folder, and the note of the whole project is specx.md at the top.",
            "server/src/gone.ts.specx.md:2: describes server/src/gone.ts, which is not in the project: it moved, was removed, or git ignores it")

    def test_a_file_deleted_but_not_committed_is_gone(self):
        self.write("server/src/old.ts", "export const a = 1;\n")
        self.write("server/src/old.ts.specx.md", "It is old.\n")
        subprocess.run(["git", "-C", str(self.app), "add", "-A"], check=True)
        self.assertAgrees()
        (self.app / "server/src/old.ts").unlink()
        self.assertEqual(self.check()[:2], (1, ["server/src/old.ts.specx.md:1: describes server/src/old.ts, which is not in the project: it moved, was removed, or git ignores it"]))

    def test_about_must_match_where_the_note_sits(self):
        self.write("specx.md", "---\nabout: ./\n---\n")
        self.write("server/src/index.ts.specx.md", "---\nabout: ./server/src/index.ts\n---\n")
        self.write("server/src.specx.md", "---\nabout: server/src/\n---\n")
        self.assertAgrees()
        self.write("server/src/index.ts.specx.md", "---\nabout: server/src/main.ts\n---\n")
        self.assertDisagrees("server/src/index.ts.specx.md:2: says it is about server/src/main.ts, but it sits where the note about server/src/index.ts goes")

    def test_a_name_no_note_declares(self):
        self.write("web.specx.md", '---\npackage: "@my-app/web"\nmay_import:\n  - "@my-app/shared"\n  - "@my-app/shraed"\n---\n')
        self.assertDisagrees("web.specx.md:5: allows @my-app/shraed, which no note declares as a package")

    def test_rules_with_no_package_to_compare(self):
        for name in ("shared", "server"):
            (self.app / f"{name}.specx.md").unlink()
        self.write("web.specx.md", "---\nmay_import: []\n---\n")
        self.assertDisagrees("web.specx.md:2: sets may_import, but no note declares a package, so there is nothing to compare")

    def test_two_notes_that_declare_one_package(self):
        self.write("web/src.specx.md", '---\npackage: "@my-app/server"\n---\n')
        code, rows, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("web/src.specx.md:2: declares the package @my-app/server, and so does server.specx.md:2", rows)

    def test_a_key_where_it_means_nothing(self):
        self.write("server/src.specx.md", "---\nonly_tests: true\ngenerated: [tmp]\nown_images: [my-app]\n---\n")
        self.write("server/src/index.ts.specx.md", '---\npackage: "@my-app/index"\n---\n')
        self.write("web/src.specx.md", "---\npackage: root\n---\n")
        self.assertDisagrees(
            "server/src.specx.md:2: describes a folder, and only_tests works on one file",
            "server/src.specx.md:3: cannot set generated. Only specx.md at the top can",
            "server/src.specx.md:4: cannot set own_images. Only specx.md at the top can",
            "server/src/index.ts.specx.md:2: describes a file, and only a folder can be a package",
            'web/src.specx.md:2: cannot call its folder "root". The map calls the files outside every package that')
        self.assertIn(" 6 notes, 3 rules,", self.check()[2])

    def test_a_typo_in_a_key_is_never_a_rule_that_is_off(self):
        self.write("shared.specx.md", '---\npackage: "@my-app/shared"\nmay_imports: []\n---\n')
        self.write("shared/src/other.ts", SERVER)
        self.assertDisagrees('shared.specx.md:3: "may_imports" is not a key Specx knows. Did you mean may_import?')

    def test_front_matter_it_cannot_read_has_a_line(self):
        for text, line, why in (
            ("---\ncolour: red\n---\n", 2, '"colour" is not a key Specx knows.'),
            ("---\nmay_import: @my-app/shared\n---\n", 2, 'may_import has to be a list, such as [a, b] or one "- item" per line, not: @my-app/shared'),
            ("---\nmay_import:\n---\n", 2, "may_import has no value. Write [] for an empty list."),
            ("---\nmay_import: # none\nabout: web\n---\n", 2, "may_import has no value. Write [] for an empty list."),
            ("---\nabout:\n---\n", 2, "about has no value."),
            ("---\nmay_import: [a, b\n---\n", 2, "[a, b"),
            ("---\nmay_import: [a b, , c]\n---\n", 2, "[a b, , c]"),
            ("---\nmay_import:\n  - [a]\n---\n", 3, "cannot read this item: [a]"),
            ("---\nmay_import:[]\n---\n", 2, "cannot read this line of the front matter: may_import:[]"),
            ("---\n  may_import: []\n---\n", 2, "cannot read this line"),
            ("---\nabout: web\n- a\n---\n", 3, "cannot read this line"),
            ("---\npackage: |\n---\n", 2, "package has to be one text"),
            ("---\npackage: true\n---\n", 2, "package has to be one text"),
            ("---\nonly_tests: yes\n---\n", 2, "only_tests has to be true or false, not: yes"),
            ("---\nmay_import: []\nmay_import: [a]\n---\n", 3, "may_import is already set on line 2"),
            ("---\nmay_import: []\n", 1, "the front matter has no closing line of three dashes"),
            ("\n---\nmay_import: []\n---\n", 2, "front matter has to start on line 1"),
            ("may_import: []\n", 1, "front matter has to start on line 1"),
        ):
            with self.subTest(text):
                problems = read_note("web.specx.md", "web", text).problems
                self.assertEqual([problem[0] for problem in problems], [line], problems)
                self.assertIn(why, problems[0][1])

    def test_what_it_reads(self):
        for raw, value in (
            ('["@my-app/a", \'b c\', @my-app/d]  # why', ["@my-app/a", "b c", "@my-app/d"]),
            ('[ "a, b", "c]" , ]', ["a, b", "c]"]),
            ("[]", []),
            ("\n# all of them\n- a # why\n\n  - '@my-app/b'", ["a", "@my-app/b"]),
        ):
            with self.subTest(raw):
                note = read_note("web.specx.md", "web", f"---\r\nmay_import: {raw}\nonly_tests: true # yes\nabout: 'web' \n---\n")
                self.assertEqual(note.problems, [])
                self.assertEqual(list(note.values["may_import"]), value)
                self.assertEqual((note.values["only_tests"], note.values["about"]), (True, "web"))
        self.assertEqual(read_note("a", "a", "---\nabout: app/[id]/c#.ts\n---\n").values["about"], "app/[id]/c#.ts")

    def test_a_long_list_with_a_mistake_does_not_take_long(self):
        # check() waits 30 seconds. This took minutes when the pattern tried every way to read the list.
        self.write("web.specx.md", f'---\npackage: "@my-app/web"\nmay_import: [{"a , " * 40}\n---\n')
        self.write("web/src/other.ts", "export type a\n" * 40_000)
        self.assertIn("web.specx.md:3: may_import has to be a list", self.check()[1][0])

    def test_the_role_is_the_first_paragraph(self):
        for body, role in (("# Web\n\nThe screens\nof the app.\n\nMore.", "The screens of the app."), ("## Web\nThe screens.", "The screens."), ("", "")):
            self.assertEqual(read_note("a", "a", f"---\nabout: a\n---\n{body}\n").role, role)

    def test_a_note_written_on_windows_or_with_a_byte_order_mark(self):
        self.write("web.specx.md", '\ufeff---\r\npackage: "@my-app/web"\r\nmay_import: []\r\n---\r\n')
        self.assertDisagrees("web/src/index.ts:1: imports @my-app/shared. web.specx.md:3 allows no other package")

    def test_a_note_that_is_not_text(self):
        (self.app / "web.specx.md").write_bytes(b"\xff\xfe\x00")
        unread = (2, ["web.specx.md:1: could not be read, so it was not checked"])
        self.assertEqual(self.check()[:2], unread)
        for name in ("shared", "server"):
            (self.app / f"{name}.specx.md").unlink()
        self.assertEqual(self.check()[:2], unread)


class CommandTests(CheckCase):
    def test_it_ends_with_2_when_it_could_not_check(self):
        for name in ("shared", "server", "web"):
            (self.app / f"{name}.specx.md").unlink()
        plain = self.app.parent / "plain"
        plain.mkdir()
        for folder, why in ((self.app / "gone", "there is no folder"), (plain, "is not a git checkout"), (self.app, "has no notes to check")):
            code, _, output = self.check(folder)
            self.assertEqual(code, 2, output)
            self.assertIn(why, output)

    def test_a_file_it_could_not_read_is_named_and_is_not_a_pass(self):
        (self.app / "web/src/odd.ts").write_bytes("import 'a'".encode("utf-16"))
        self.write("web/package.json", "{")
        code, rows, output = self.check()
        self.assertEqual((code, rows), (2, [f"web/{name}:1: could not be read, so it was not checked" for name in ("package.json", "src/odd.ts")]))
        self.assertNotIn("Everything agrees", output)
        self.write("web/src/other.ts", 'import "../../server/src/index.js";\n')
        self.assertEqual(self.check()[0], 1)

    def test_an_error_in_specx_is_not_a_disagreement(self):
        with (self.specx / "project.py").open("a") as code:
            code.write("\nProject.check = None\n")
        result = subprocess.run([str(self.specx / "specx"), "check", str(self.app)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Traceback", result.stderr)

    def test_it_needs_no_settings_and_reads_none(self):
        (self.specx / "specx.local.json").write_text("not json")
        self.assertAgrees()

    def test_from_inside_the_project_from_a_link_and_from_a_hook(self):
        self.write("web/src/other.ts", SERVER)
        expected = self.check()
        self.assertEqual(expected[0], 1)
        subprocess.run([sys.executable, "-c", "import os, sys; os.symlink(*sys.argv[1:])", str(self.specx / "specx"), str(self.specx.parent / "linked")], check=True)
        linked = subprocess.run([str(self.specx.parent / "linked"), "check"], cwd=self.app / "web/src", capture_output=True, text=True)
        self.assertEqual((linked.returncode, linked.stdout), (expected[0], expected[2]), linked.stderr)
        other = self.app.parent / "other"
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        hook = {**os.environ, "GIT_DIR": str(other / ".git"), "GIT_INDEX_FILE": str(other / ".git/index")}
        self.assertEqual(self.check(self.app / "web", env=hook), expected)

    def test_in_a_worktree(self):
        run = ["git", "-C", str(self.app), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        subprocess.run([*run, "add", "-A"], check=True)
        subprocess.run([*run, "commit", "-qm", "x"], check=True)
        tree = self.app.parent / "tree"
        subprocess.run([*run, "worktree", "add", "-q", str(tree)], check=True, capture_output=True)
        (tree / "web/src/other.ts").write_text(SERVER)
        self.assertEqual(self.check(tree)[:2], (1, ["web/src/other.ts:1: imports @my-app/server. web.specx.md:3 allows only @my-app/shared"]))
        self.assertAgrees()

    def test_the_other_commands_are_there(self):
        result = subprocess.run([str(self.specx / "specx"), "scan"], capture_output=True, text=True)
        self.assertIn("Copy specx.example.json", result.stderr)
        result = subprocess.run([str(self.specx / "specx"), "serve"], capture_output=True, text=True)
        self.assertIn("Copy specx.example.json", result.stderr)


class MapTests(CheckCase):
    """The map reads the same notes, so it gives the same answer."""

    def setUp(self):
        super().setUp()
        self.config = {"id": "my-app", "repo": str(self.app), "packages": [{"name": "@my-app/web", "at": [600, 230]}], "root": {"at": [1, 2]}}

    def test_the_map_and_the_check_give_the_same_disagreements(self):
        self.write("web/src/other.ts", SERVER)
        self.write("server/src.specx.md", "---\nabout: web\nonly_test: true\n---\n")
        self.write("server/src/fakes.ts", "export const fake = 1;\n")
        self.write("server/src/fakes.ts.specx.md", "---\nonly_tests: true\n---\n")
        self.write("server/src/live.ts", 'import "./fakes.js";\n')
        self.write("data/copy/src/old.ts", SERVER)
        self.write("data/copy/web.specx.md", '---\npackage: "@my-app/web"\n---\n')
        self.write("specx.md", "---\ngenerated:\n  - data/copy/\nown_images: [my-app]\nmay_import: []\n---\nThe whole app.\n")
        self.write(".gitignore", "scratch/\n")
        self.write("scratch/try.ts", SERVER)
        graph = self.scan()
        code, rows, output = self.check()
        page = [f"{row['file']}:{row['line']}: {row['why']}" for row in graph["outside"] + graph["note_problems"]]
        self.assertEqual(sorted(page), sorted(rows), output)
        self.assertEqual((code, len(rows)), (1, 4), output)
        self.assertNotIn("My App", [row["name"] for row in graph["project"]["runtime"]])

    def test_the_map_and_the_check_read_a_file_the_same_way(self):
        self.write("web/src/closed.ts", SERVER)
        self.write("web/src/windows.ts", f"/* {SERVER.strip()} */\r\n// {SERVER.strip()}\r\n{SERVER.strip()}\r\n")
        self.write("web/src/marked.ts", "\ufeff" + SERVER)
        (self.app / "web/src/wide.ts").write_bytes(SERVER.encode("utf-16"))
        (self.app / "web/src/latin.ts").write_bytes(b"// caf\xe9\n" + SERVER.encode())
        (self.app / "composer.json").write_bytes(b"\xff\xfe")
        self.write("web/src/deep/a.ts", SERVER)
        subprocess.run(["git", "-C", str(self.app), "add", "-A"], check=True)
        self.lock("web/src/closed.ts")
        self.lock("web/src/deep")
        graph = self.scan()
        unread = [f"web/src/{name}" for name in ("closed.ts", "deep", "deep/a.ts", "wide.ts")]
        said = self.run_specx().stdout.splitlines()
        self.assertEqual(sorted(line for line in said if line.startswith("could not read")), [f"could not read {path}" for path in unread])
        page = [f"{row['file']}:{row['line']}" for row in graph["outside"]]
        self.assertEqual(sorted(page), ["web/src/latin.ts:2", "web/src/marked.ts:1", "web/src/windows.ts:3"])
        rows = [row.partition(": ")[0] for row in self.check()[1]]
        self.assertEqual(rows, sorted(page) + ["web/src/deep:1", "web/src/closed.ts:1", "web/src/deep/a.ts:1", "web/src/wide.ts:1"])

    def test_the_map_opens_a_dist_folder_only_when_git_knows_it(self):
        self.write(".gitignore", "node_modules/\ndist/\n!web/src/dist/\n")
        for name in ("web/src/dist/a.ts", "web/dist/a.ts", "web/dist/a.md", "node_modules/kit/a.ts"):
            self.write(name, SERVER)
        graph = self.scan()
        self.assertEqual([row["file"] for row in graph["outside"]], ["web/src/dist/a.ts"])
        sources = json.loads((self.specx / "sources.json").read_text())
        self.assertEqual([name for name in sources if "dist" in name or "node_modules" in name], ["web/src/dist/a.ts"])
        self.assertIn("web/dist/a.ts", graph["tree"])

    def test_two_reasons_are_two_lines_and_one_import(self):
        self.write("server/src/index.ts.specx.md", "---\nonly_tests: true\n---\n")
        self.write("web/src/other.ts", SERVER)
        graph = self.scan()
        why = [row["why"] for row in graph["outside"]]
        self.assertEqual(len(why), 2)
        edge = next(edge for edge in graph["edges"] if (edge["from"], edge["to"]) == ("@my-app/web", "@my-app/server"))
        self.assertEqual((edge["imports"], edge["outside"], edge["files"][0]["why"]), (1, 1, why))

    def test_the_names_a_file_imports(self):
        self.write("web/src/other.ts", 'export default limit\nimport type { limit as top, Limit } from "@my-app/shared";\nimport type web from "@my-app/shared";\n')
        info = next(file for file in self.scan()["files"] if file["path"] == "web/src/other.ts")
        self.assertEqual([[(name["name"], name["local"]) for name in item["names"]] for item in info["imports"]], [[("limit", "top"), ("Limit", "Limit")], [("default", "web")]])

    def test_the_notes_are_the_only_source_of_packages_roles_and_rules(self):
        self.config["packages"] = [{"path": "web/", "name": "@my-app/web", "role": "Old.", "may_import": [], "at": [600, 230]}, {"path": "old/", "name": "@my-app/old"}]
        self.config["test_only"] = ["@my-app/shared"]
        self.write("jobs/nightly.py", "")
        self.write("jobs.specx.md", "---\npackage: jobs\n---\nWhat runs at night.\n")
        graph = self.scan()
        self.assertEqual([(p["id"], p["path"], p["role"], p["at"]) for p in graph["packages"]], [
            ("jobs", "jobs/", "What runs at night.", None),
            ("@my-app/server", "server/", "The server.", None),
            ("@my-app/shared", "shared/", "The types everyone uses.", None),
            ("@my-app/web", "web/", "The web.", [600, 230]),
        ])
        self.assertEqual(graph["outside"], [])
        self.assertIn({"package": "@my-app/web", "may_import": ["@my-app/shared"]}, graph["rules"])

    def test_the_page_gets_the_text_of_each_note(self):
        self.write("specx.md", "The whole app.\n")
        self.write("web/src/index.ts.specx.md", "---\nabout: web/src/index.ts\n---\nThe first screen.\n\nIt loads </script> last.\n")
        graph = self.scan()
        self.assertEqual(graph["notes"]["web/src/index.ts"], "The first screen.\n\nIt loads </script> last.")
        self.assertEqual(graph["notes"]["web"], "The web.")
        self.assertEqual([(p["id"], p["role"], p["at"]) for p in graph["packages"]][-1], ("root", "The whole app.", [1, 2]))
        self.assertIn("It loads \\u003c/script> last.", (self.specx / "index.html").read_text())

    def test_notes_that_declare_no_package_leave_the_packages_to_the_settings(self):
        for name in ("shared", "server", "web"):
            (self.app / f"{name}.specx.md").unlink()
        self.write("server/src/index.ts.specx.md", "---\nonly_tests: true\n---\nA fake server.\n")
        self.write("web/src/other.ts", 'import "../../server/src/index.js";\n')
        self.config["packages"] = [{"path": f"{name}/", "name": f"@my-app/{name}", "role": name, "may_import": []} for name in ("server", "web")]
        graph = self.scan()
        self.assertEqual([p["id"] for p in graph["packages"]], ["@my-app/server", "@my-app/web", "root"])
        self.assertEqual([(row["file"], row["why"]) for row in graph["outside"]], [
            ("web/src/other.ts", "imports ../../server/src/index.js, which only a test may import (server/src/index.ts.specx.md:2)")])
        self.assertEqual(self.check()[:2], (1, ["web/src/other.ts:1: imports ../../server/src/index.js, which only a test may import (server/src/index.ts.specx.md:2)"]))
        self.write("web/src/other.ts", 'import "@my-app/server";\nimport "@my-app/server/unknown";\n')
        self.assertEqual(self.check()[:2], (1, ["web/src/other.ts:1: imports @my-app/server, which only a test may import (server/src/index.ts.specx.md:2)"]))
        self.assertIn("  @my-app/server/unknown in web/src/other.ts:2\n", self.check()[2])

    def test_nothing_in_the_project_changes(self):
        def everything():
            return {str(file): (file.stat().st_mtime_ns, file.read_bytes()) for file in self.app.rglob("*") if file.is_file()}
        subprocess.run(["git", "-C", str(self.app), "add", "-A"], check=True)
        before = everything()
        self.scan()
        self.check()
        self.assertEqual(everything(), before)

    def test_the_private_names_come_from_the_notes_too(self):
        self.assertLessEqual({"my-app", "@my-app/web", "@my-app/shared", "The web.", "The types everyone uses."}, private_names(self.config))


if __name__ == "__main__":
    unittest.main()
