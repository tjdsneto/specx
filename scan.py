#!/usr/bin/env python3
"""Read a TypeScript project and write a clickable map next to this script.

First picture only: workspace imports, top-level symbols, Drizzle tables.
Which project, its packages and its import rules come from specx.local.json (start from specx.example.json).
Regenerate with: python3 scan.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = OUT_DIR / "specx.local.json"
SKIP_DIRS = {"node_modules", "dist", "coverage", ".git", "__pycache__"}
MAX_TEXT = 400_000


def read_config(path: Path) -> dict:
	"""The project to draw. An empty one when the file is not there yet, so the tests run on a fresh clone."""
	return json.loads(path.read_text()) if path.is_file() else {}


CONFIG = read_config(CONFIG_FILE)
REPO = Path(CONFIG.get("repo", OUT_DIR)).expanduser()
# Runtime dumps. Listed files are the project; these trees are generated media and scratch.
GENERATED = tuple(CONFIG.get("generated", []))
# Images the project builds itself. They are not dependencies.
OWN_IMAGES = tuple(CONFIG.get("own_images", []))
# Exports only a test file may import.
TEST_ONLY = tuple(CONFIG.get("test_only", []))
PACKAGES = {
	**{item["name"]: item for item in CONFIG.get("packages", [])},
	"root": {"path": "", **CONFIG.get("root", {})},
}
# The first match wins, so a folder inside another package's folder goes before it.
PACKAGE_PREFIXES = tuple((item["path"], item["name"]) for item in CONFIG.get("packages", []))
# Same-package imports are always fine. An edge outside this list is shown, not judged.
# A package without a "may_import" has no rule; an empty list means it may import nothing in the workspace.
MAY_IMPORT = {name: item["may_import"] for name, item in PACKAGES.items() if "may_import" in item}

IMPORT_FROM = re.compile(
	r"""(?m)^[ \t]*(?P<kind>import|export)\s+(?:type\s+)?(?P<clause>[\s\S]*?)\sfrom\s+['"](?P<spec>[^'"]+)['"]"""
)
DYNAMIC_IMPORT = re.compile(r"""import\(\s*['"]([^'"]+)['"]\s*\)""")
DIRECT_EXPORT = re.compile(
	r"^(?P<export>export\s+)?(?:default\s+)?(?:async\s+)?(?P<kind>function\*?|class|const|let|var|type|interface|enum)\s+(?P<name>\w+)",
	re.M,
)
EXPORT_BRACE = re.compile(r"^export\s+(?:type\s+)?\{([^}]+)\}(?!\s*from)", re.M)
KIND_MAP = {
	"function": "function",
	"function*": "function",
	"class": "class",
	"const": "const",
	"let": "const",
	"var": "const",
	"type": "type",
	"interface": "type",
	"enum": "enum",
}


def rel(path: Path) -> str:
	return path.relative_to(REPO).as_posix()


def package_of(path: str) -> str:
	for prefix, name in PACKAGE_PREFIXES:
		if path.startswith(prefix):
			return name
	return "root"


def is_generated(rel_path: str) -> bool:
	return any(rel_path == item or rel_path.startswith(item + "/") for item in GENERATED)


def is_secret(path: Path) -> bool:
	name = path.name
	if name in {".env", ".env.local"}:
		return True
	return name.endswith("_env") and ".example" not in name


def skip_source(rel_path: str) -> bool:
	"""Listed in the tree, not loaded into the editor. These trees are big enough to break the page."""
	parts = set(rel_path.split("/"))
	if parts & SKIP_DIRS:
		return True
	return is_generated(rel_path)


def walk_repo() -> tuple[list[Path], list[str]]:
	"""Every file and directory, including dotfiles, dependencies, and gitignored dumps."""
	files: list[Path] = []
	dirs: list[str] = []
	for dirpath, dirnames, filenames in os.walk(REPO):
		rel_dir = "" if Path(dirpath) == REPO else rel(Path(dirpath))
		dirnames[:] = sorted(dirnames)
		for name in dirnames:
			dirs.append(f"{rel_dir}/{name}" if rel_dir else name)
		for name in filenames:
			files.append(Path(dirpath) / name)
	return files, dirs


LANGS = {
	".ts": "TypeScript",
	".tsx": "TypeScript",
	".js": "JavaScript",
	".mjs": "JavaScript",
	".cjs": "JavaScript",
	".py": "Python",
	".sh": "Shell",
	".php": "PHP",
	".go": "Go",
	".rb": "Ruby",
	".rs": "Rust",
	".css": "CSS",
	".scss": "SCSS",
	".vue": "Vue",
}
COMPOSE_FILES = (
	"docker-compose.yml",
	"docker-compose.yaml",
	"docker-compose.dev.yml",
	"compose.yml",
	"compose.yaml",
)


def read_json_file(path: Path) -> dict | None:
	try:
		data = json.loads(path.read_text())
	except (OSError, json.JSONDecodeError):
		return None
	return data if isinstance(data, dict) else None


def manifest_package_files(files: list[Path], name: str) -> list[Path]:
	found = []
	for path in files:
		if path.name != name:
			continue
		rel_path = rel(path)
		if skip_source(rel_path) or "node_modules" in rel_path.split("/"):
			continue
		found.append(path)
	return found


def collect_npm(files: list[Path]) -> list[dict]:
	merged: dict[str, dict] = {}
	for path in manifest_package_files(files, "package.json"):
		data = read_json_file(path)
		if not data:
			continue
		where = rel(path)
		if where == "package.json":
			where = "root"
		else:
			where = where.removesuffix("/package.json")
		for field, dev in (("dependencies", False), ("devDependencies", True)):
			for name, version in (data.get(field) or {}).items():
				if not isinstance(version, str):
					continue
				entry = merged.setdefault(name, {"name": name, "versions": [], "dev": True, "from": []})
				if version not in entry["versions"]:
					entry["versions"].append(version)
				entry["dev"] = entry["dev"] and dev
				if where not in entry["from"]:
					entry["from"].append(where)
	return [merged[name] for name in sorted(merged)]


def collect_composer(files: list[Path]) -> list[dict]:
	merged: dict[str, dict] = {}
	for path in manifest_package_files(files, "composer.json"):
		data = read_json_file(path)
		if not data:
			continue
		where = rel(path)
		where = "root" if where == "composer.json" else where.removesuffix("/composer.json")
		for field, dev in (("require", False), ("require-dev", True)):
			for name, version in (data.get(field) or {}).items():
				if not isinstance(version, str):
					continue
				entry = merged.setdefault(name, {"name": name, "versions": [], "dev": True, "from": []})
				if version not in entry["versions"]:
					entry["versions"].append(version)
				entry["dev"] = entry["dev"] and dev
				if where not in entry["from"]:
					entry["from"].append(where)
	return [merged[name] for name in sorted(merged)]


def compose_images() -> list[str]:
	return [row["image"] for row in compose_image_rows()]


def compose_image_rows() -> list[dict]:
	rows: list[dict] = []
	seen: set[str] = set()
	for name in COMPOSE_FILES:
		path = REPO / name
		if not path.is_file():
			continue
		for line in path.read_text(errors="replace").splitlines():
			stripped = line.split("#", 1)[0].strip()
			if not stripped.startswith("image:"):
				continue
			image = stripped.removeprefix("image:").strip().strip("'\"")
			if not image or image.startswith(OWN_IMAGES) or image in seen:
				continue
			seen.add(image)
			image_name, _, tag = image.partition(":")
			label = image_name.split("/")[-1].replace("-", " ").title()
			rows.append({"name": label, "version": tag or "latest", "file": name, "image": image})
	return rows


def dockerfile_base() -> str:
	path = REPO / "Dockerfile"
	if not path.is_file():
		return ""
	for line in path.read_text(errors="replace").splitlines():
		stripped = line.split("#", 1)[0].strip()
		if stripped.upper().startswith("FROM "):
			parts = stripped.split()
			return parts[1] if len(parts) > 1 else ""
	return ""


def runtime_dependencies(root_pkg: dict) -> list[dict]:
	rows: list[dict] = []
	engines = root_pkg.get("engines") if isinstance(root_pkg.get("engines"), dict) else {}
	if engines.get("node"):
		rows.append({"name": "Node", "version": str(engines["node"]), "file": "package.json", "note": ""})
	manager = root_pkg.get("packageManager")
	if isinstance(manager, str) and manager:
		tool, _, tool_version = manager.partition("@")
		note = ""
		if tool == "npm" and engines.get("npm") and str(engines["npm"]) != (tool_version or manager):
			note = f"engines {engines['npm']}"
		rows.append({"name": tool, "version": tool_version or manager, "file": "package.json", "note": note})
	elif engines.get("npm"):
		rows.append({"name": "npm", "version": str(engines["npm"]), "file": "package.json", "note": ""})
	if (REPO / "Dockerfile").is_file():
		base = dockerfile_base()
		rows.append({
			"name": "Docker Engine",
			"version": "not pinned",
			"file": "Dockerfile",
			"note": f"base image {base}" if base else "",
		})
	compose_files = [name for name in COMPOSE_FILES if (REPO / name).is_file()]
	if compose_files:
		rows.append({
			"name": "Docker Compose",
			"version": "not pinned",
			"file": compose_files[0],
			"files": compose_files,
			"note": "",
		})
	for image in compose_image_rows():
		rows.append({
			"name": image["name"],
			"version": image["version"],
			"file": image["file"],
			"note": "",
		})
	return rows


def language_counts(files: list[Path]) -> list[dict]:
	counts: dict[str, int] = defaultdict(int)
	for path in files:
		rel_path = rel(path)
		if skip_source(rel_path):
			continue
		lang = LANGS.get(path.suffix.lower())
		if lang:
			counts[lang] += 1
	return [{"name": name, "detail": f"{count} files"} for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def read_project(files: list[Path]) -> dict:
	root_pkg = read_json_file(REPO / "package.json") or {}
	root_composer = read_json_file(REPO / "composer.json") or {}
	name = root_pkg.get("name") or root_composer.get("name") or REPO.name
	description = root_pkg.get("description") or root_composer.get("description") or ""
	version = root_pkg.get("version") or root_composer.get("version") or ""
	stack: list[dict] = []
	engines = root_pkg.get("engines") if isinstance(root_pkg.get("engines"), dict) else {}
	if engines.get("node"):
		stack.append({"name": "Node", "detail": str(engines["node"])})
	manager = root_pkg.get("packageManager")
	if isinstance(manager, str) and manager:
		tool, _, tool_version = manager.partition("@")
		stack.append({"name": tool, "detail": tool_version or manager})
	elif engines.get("npm"):
		stack.append({"name": "npm", "detail": str(engines["npm"])})
	if (REPO / "Dockerfile").is_file():
		stack.append({"name": "Docker", "detail": "Dockerfile"})
	for image in compose_images():
		image_name, _, tag = image.partition(":")
		label = image_name.split("/")[-1].replace("-", " ").title()
		stack.append({"name": label, "detail": tag or image})
	languages = language_counts(files)
	stack.extend(languages)
	return {
		"name": name,
		"description": description,
		"version": version,
		"npm": collect_npm(files),
		"composer": collect_composer(files),
		"runtime": runtime_dependencies(root_pkg),
		"languages": languages,
		"stack": stack,
	}


def git_ignored(paths: list[str]) -> list[str]:
	if not paths:
		return []
	proc = subprocess.run(
		["git", "-C", str(REPO), "check-ignore", "--stdin", "-z"],
		input="\0".join(paths) + "\0",
		capture_output=True,
		text=True,
	)
	return [item for item in proc.stdout.split("\0") if item]


def read_text_source(path: Path) -> str | None:
	if is_secret(path):
		return None
	try:
		size = path.stat().st_size
	except OSError:
		return None
	if size > MAX_TEXT:
		return None
	raw = path.read_bytes()
	if b"\0" in raw[:8192]:
		return None
	return raw.decode("utf-8", errors="replace")


def walk_sources(files: list[Path]) -> list[Path]:
	return [
		path for path in files
		if path.suffix in {".ts", ".tsx"} and not skip_source(rel(path))
	]


def read_package_exports() -> dict[str, dict[str, str]]:
	"""Workspace package name → subpath export → source file relative to repo."""
	entries: dict[str, dict[str, str]] = {}
	for prefix, pkg_name in PACKAGE_PREFIXES:
		pkg_json = REPO / prefix.rstrip("/") / "package.json"
		if not pkg_json.is_file():
			continue
		data = json.loads(pkg_json.read_text())
		raw = data.get("exports") or {".": data.get("types") or data.get("main") or "./src/index.ts"}
		mapped: dict[str, str] = {}
		for key, target in raw.items():
			if isinstance(target, dict):
				target = target.get("default") or target.get("types")
			if not isinstance(target, str):
				continue
			src = dist_to_src(prefix.rstrip("/"), target)
			if src:
				mapped[key] = src
		if "." not in mapped:
			fallback = prefix.rstrip("/") + "/src/index.ts"
			if (REPO / fallback).is_file():
				mapped["."] = fallback
		entries[data.get("name") or pkg_name] = mapped
	return entries


def dist_to_src(pkg_dir: str, target: str) -> str | None:
	target = target.removeprefix("./")
	target = target.replace("dist/", "src/", 1)
	target = re.sub(r"\.d\.ts$", ".ts", target)
	target = re.sub(r"\.js$", ".ts", target)
	return existing_ts(f"{pkg_dir}/{target}")


def existing_ts(path: str) -> str | None:
	path = path.removesuffix(".js")
	candidates = [
		path,
		path + ".ts",
		path + ".tsx",
		path + ".mts",
		path + "/index.ts",
		path + "/index.tsx",
	]
	for cand in candidates:
		if (REPO / cand).is_file():
			return cand
	return None


def resolve_spec(from_file: str, spec: str, exports: dict[str, dict[str, str]]) -> tuple[str | None, str | None]:
	"""Return (package id or None, resolved file or None). External spec → (None, None)."""
	if spec.startswith("."):
		base = os.path.normpath(os.path.join(os.path.dirname(from_file), spec)).replace("\\", "/")
		if base.startswith("../"):
			resolved = existing_ts(base)
		else:
			resolved = existing_ts(base)
		if resolved:
			return package_of(resolved), resolved
		return package_of(from_file), None
	for pkg_name, subpaths in exports.items():
		if spec == pkg_name:
			return pkg_name, subpaths.get(".")
		prefix = pkg_name + "/"
		if spec.startswith(prefix):
			sub = "./" + spec[len(prefix) :]
			return pkg_name, subpaths.get(sub)
	return None, None


def names_in(clause: str) -> list[tuple[str, str]]:
	"""Imported (original, local) names. `export *` returns []."""
	clause = clause.strip()
	if not clause or clause.startswith("*"):
		return []
	found: list[tuple[str, str]] = []
	star = re.search(r"\*\s+as\s+(\w+)", clause)
	if star:
		found.append((star.group(1), star.group(1)))
	brace = re.search(r"\{([\s\S]*)\}", clause)
	if brace:
		for part in brace.group(1).split(","):
			part = re.sub(r"^type\s+", "", part.strip())
			if not part:
				continue
			alias = re.match(r"(\w+)\s+as\s+(\w+)", part)
			if alias:
				found.append((alias.group(1), alias.group(2)))
			elif re.match(r"\w+$", part):
				found.append((part, part))
		return found
	default = re.match(r"(\w+)", clause)
	if default and default.group(1) != "type":
		found.append(("default", default.group(1)))
	return found


def brace_exports(inner: str) -> list[tuple[str, str]]:
	"""(local name, exported name) from an export { } list."""
	out: list[tuple[str, str]] = []
	for part in inner.split(","):
		part = re.sub(r"^type\s+", "", part.strip())
		if not part:
			continue
		alias = re.match(r"(\w+)\s+as\s+(\w+)", part)
		if alias:
			out.append((alias.group(1), alias.group(2)))
		elif re.match(r"\w+$", part):
			out.append((part, part))
	return out


SKIP_METHOD = {
	"if", "for", "while", "switch", "catch", "return", "throw", "new", "super",
	"case", "do", "else", "await", "yield", "typeof", "void", "delete", "import",
	"from", "of", "in",
}
METHOD = re.compile(
	r"(?m)^(?P<ws>[ \t]+)(?P<prefix>(?:public |private |protected |override |readonly |static |async |get |set |declare |abstract )*)(?P<name>#?\w+)\s*(?:<[^;\n{]*>)?\s*\("
)


def line_of(text: str, index: int) -> int:
	return text.count("\n", 0, index) + 1


def declaration_end(text: str, start: int) -> tuple[int, bool]:
	"""Index of the declaration's end, and whether it opened a brace body."""
	i = start
	depth_b = depth_p = depth_k = 0
	seen_brace = False
	quote = None
	while i < len(text):
		ch = text[i]
		if quote:
			if ch == "\\":
				i += 2
				continue
			if ch == quote:
				quote = None
			i += 1
			continue
		if ch in "'\"`":
			quote = ch
			i += 1
			continue
		if text.startswith("//", i):
			nl = text.find("\n", i)
			i = len(text) if nl < 0 else nl
			continue
		if text.startswith("/*", i):
			end = text.find("*/", i + 2)
			i = len(text) if end < 0 else end + 2
			continue
		if ch == "{":
			depth_b += 1
			seen_brace = True
		elif ch == "}":
			depth_b -= 1
			if depth_b == 0 and depth_p == 0 and depth_k == 0 and seen_brace:
				return i, True
		elif ch == "(":
			depth_p += 1
		elif ch == ")":
			depth_p = max(0, depth_p - 1)
		elif ch == "[":
			depth_k += 1
		elif ch == "]":
			depth_k = max(0, depth_k - 1)
		elif ch == ";" and depth_b == 0 and depth_p == 0 and depth_k == 0:
			return i, seen_brace
		elif ch == "\n" and depth_b == 0 and depth_p == 0 and depth_k == 0 and i > start:
			j = i + 1
			while j < len(text) and text[j] in " \t\n\r":
				j += 1
			prev = i - 1
			while prev > start and text[prev] in " \t":
				prev -= 1
			prev_ch = text[prev] if prev >= start else ""
			next_ch = text[j] if j < len(text) else ""
			if next_ch != "{" and prev_ch not in "=+-*/%&|?:.,<([{" and next_ch not in "+-*/%&|?:.":
				return prev, seen_brace
		i += 1
	return max(start, len(text) - 1), seen_brace


