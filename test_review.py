from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

import serve


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve()
        self.enterContext(patch.object(serve, "REPO", self.repo))
        self.enterContext(patch.object(serve, "CONFIG", {"packages": [{"path": "shared/", "name": "@demo/shared"}]}))
        serve.git("init", "-q", "-b", "fixture")
        serve.git("config", "user.email", "specx@example.invalid")
        serve.git("config", "user.name", "Specx Test")
        serve.git("config", "commit.gpgsign", "false")
        self.write("shared/src/schema.ts", """export const tasks = pgTable("tasks", {
    flag: boolean().default(false),
});
export const owners = pgTable("owners", {
    name: text(),
});
""")
        self.write("rename-me.ts", "export const a = 1;\n")
        self.write("delete-me.ts", "delete me\n")
        self.write(".gitignore", "ignored.ts\n")
        self.base = self.commit_all()

    def write(self, name, text):
        file = self.repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def commit_all(self):
        serve.git("add", "-A")
        serve.git("commit", "-qm", "Fixture commit")
        return serve.commit("HEAD")

    def test_default_comparison_uses_main_from_feature_branch(self):
        serve.git("branch", "main", self.base)
        serve.git("switch", "-qc", "review-feature")
        self.write("feature.ts", "committed on feature\n")
        self.commit_all()
        self.write("local.ts", "uncommitted\n")
        ref, base = serve.default_base()
        self.assertEqual((ref, base), ("refs/heads/main", self.base))
        self.assertEqual([row["path"] for row in serve.changes(base, "WORKING")], ["feature.ts", "local.ts"])

    def test_default_comparison_falls_back_to_master_or_head(self):
        serve.git("branch", "-M", "feature")
        self.assertEqual(serve.default_base(), ("HEAD", self.base))
        serve.git("branch", "master")
        self.assertEqual(serve.default_base(), ("refs/heads/master", self.base))

    def test_watch_detects_edits_without_a_change_in_file_status(self):
        self.write("rename-me.ts", "export const a = 2;\n")
        snapshot = serve.comparison_data(self.base, "WORKING", "main")
        self.assertEqual(serve.comparison_data(self.base, "WORKING", "main", snapshot["token"]), {"unchanged": True})
        row = snapshot["files"][0]
        self.assertTrue(serve.comparison_file(self.base, "WORKING", row)["hunks"])
        self.write("rename-me.ts", "export const a = 100;\n")
        updated = serve.comparison_data(self.base, "WORKING", "main", snapshot["token"])
        self.assertEqual(
            [(file["path"], file["status"]) for file in snapshot["files"]],
            [(file["path"], file["status"]) for file in updated["files"]],
        )
        self.assertNotEqual(row["version"], updated["files"][0]["version"])
        self.assertEqual(serve.comparison_file(self.base, "WORKING", row), {"stale": True})
        self.assertTrue(serve.comparison_file(self.base, "WORKING", updated["files"][0])["hunks"])
        self.write("rename-me.ts", "export const a = 1;\n")
        self.assertEqual(serve.comparison_data(self.base, "WORKING", "main", updated["token"])["files"], [])

    def test_committed_changes_and_implied_schema_impact(self):
        schema = "shared/src/schema.ts"
        self.write(schema, (self.repo / schema).read_text().replace("false", "true"))
        serve.git("mv", "rename-me.ts", "renamed tab\t.ts")
        serve.git("rm", "-q", "delete-me.ts")
        self.write("new.ts", "no trailing newline")
        head = self.commit_all()
        rows = {row["path"]: row for row in serve.changes(self.base, head)}
        self.assertEqual({key: row["status"] for key, row in rows.items()}, {
            schema: "M", "renamed tab\t.ts": "R", "delete-me.ts": "D", "new.ts": "A",
        })
        affected = serve.impact(self.base, head, rows.values())
        self.assertEqual(affected["tables"], ["tasks"])
        self.assertEqual(affected["packages"]["@demo/shared"], 1)
        added = serve.split_hunks(self.base, head, rows["new.ts"])
        self.assertEqual(added["hunks"][0]["rows"], [[None, "", 1, "no trailing newline", True]])
        self.assertFalse(serve.split_hunks(self.base, head, rows["renamed tab\t.ts"])["hunks"])

    def test_a_note_written_while_the_server_runs_names_the_package(self):
        self.write("shared.specx.md", '---\npackage: "@demo/types"\n---\n')
        self.write("shared/src/new.ts", "export const a = 1;\n")
        rows = serve.changes(self.base, "WORKING")
        self.assertEqual(serve.impact(self.base, "WORKING", rows)["packages"], {"root": 1, "@demo/types": 1})

    def test_working_changes_include_staged_and_untracked_but_not_ignored(self):
        serve.git("rm", "-q", "delete-me.ts")
        self.write("delete-me.ts", "recreated after staged deletion\n")
        self.write("new file.ts", "unstaged\n")
        self.write("ignored.ts", "ignore me\n")
        self.write(".env.local", "SECRET=fixture")
        rows = {row["path"]: row for row in serve.changes(self.base, "WORKING")}
        self.assertEqual({key: row["status"] for key, row in rows.items()}, {
            "delete-me.ts": "M", "new file.ts": "A", ".env.local": "A",
        })
        self.assertIn("excluded", serve.split_hunks(self.base, "WORKING", rows[".env.local"])["notice"])

    def test_a_folder_called_dist_is_shown_and_an_installed_package_is_not(self):
        for name in ("web/dist/a.ts", "node_modules/kit/a.ts"):
            self.write(name, "export const a = 1;\n")
        rows = {row["path"]: row for row in serve.changes(self.base, "WORKING")}
        self.assertEqual(serve.split_hunks(self.base, "WORKING", rows["web/dist/a.ts"])["notice"], "")
        self.assertIn("excluded", serve.split_hunks(self.base, "WORKING", rows["node_modules/kit/a.ts"])["notice"])

    def test_pr_compares_from_common_ancestor_and_excludes_base_only_changes(self):
        serve.git("switch", "-qc", "pr-head")
        self.write("pr.ts", "pr change\n")
        head = self.commit_all()
        serve.git("switch", "-qc", "pr-base", self.base)
        self.write("base.ts", "base-only change\n")
        base = self.commit_all()
        metadata = {"head": {"sha": head}, "base": {"sha": base}}
        real_run = serve.run
        def fake_gh(*args, **kwargs):
            if args[0] == "gh":
                self.assertEqual(args, ("gh", "api", "repos/example/repo/pulls/1"))
                return json.dumps(metadata).encode()
            return real_run(*args, **kwargs)
        with patch.object(serve, "run", side_effect=fake_gh):
            left, right = serve.pull_request("https://github.com/example/repo/pull/1")
        self.assertEqual((left, right), (self.base, head))
        self.assertEqual([row["path"] for row in serve.changes(left, right)], ["pr.ts"])


