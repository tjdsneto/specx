"""Loopback-only Specx server. Run with python3 serve.py [port]."""

from argparse import ArgumentParser
from collections import OrderedDict
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
from threading import Lock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from project import Project
from scan import CONFIG, MAX_TEXT, OUT_DIR, PROJECT, REPO, extract_tables, is_schema, is_secret, require_config


def run(*args, timeout=15):
    result = subprocess.run(args, cwd=REPO, capture_output=True, timeout=timeout)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "Command failed.")
    return result.stdout


def git(*args, **options):
    return run("git", *args, **options)


def commit(ref):
    try:
        return git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    except ValueError:
        raise ValueError(f"Not a local Git commit or ref: {ref}") from None


def default_base():
    for ref in ("refs/heads/main", "refs/heads/master", "refs/remotes/origin/main", "refs/remotes/origin/master"):
        try:
            return ref, commit(ref)
        except ValueError:
            continue
    return "HEAD", commit("HEAD")


def github_origin():
    origin = git("remote", "get-url", "origin").decode().strip()
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+)/?", origin)
    if not match:
        raise ValueError("Origin is not a GitHub remote.")
    return match[1].removesuffix(".git")


def pull_request(url):
    match = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/([1-9]\d*)/?", url)
    if not match:
        raise ValueError("Enter a GitHub pull request URL.")
    repo, number = match.groups()
    has_origin = "origin" in git("remote").decode().splitlines()
    if has_origin and github_origin().lower() != repo.lower():
        raise ValueError("This PR must target the repository configured as origin.")
    data = json.loads(run("gh", "api", f"repos/{repo}/pulls/{number}"))
    base, head = (data[side]["sha"] for side in ("base", "head"))
    for sha in (base, head):
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError("GitHub did not return a valid commit ID.")
    for sha, ref in ((base, base), (head, f"refs/pull/{number}/head")):
        try:
            commit(sha)
        except ValueError:
            git("fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                "origin" if has_origin else f"https://github.com/{repo}.git", ref, timeout=45)
            commit(sha)
    if not has_origin:
        try:
            git("merge-base", commit("HEAD"), base)
        except ValueError:
            raise ValueError("This PR does not share Git history with the local repository.") from None
    return git("merge-base", base, head).decode().strip(), head


def can_read(path):
    parts = Path(path).parts
    name = Path(path).name
    return (
        bool(parts) and not Path(path).is_absolute() and ".." not in parts
        # Git lists what is reviewed, so a folder called "dist" or "coverage" is source here.
        and "node_modules" not in parts and not PROJECT.is_generated(path) and not is_secret(Path(path))
        and (not name.startswith(".env.") or name.endswith(".example"))
    )


def text_at(ref, path):
    if not can_read(path):
        return None, "File contents are excluded from Specx."
    try:
        if ref == "WORKING":
            file = REPO / path
            if file.resolve() != file or not file.is_file():
                return None, "File is unavailable or is a symbolic link."
            with file.open("rb") as stream:
                data = stream.read(MAX_TEXT + 1)
        else:
            spec = f"{ref}:{path}"
            if git("cat-file", "-t", spec).strip() != b"blob":
                return None, "Not a regular Git blob."
            if int(git("cat-file", "-s", spec)) > MAX_TEXT:
                return None, "File is too large to preview."
            data = git("cat-file", "blob", spec)
        if len(data) > MAX_TEXT:
            return None, "File is too large to preview."
        if b"\0" in data:
            return None, "Binary file; no text preview."
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "Not a UTF-8 text file."
    except (ValueError, OSError):
        return None, "File is no longer available. Reload the comparison."


def changes(base, head):
    args = [base] if head == "WORKING" else [base, head]
    fields = iter(git("--no-optional-locks", "diff", "--no-ext-diff", "--name-status", "-z", "-M", *args, "--").split(b"\0")[:-1])
    rows = []
    for status in fields:
        status = chr(status[0])
        first = next(fields).decode(errors="replace")
        path = next(fields).decode(errors="replace") if status in "RC" else first
        rows.append({"status": status, "path": path, "oldPath": first})
    if head == "WORKING":
        known = {row["path"]: row for row in rows}
        for path in git("ls-files", "--others", "--exclude-standard", "-z").decode(errors="replace").split("\0"):
            if path and path not in known:
                rows.append({"status": "A", "path": path, "oldPath": path})
            elif path and known[path]["status"] == "D":
                known[path]["status"] = "M"
        for row in rows:
            row["version"] = working_version(row)
    return sorted(rows, key=lambda row: row["path"])


def working_version(row):
    try:
        stat = (REPO / row["path"]).lstat()
        return f"{stat.st_ino}:{stat.st_size}:{stat.st_mode}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"
    except OSError:
        return None


def comparison_data(base, head, label, known_token=""):
    rows = changes(base, head)
    with LOCK:
        if head == "WORKING" and COMPARISONS.get(known_token) == (base, head, label, rows):
            COMPARISONS.move_to_end(known_token)
            return {"unchanged": True}
    affected = impact(base, head, rows)
    token = uuid4().hex
    with LOCK:
        COMPARISONS[token] = (base, head, label, rows)
        if len(COMPARISONS) > 12:
            COMPARISONS.popitem(last=False)
    return {"token": token, "base": base, "baseLabel": label, "head": head,
            "root": str(REPO), "files": rows, **affected}


def comparison_file(base, head, row):
    def stale():
        return head == "WORKING" and working_version(row) != row["version"]

    if not stale():
        data = split_hunks(base, head, row)
        if not stale():
            return data
    return {"stale": True}


def file_sides(base, head, row):
    old, old_error = ("", None) if row["status"] == "A" else text_at(base, row["oldPath"])
    new, new_error = ("", None) if row["status"] == "D" else text_at(head, row["path"])
    return old, new, old_error or new_error


def impact(base, head, rows):
    packages, tables = {}, set()
    schema_unavailable = False
    # Read again for each comparison: the notes can change while the server runs.
    project = Project(REPO, CONFIG)
    for row in rows:
        paths = {row["path"], row["oldPath"]}
        for pkg in {project.package_of(path) for path in paths}:
            packages[pkg] = packages.get(pkg, 0) + 1
        if any(is_schema(path) for path in paths):
            old, new, error = file_sides(base, head, row)
            if error:
                schema_unavailable = True
                continue
            def definitions(path, text):
                if not is_schema(path):
                    return {}
                return {
                    item["sql"]: {k: v for k, v in item.items() if k not in {"file", "line", "end"}}
                    for item in extract_tables(path, text, include_source=True)
                }
            before, after = definitions(row["oldPath"], old), definitions(row["path"], new)
            tables.update(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    return {"packages": packages, "tables": sorted(tables), "schemaUnavailable": schema_unavailable}


def split_hunks(base, head, row):
    old, new, error = file_sides(base, head, row)
    if error:
        return {"notice": error, "hunks": []}
    left, right = old.splitlines(keepends=True), new.splitlines(keepends=True)
    if max(len(left), len(right)) > 8000:
        return {"notice": "Too many lines to preview.", "hunks": []}
    hunks = []
    for group in SequenceMatcher(None, left, right).get_grouped_opcodes(3):
        hunk = {"left": group[0][1] + 1, "right": group[0][3] + 1, "rows": []}
        for tag, a, b, c, d in group:
            for i in range(max(b - a, d - c)):
                hunk["rows"].append([
                    a + i + 1 if a + i < b else None, left[a + i] if a + i < b else "",
                    c + i + 1 if c + i < d else None, right[c + i] if c + i < d else "",
                    tag != "equal",
                ])
        hunks.append(hunk)
    return {"hunks": hunks, "notice": "" if hunks else "No text changes (the path or file metadata may have changed)."}


COMPARISONS = OrderedDict()
LOCK = Lock()
ASSETS = {
    "/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
    "/sources.json": ("sources.json", "application/json"), "/check.json": ("check.json", "application/json"),
    "/review.js": ("review.js", "text/javascript"), "/review.css": ("review.css", "text/css"),
}


class Handler(BaseHTTPRequestHandler):
    def send_bytes(self, data, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        port = self.server.server_port
        if self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            self.send_error(403)
            return
        if self.headers.get("Sec-Fetch-Site") not in {None, "same-origin", "none"}:
            self.send_error(403)
            return
        url = urlsplit(self.path)
        if url.path in ASSETS:
            name, mime = ASSETS[url.path]
            try:
                self.send_bytes((OUT_DIR / name).read_bytes(), mime)
            except FileNotFoundError:
                self.send_error(404)
            return
        if not url.path.startswith("/api/review/") or self.command != "GET":
            self.send_error(404)
            return
        try:
            query = parse_qs(url.query, max_num_fields=12)
            def get(key, default=""):
                return query.get(key, [default])[0]
            if url.path == "/api/review/meta":
                refs = git("for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes", "refs/tags").decode().splitlines()
                data = {"refs": ["HEAD", "WORKING", *refs], "hasOrigin": "origin" in git("remote").decode().splitlines()}
            elif url.path == "/api/review/prs":
                data = json.loads(run("gh", "pr", "list", "--repo", github_origin(), "--limit", "30",
                                      "--json", "number,title,headRefName,baseRefName,url"))
            elif url.path == "/api/review/changes":
                if get("pr"):
                    base, head = pull_request(get("pr"))
                    base_label = "PR merge base"
                else:
                    base_label = get("base")
                    if base_label:
                        base = commit(base_label)
                    else:
                        ref, base = default_base()
                        base_label = ref.removeprefix("refs/heads/").removeprefix("refs/remotes/")
                    head = get("head", "WORKING")
                    if head != "WORKING":
                        head = commit(head)
                        if get("mode") == "merge-base":
                            base = git("merge-base", base, head).decode().strip()
                            base_label = f"Merge base with {base_label}"
                data = comparison_data(base, head, base_label, get("known"))
            elif url.path == "/api/review/file":
                with LOCK:
                    comparison = COMPARISONS.get(get("token"))
                if comparison is None:
                    raise ValueError("Comparison expired. Reload it to continue.")
                base, head, _, rows = comparison
                index = int(get("index"))
                if not 0 <= index < len(rows):
                    raise ValueError("Unknown file in this comparison.")
                data = comparison_file(base, head, rows[index])
            else:
                self.send_error(404)
                return
            self.send_bytes(json.dumps(data).encode(), "application/json")
        except (ValueError, OSError, subprocess.TimeoutExpired) as error:
            self.send_bytes(json.dumps({"error": str(error)}).encode(), "application/json", 400)


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int, nargs="?", default=8793)
    port = parser.parse_args(argv).port
    require_config()
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Specx: http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