def class_methods(text: str, class_name: str, class_ws: str, open_at: int, close_at: int) -> list[dict]:
	body = text[open_at + 1 : close_at]
	methods = []
	expect = class_ws + "\t"
	for match in METHOD.finditer(body):
		name = match.group("name")
		if name in SKIP_METHOD or match.group("ws") != expect:
			continue
		start = open_at + 1 + match.start()
		end, _seen = declaration_end(text, start)
		end = min(end, close_at)
		prefix = match.group("prefix")
		private = name.startswith("#") or "private " in prefix or "protected " in prefix
		start_line = line_of(text, start)
		end_line = line_of(text, end)
		methods.append(
			{
				"name": name,
				"kind": "method",
				"visibility": "private" if private else "public",
				"parent": class_name,
				"line": start_line,
				"end": end_line,
				"fold": end_line > start_line,
			}
		)
	return methods


def top_level_symbols(text: str) -> list[dict]:
	symbols: list[dict] = []
	seen: set[str] = set()
	for match in DIRECT_EXPORT.finditer(text):
		name = match.group("name")
		if name in seen:
			continue
		seen.add(name)
		kind = KIND_MAP[match.group("kind")]
		end, seen_brace = declaration_end(text, match.start())
		start_line = line_of(text, match.start())
		end_line = line_of(text, end)
		symbols.append(
			{
				"name": name,
				"kind": kind,
				"visibility": "public" if match.group("export") else "private",
				"line": start_line,
				"end": end_line,
				"fold": bool(seen_brace and end_line > start_line),
			}
		)
		if kind == "class":
			brace = text.find("{", match.end(), end + 1)
			if brace >= 0:
				class_ws = re.match(r"[ \t]*", text[match.start() :]).group(0)
				for method in class_methods(text, name, class_ws, brace, end):
					key = f"{name}.{method['name']}"
					if key in seen:
						continue
					seen.add(key)
					symbols.append(method)
	for match in EXPORT_BRACE.finditer(text):
		line = line_of(text, match.start())
		for _local, exported in brace_exports(match.group(1)):
			if exported in seen:
				continue
			seen.add(exported)
			symbols.append(
				{
					"name": exported,
					"kind": "const",
					"visibility": "public",
					"line": line,
					"end": line,
					"fold": False,
				}
			)
	return symbols