class CheckFileTests(unittest.TestCase):
    """The page asks for check.json each time, so a check made after the scan shows without a new scan."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.enterContext(patch.object(serve, "OUT_DIR", self.folder))
        self.enterContext(patch.object(serve.Handler, "log_message", lambda *args: None))
        self.server = serve.ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        Thread(target=self.server.serve_forever, daemon=True).start()

    def get(self, **headers):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", "/check.json", headers={name.replace("_", "-"): value for name, value in headers.items()})
        response = connection.getresponse()
        return response.status, response.headers, response.read()

    def test_the_last_check_is_served_and_never_kept(self):
        self.assertEqual(self.get()[0], 404)
        for text in (b'{"specx": 1}', b'{"specx": 1, "ends_with": 0}'):
            (self.folder / "check.json").write_bytes(text)
            status, headers, body = self.get(Sec_Fetch_Site="same-origin")
            self.assertEqual((status, body), (200, text))
            self.assertIn("application/json", headers["Content-Type"])
            self.assertEqual(headers["Cache-Control"], "no-store")

    def test_only_this_machine_and_this_page_get_it(self):
        (self.folder / "check.json").write_text("{}")
        self.assertEqual(self.get()[0], 200)
        self.assertEqual(self.get(Host="a.example")[0], 403)
        self.assertEqual(self.get(Sec_Fetch_Site="cross-site")[0], 403)


if __name__ == "__main__":
    unittest.main()
