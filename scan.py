#!/usr/bin/env python3
"""Read a TypeScript or JavaScript project and write a clickable map next to this script.

First picture only: workspace imports, top-level symbols, Drizzle tables.
Which project comes from specx.local.json (start from specx.example.json).
Its packages and its import rules come from its own notes, or from that file when no note declares a package.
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

from project import LANGUAGES, ROOT, SETTINGS, SOURCES, Project, as_json, external_name, is_test, line_of

OUT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = OUT_DIR / SETTINGS
MAX_TEXT = 400_000


def read_config(path: Path) -> dict:
	"""The project to draw. An empty one when the file is not there yet, so the tests run on a fresh clone."""
	return json.loads(path.read_text()) if path.is_file() else {}


CONFIG = read_config(CONFIG_FILE)
REPO = Path(CONFIG.get("repo", OUT_DIR)).expanduser()
PROJECT = Project(REPO, CONFIG)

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


def is_secret(path: Path) -> bool:
	name = path.name
	if name in {".env", ".env.local"}:
		return True
	return name.endswith("_env") and ".example" not in name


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


LANGS = {**LANGUAGES, ".css": "CSS", ".scss": "SCSS"}
COMPOSE_FILES = (
	"docker-compose.yml",
	"docker-compose.yaml",
	"docker-compose.dev.yml",
	"compose.yml",
	"compose.yaml",
)


def read_json_file(path: Path) -> dict | None:
	try:
		data = json.loads(path.read_text(encoding="utf-8-sig"))
	except (OSError, ValueError):
		return None
	return data if isinstance(data, dict) else None


def manifest_package_files(files: list[Path], name: str) -> list[Path]:
	found = []
	for path in files:
		if path.name != name:
			continue
		rel_path = rel(path)
		if PROJECT.skip_source(rel_path) or "node_modules" in rel_path.split("/"):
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
		if not (REPO / name).is_file():
			continue
		for line in (PROJECT.read(name) or "").splitlines():
			stripped = line.split("#", 1)[0].strip()
			if not stripped.startswith("image:"):
				continue
			image = stripped.removeprefix("image:").strip().strip("'\"")
			if not image or image.startswith(PROJECT.own_images) or image in seen:
				continue
			seen.add(image)
			image_name, _, tag = image.partition(":")
			label = image_name.split("/")[-1].replace("-", " ").title()
			rows.append({"name": label, "version": tag or "latest", "file": name, "image": image})
	return rows


def dockerfile_base() -> str:
	if not (REPO / "Dockerfile").is_file():
		return ""
	for line in (PROJECT.read("Dockerfile") or "").splitlines():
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
		if PROJECT.skip_source(rel_path):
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
		if path.stat().st_size > MAX_TEXT:
			return None
		raw = path.read_bytes()
	except OSError:
		return None
	if b"\0" in raw[:8192]:
		return None
	return raw.decode("utf-8", errors="replace")


def walk_sources(files: list[Path]) -> list[str]:
	"""Every TypeScript file, one git ignores too. JavaScript that git ignores stays closed, because it is built or downloaded, and there may be thousands.

	The files of the check are added, so one the walk cannot reach is still named as not read.
	"""
	walked = [path for path in map(rel, files) if LANGUAGES.get(os.path.splitext(path)[1]) == "TypeScript" and not PROJECT.skip_source(path)]
	return list(dict.fromkeys(walked + PROJECT.sources()))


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


def package_lists() -> list[dict]:
	"""The lists of the rules, for a page that puts them in its own words. How each rule stands is in check.json."""
	rows = []
	for target, note in sorted(PROJECT.notes.items()):
		label = note.values.get("package") or target or ROOT
		if "may_import" in note.values:
			rows.append({"package": label, "may_import": list(note.values["may_import"])})
		if note.values.get("only_tests"):
			rows.append({"package": label, "only_tests": True})
	return rows + [{"package": name, "may_import": allowed} for name, allowed in PROJECT.package_rules.items()]


def is_schema(path: str) -> bool:
	return path.endswith(tuple(f"schema{end}" for end in SOURCES))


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


def scan(checked: dict) -> tuple[dict, dict]:
	"""The map and the text of each file. "checked" is the answer of PROJECT.check()."""
	repo_files, repo_dirs = walk_repo()
	raw_files: dict[str, dict] = {}
	tables: list[dict] = []
	for rel_path in walk_sources(repo_files):
		text = PROJECT.read(rel_path)
		if text is None:
			continue
		direct: set[str] = set()
		stars: list[str] = []
		reexports: list[tuple[str, str, str]] = []
		imports: list[dict] = []
		for item in PROJECT.imports(rel_path, text):
			spec, kind, clause = item["specifier"], item["kind"], item["clause"]
			if kind == "export" and clause.startswith("*"):
				stars.append(spec)
			elif kind == "export":
				brace = re.search(r"\{([\s\S]*)\}", clause)
				if brace:
					for local, exported in brace_exports(brace.group(1)):
						reexports.append((local, exported, spec))
						direct.add(exported)
			item["external"] = item["package"] is None and not spec.startswith(".")
			item["names"] = [{"name": original, "local": local} for original, local in names_in(clause)]
			item["dynamic"] = kind == "call"
			imports.append(item)
		symbols = top_level_symbols(text)
		for symbol in symbols:
			if symbol["visibility"] == "public" and not symbol.get("parent"):
				direct.add(symbol["name"])
		raw_files[rel_path] = {
			"path": rel_path,
			"package": PROJECT.package_of(rel_path),
			"test": is_test(rel_path),
			"symbols": symbols,
			"_source": text,
			"imports": imports,
			"_direct": direct,
			"_stars": stars,
			"_reexports": reexports,
		}
		if is_schema(rel_path):
			tables.extend(extract_tables(rel_path, text))

	export_map = build_export_map(raw_files)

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
				"dynamic": item["dynamic"],
				"names": bound,
			}
			clean_imports.append(clean)
			dst = item["package"]
			names = [n["name"] for n in item["names"]]
			reasons = PROJECT.why_not(info["path"], item)
			for found in reasons:
				outside.append(
					{
						"file": info["path"],
						"line": item["line"],
						"from": src_pkg,
						"to": dst,
						"specifier": item["specifier"],
						"names": names,
						"test": info["test"],
						"why": found.why,
						"known": found.known,
					}
				)
			if item["external"] and item["package"] is None:
				external_counts[src_pkg][external_name(item["specifier"])] += 1
				continue
			if not dst or dst == src_pkg:
				continue
			key = (src_pkg, dst)
			bucket = edge_bucket.setdefault(key, {"imports": 0, "outside": 0, "known": 0, "files": []})
			bucket["imports"] += 1
			entry = {
				"file": info["path"],
				"specifier": item["specifier"],
				"names": names,
				"test": info["test"],
			}
			if reasons:
				bucket["outside"] += 1
				entry["why"] = [found.why for found in reasons]
				entry["known_why"] = [found.why for found in reasons if found.known]
				# An import is known only when every rule it breaks lists it: one new reason makes it new.
				if all(found.known for found in reasons):
					bucket["known"] += 1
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
	for item in PROJECT.packages:
		pkg = item["name"]
		pkg_files = [f for f in files_out if f["package"] == pkg]
		# A folder with a note is on the map even when it has no file that Specx opens.
		if not pkg_files and item["path"].rstrip("/") not in PROJECT.notes:
			continue
		counts = external_counts.get(pkg, {})
		packages.append(
			{
				"id": pkg,
				"path": item["path"],
				"role": item.get("role", ""),
				"at": item.get("at"),
				"files": len(pkg_files),
				"tests": sum(1 for f in pkg_files if f["test"]),
				"externals": [
					{"name": name, "count": count}
					for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
				],
			}
		)

	edges = [
		{"from": src, "to": dst, "imports": bucket["imports"], "outside": bucket["outside"], "known": bucket["known"], "files": bucket["files"]}
		for (src, dst), bucket in sorted(edge_bucket.items())
	]
	files_out.sort(key=lambda f: f["path"])
	sources = {info["path"]: info.get("_source", "") for info in raw_files.values()}
	tree = sorted(rel(path) for path in repo_files)
	for path in repo_files:
		rel_path = rel(path)
		if rel_path in sources or PROJECT.skip_source(rel_path):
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
		"rules": package_lists(),
		"edges": edges,
		"outside": outside,
		"note_problems": checked["problems"],
		"notes": {target: note.body for target, note in PROJECT.notes.items() if note.body},
		"files": files_out,
		"tree": tree,
		"dirs": repo_dirs,
		"ignored": ignored,
		"project": read_project(repo_files),
		"tables": tables,
	}, sources


def build_export_map(raw_files: dict[str, dict]) -> dict[str, dict[str, str | None]]:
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
			_pkg, target = PROJECT.resolve(path, spec)
			if not target:
				continue
			for name, origin in walk(target, stack).items():
				out.setdefault(name, origin)
		for local, exported, spec in info["_reexports"]:
			_pkg, target = PROJECT.resolve(path, spec)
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
	# First, so it says the same as "specx check": the map opens more files.
	checked = PROJECT.check()
	graph, sources = scan(checked)
	(OUT_DIR / "check.json").write_text(as_json(checked))
	(OUT_DIR / "graph.json").write_text(json.dumps(graph, indent=2) + "\n")
	(OUT_DIR / "sources.json").write_text(json.dumps(sources, separators=(",", ":")))
	template = (OUT_DIR / "view.html").read_text()
	payload = json.dumps(graph).replace("<", "\\u003c")
	page = template.replace("__GRAPH_JSON__", payload)
	(OUT_DIR / "index.html").write_text(page)
	outside = len(graph["outside"])
	known = sum(row["known"] for row in graph["outside"])
	print(f"files {graph['file_count']}  tree {len(graph['tree'])}  tables {len(graph['tables'])}  outside-rule edges {outside}{f' ({known} known)' if known else ''}")
	if PROJECT.notes:
		source = "the notes" if PROJECT.declared else CONFIG_FILE.name
		print(f"notes {len(PROJECT.notes)}  problems in them {len(checked['problems'])}  packages and rules from {source}")
	for path in PROJECT.unread:
		print(f"could not read {path}")
	print(OUT_DIR / "index.html")


if __name__ == "__main__":
	main()