def skip_ws(text: str, i: int) -> int:
	while i < len(text) and text[i] in " \t\n\r":
		i += 1
	return i


def take_brace(text: str, start: int) -> tuple[str, int]:
	depth = 0
	i = start
	quote = None
	while i < len(text):
		ch = text[i]
		if quote:
			if ch == "\\":
				i += 2
				continue
			if ch == quote:
				quote = None
			i += 1
			continue
		if ch in "'\"`":
			quote = ch
			i += 1
			continue
		if ch == "/" and i + 1 < len(text) and text[i + 1] == "/":
			nl = text.find("\n", i)
			i = len(text) if nl < 0 else nl + 1
			continue
		if ch == "/" and i + 1 < len(text) and text[i + 1] == "*":
			end = text.find("*/", i + 2)
			i = len(text) if end < 0 else end + 2
			continue
		if ch == "{":
			depth += 1
		elif ch == "}":
			depth -= 1
			if depth == 0:
				return text[start + 1 : i], i + 1
		i += 1
	return text[start + 1 :], len(text)


def extract_tables(path: str, text: str, *, include_source: bool = False) -> list[dict]:
	tables: list[dict] = []
	cursor = 0
	while True:
		at = text.find("pgTable(", cursor)
		if at < 0:
			break
		k = skip_ws(text, at + len("pgTable("))
		if k >= len(text) or text[k] not in "'\"":
			cursor = at + len("pgTable(")
			continue
		endq = text.find(text[k], k + 1)
		sql_name = text[k + 1 : endq]
		k = skip_ws(text, endq + 1)
		if k < len(text) and text[k] == ",":
			k = skip_ws(text, k + 1)
		if k >= len(text) or text[k] != "{":
			cursor = at + len("pgTable(")
			continue
		body, after = take_brace(text, k)
		prefix = text[max(0, at - 200) : at]
		export_match = re.search(r"export const (\w+)\s*=\s*$", prefix)
		starts = list(re.finditer(r"(?m)^\s*(\w+)\s*:\s*([A-Za-z]+)\s*\(", body))
		columns = []
		links = []
		for i, match in enumerate(starts):
			end = starts[i + 1].start() if i + 1 < len(starts) else len(body)
			chunk = body[match.start() : end]
			columns.append(
				{
					"name": match.group(1),
					"type": match.group(2),
					"pk": ".primaryKey(" in chunk,
				}
			)
			ref = re.search(r"references\(\s*\(\)\s*=>\s*(\w+)\s*\.\s*(\w+)", chunk)
			if ref:
				links.append({"column": match.group(1), "table": ref.group(1), "to": ref.group(2)})
		extra_end = text.find("\nexport ", after)
		extra = text[after : extra_end if extra_end > 0 else len(text)]
		indexes = []
		for found in re.finditer(
			r"(uniqueIndex|index)\(\s*\"([^\"]+)\"\s*\)\.on\(\s*([^)]+)\)",
			extra,
		):
			indexes.append(
				{
					"name": found.group(2),
					"unique": found.group(1) == "uniqueIndex",
					"columns": re.findall(r"\bt\.(\w+)", found.group(3)),
				}
			)
		tables.append(
			{
				"export": export_match.group(1) if export_match else sql_name,
				"sql": sql_name,
				"file": path,
				"columns": columns,
				"links": links,
				"references": sorted({link["table"] for link in links}),
				"indexes": indexes,
			}
		)
		if include_source:
			end, _ = declaration_end(text, at)
			tables[-1]["declaration"] = text[at : end + 1]
		cursor = after
	return tables


def external_name(spec: str) -> str:
	if spec.startswith("node:"):
		return "node:"
	if spec.startswith("@"):
		scope, _, rest = spec.partition("/")
		name, _, _ = rest.partition("/")
		return f"{scope}/{name}" if name else scope
	return spec.split("/")[0]


def scan() -> dict:
	exports = read_package_exports()
	repo_files, repo_dirs = walk_repo()
	raw_files: dict[str, dict] = {}
	tables: list[dict] = []
	for path in walk_sources(repo_files):
		text = path.read_text(errors="replace")
		rel_path = rel(path)
		direct: set[str] = set()
		stars: list[str] = []
		reexports: list[tuple[str, str, str]] = []
		imports: list[dict] = []
		for match in IMPORT_FROM.finditer(text):
			spec = match.group("spec")
			clause = match.group("clause").strip()
			kind = match.group("kind")
			if kind == "export" and clause.startswith("*"):
				stars.append(spec)
			elif kind == "export":
				brace = re.search(r"\{([\s\S]*)\}", clause)
				if brace:
					for local, exported in brace_exports(brace.group(1)):
						reexports.append((local, exported, spec))
						direct.add(exported)
			names = names_in(clause)
			pkg, resolved = resolve_spec(rel_path, spec, exports)
			imports.append(
				{
					"specifier": spec,
					"package": pkg,
					"resolved": resolved,
					"external": pkg is None and not spec.startswith("."),
					"names": [{"name": original, "local": local} for original, local in names],
				}
			)
		for spec in DYNAMIC_IMPORT.findall(text):
			pkg, resolved = resolve_spec(rel_path, spec, exports)
			imports.append(
				{
					"specifier": spec,
					"package": pkg,
					"resolved": resolved,
					"external": pkg is None and not spec.startswith("."),
					"names": [],
					"dynamic": True,
				}
			)
		symbols = top_level_symbols(text)
		for symbol in symbols:
			if symbol["visibility"] == "public" and not symbol.get("parent"):
				direct.add(symbol["name"])
		raw_files[rel_path] = {
			"path": rel_path,
			"package": package_of(rel_path),
			"test": rel_path.endswith(".test.ts") or rel_path.endswith(".test.tsx"),
			"symbols": symbols,
			"_source": text,
			"imports": imports,
			"_direct": direct,
			"_stars": stars,
			"_reexports": reexports,
		}
		if rel_path.endswith("schema.ts"):
			tables.extend(extract_tables(rel_path, text))

	export_map = build_export_map(raw_files, exports)

	files_out = []
	outside = []
	edge_bucket: dict[tuple[str, str], dict] = {}
	external_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

	for info in raw_files.values():
		src_pkg = info["package"]
		clean_imports = []
		for item in info["imports"]:
			bound = []
			resolved = item["resolved"]
			mapping = export_map.get(resolved or "", {})
			for name in item["names"]:
				defined = mapping.get(name["name"]) if resolved else None
				bound.append({"name": name["name"], "local": name["local"], "defined_in": defined})
			clean = {
				"specifier": item["specifier"],
				"package": item["package"],
				"resolved": resolved,
				"external": item["external"],
				"dynamic": item.get("dynamic", False),
				"names": bound,
			}
			clean_imports.append(clean)
			dst = item["package"]
			if item["external"] and item["package"] is None:
				external_counts[src_pkg][external_name(item["specifier"])] += 1
				continue
			if not dst or dst == src_pkg:
				continue
			key = (src_pkg, dst)
			bucket = edge_bucket.setdefault(key, {"imports": 0, "outside": 0, "files": []})
			bucket["imports"] += 1
			why = outside_reason(src_pkg, dst, item["specifier"], info["path"])
			entry = {
				"file": info["path"],
				"specifier": item["specifier"],
				"names": [n["name"] for n in item["names"]],
				"test": info["test"],
			}
			if why:
				bucket["outside"] += 1
				entry["why"] = why
				outside.append(
					{
						"file": info["path"],
						"from": src_pkg,
						"to": dst,
						"specifier": item["specifier"],
						"names": entry["names"],
						"test": info["test"],
						"why": why,
					}
				)
			bucket["files"].append(entry)
		info["imports"] = clean_imports
		files_out.append({k: v for k, v in info.items() if not k.startswith("_")})

	importers: dict[str, list[str]] = defaultdict(list)
	for info in files_out:
		seen: set[str] = set()
		for item in info["imports"]:
			targets = {item["resolved"]} if item["resolved"] else set()
			for name in item["names"]:
				if name["defined_in"]:
					targets.add(name["defined_in"])
			for target in targets:
				if target and target not in seen and target != info["path"]:
					seen.add(target)
					importers[target].append(info["path"])
	for info in files_out:
		info["imported_by"] = sorted(importers.get(info["path"], []))

	for table in tables:
		users = []
		for info in files_out:
			if info["path"] == table["file"]:
				continue
			for item in info["imports"]:
				for name in item["names"]:
					if name["name"] == table["export"] and name["defined_in"] == table["file"]:
						users.append({"file": info["path"], "name": name["local"]})
		table["imported_by"] = users

	packages = []
	for pkg in [name for _, name in PACKAGE_PREFIXES] + ["root"]:
		pkg_files = [f for f in files_out if f["package"] == pkg]
		if not pkg_files:
			continue
		counts = external_counts.get(pkg, {})
		packages.append(
			{
				"id": pkg,
				"path": PACKAGES[pkg]["path"],
				"role": PACKAGES[pkg].get("role", ""),
				"at": PACKAGES[pkg].get("at"),
				"files": len(pkg_files),
				"tests": sum(1 for f in pkg_files if f["test"]),
				"externals": [
					{"name": name, "count": count}
					for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
				],
			}
		)

	edges = [
		{"from": src, "to": dst, "imports": bucket["imports"], "outside": bucket["outside"], "files": bucket["files"]}
		for (src, dst), bucket in sorted(edge_bucket.items())
	]
	files_out.sort(key=lambda f: f["path"])
	sources = {info["path"]: info.get("_source", "") for info in raw_files.values()}
	tree = sorted(rel(path) for path in repo_files)
	for path in repo_files:
		rel_path = rel(path)
		if rel_path in sources or skip_source(rel_path):
			continue
		text = read_text_source(path)
		if text is not None:
			sources[rel_path] = text
	ignored = git_ignored(tree + repo_dirs)
	return {
		"scanned_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
		"id": CONFIG.get("id", REPO.name),
		"name": CONFIG.get("name", REPO.name),
		"file_count": len(files_out),
		"packages": packages,
		"rules": [{"package": pkg, "may_import": allowed} for pkg, allowed in MAY_IMPORT.items()],
		"edges": edges,
		"outside": outside,
		"files": files_out,
		"tree": tree,
		"dirs": repo_dirs,
		"ignored": ignored,
		"project": read_project(repo_files),
		"tables": tables,
	}, sources


def outside_reason(src: str, dst: str, spec: str, file: str) -> str | None:
	if spec.startswith(TEST_ONLY) and not file.endswith((".test.ts", ".test.tsx")):
		return f"production file imports {next(item for item in TEST_ONLY if spec.startswith(item))}"
	allowed = MAY_IMPORT.get(src)
	if allowed is not None and dst not in allowed:
		return f"{src} is only set to import {', '.join(allowed) or 'nothing in the workspace'}"
	return None


def build_export_map(raw_files: dict[str, dict], exports: dict[str, dict[str, str]]) -> dict[str, dict[str, str | None]]:
	memo: dict[str, dict[str, str | None]] = {}

	def walk(path: str, stack: set[str]) -> dict[str, str | None]:
		if path in memo:
			return memo[path]
		if path in stack or path not in raw_files:
			return {}
		stack.add(path)
		info = raw_files[path]
		out: dict[str, str | None] = {name: path for name in info["_direct"]}
		for spec in info["_stars"]:
			_pkg, target = resolve_spec(path, spec, exports)
			if not target:
				continue
			for name, origin in walk(target, stack).items():
				out.setdefault(name, origin)
		for local, exported, spec in info["_reexports"]:
			_pkg, target = resolve_spec(path, spec, exports)
			if target:
				out[exported] = walk(target, stack).get(local, target)
			else:
				out[exported] = None
		stack.remove(path)
		memo[path] = out
		return out

	for path in raw_files:
		walk(path, set())
	return memo


def require_config() -> None:
	"""Stop with a plain message when there is no project to draw."""
	if not CONFIG:
		raise SystemExit(f"Specx needs {CONFIG_FILE.name}. Copy specx.example.json to it and point it at your project.")
	if not REPO.is_dir():
		raise SystemExit(f"{CONFIG_FILE.name} points at a folder that does not exist: {REPO}")


def main() -> None:
	require_config()
	graph, sources = scan()
	(OUT_DIR / "graph.json").write_text(json.dumps(graph, indent=2) + "\n")
	(OUT_DIR / "sources.json").write_text(json.dumps(sources, separators=(",", ":")))
	template = (OUT_DIR / "view.html").read_text()
	payload = json.dumps(graph).replace("<", "\\u003c")
	page = template.replace("__GRAPH_JSON__", payload)
	(OUT_DIR / "index.html").write_text(page)
	outside = len(graph["outside"])
	print(f"files {graph['file_count']}  tree {len(graph['tree'])}  tables {len(graph['tables'])}  outside-rule edges {outside}")
	print(OUT_DIR / "index.html")


if __name__ == "__main__":
	main()
