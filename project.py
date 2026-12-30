"""A project as its notes describe it: its packages, its import rules, and what breaks them.

The map (scan.py), the review (serve.py) and "specx check" all read a project through here, so they give one answer.
It only reads. Nothing here writes in the project.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from notes import ROOT_NOTE, SUFFIX, Note, read_note

SKIP_DIRS = {"node_modules", "dist", "coverage", ".git", "__pycache__"}
# What the map calls the files outside every package.
ROOT = "root"
# How a check ends.
AGREES, DISAGREES, COULD_NOT_CHECK = 0, 1, 2

# The settings of the map. A project whose notes declare no package may have its rules there.
SETTINGS = "specx.local.json"

# The languages Specx knows, by how the name of a file ends.
LANGUAGES = {
	".ts": "TypeScript", ".tsx": "TypeScript", ".mts": "TypeScript", ".cts": "TypeScript",
	".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
	".vue": "Vue", ".svelte": "Svelte", ".astro": "Astro", ".mdx": "MDX", ".coffee": "CoffeeScript",
	".py": "Python", ".rb": "Ruby", ".php": "PHP", ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin",
	".scala": "Scala", ".cs": "C#", ".swift": "Swift", ".m": "Objective-C", ".c": "C", ".cc": "C++", ".cpp": "C++", ".dart": "Dart",
	".ex": "Elixir", ".exs": "Elixir", ".lua": "Lua", ".pl": "Perl", ".r": "R", ".sh": "Shell",
}
# The files it opens. It counts the others, so nobody thinks they were checked.
SOURCES = tuple(end for end, language in LANGUAGES.items() if language in ("TypeScript", "JavaScript"))
TESTS = tuple(f".{word}{end}" for word in ("test", "spec") for end in SOURCES)
# It says what types a file has, and nothing in it runs.
DECLARATIONS = (".d.ts", ".d.mts", ".d.cts")
DECLARED_IN = {".js": ".d.ts", ".jsx": ".d.ts", ".mjs": ".d.mts", ".cjs": ".d.cts"}
# An import names the file that will be built. These are the files it can be built from, or be. The file that runs comes before the one that only says its types.
BUILT_FROM = {
	".js": (".ts", ".tsx", ".js", ".jsx", ".d.ts"),
	".jsx": (".tsx", ".jsx", ".d.ts"),
	".mjs": (".mts", ".mjs", ".d.mts"),
	".cjs": (".cts", ".cjs", ".d.cts"),
}
ENDINGS = ("", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".d.ts", "/index.ts", "/index.tsx", "/index.js", "/index.jsx", "/index.d.ts")

# What may hold a quote or a "//" without meaning it: comments, texts, and regular expressions.
TOKEN = re.compile(r"""
	(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)
	|"(?:\\.|[^"\\\n])*"
	|'(?:\\.|[^'\\\n])*'
	|`(?:\\[\s\S]|[^`\\])*`
	|(?:(?<=[=(,:\[!&|?{};\n])|(?<=return)|(?<==>))[^\S\n]*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/
""", re.X)
# Where a statement can start. Comments are blank by then.
START = r"(?m)(?:^|[;{}])[^\S\n]*"
QUOTED = r"""(?:"[^"\n]*"|'[^'\n]*')"""
# All that can stand between "import" and "from": names, stars and commas, or braces with names. So a sentence is not an import.
NAMES = rf"""(?:\{{(?:[\w$,\s]|{QUOTED})*\}}|\bas\s*{QUOTED}|(?!\b(?:import|export)\b)[\w$*,\s])"""
IMPORT_FROM = re.compile(START + rf"""(?P<kind>import|export)\b(?P<clause>{NAMES}*?)(?<![\w$])from\s*(?P<quote>['"])(?P<spec>[^'"\n]+)(?P=quote)""")
# import("x") and require("x"), but not a.require("x"), nor a name that is put together: import(`./${name}.js`).
# The word goes first and what stands before it is looked at next, because that is five times faster.
CALL_IMPORT = re.compile(r"""(?:import|require)(?:(?<![\w$.]import)(?<![\w$.]require)|(?<=\.\.\.import)|(?<=\.\.\.require))
	\s*\(\s*(?!`[^`]*\$\{)(?P<quote>['"`])(?P<spec>[^'"`\n]+)(?P=quote)\s*[,)]""", re.X)
# import "x" with no names.
BARE_IMPORT = re.compile(START + r"""import\s*(?P<quote>['"])(?P<spec>[^'"\n]+)(?P=quote)""")
# What follows "import" or "export" when the statement is about types only. In "import type from" and "import type, { a } from" it is a name.
TYPES = re.compile(r"type(?:\s+(?=[\w$])|\s*(?=[{*]))")
# import type a = require("x"), up to the require.
TYPES_REQUIRED = re.compile(r"\bimport\s+type\s+[\w$]+\s*=\s*\Z")
# The words before a "(" whose braces are not a function.
BLOCKS = {"if", "for", "await", "while", "switch", "catch", "with"}

NODE = frozenset(
	"assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns domain events fs http http2 https"
	" inspector module net os path perf_hooks process punycode querystring readline repl stream string_decoder sys timers tls trace_events tty"
	" url util v8 vm wasi worker_threads zlib".split()
)
# What Node, Bun or Deno find by themselves.
RUNTIME = ("node:", "bun:", "npm:", "jsr:", "http:", "https:", "data:")


def git(folder: Path, *args: str) -> tuple[str, str, bool]:
	"""What git prints, what it complains about, and whether it worked."""
	# A git hook sets these for its own repository, and this may be another one.
	mine = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX"}
	env = {key: value for key, value in os.environ.items() if key not in mine}
	try:
		result = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, env={**env, "LC_ALL": "C"})
	except OSError as error:
		return "", str(error), False
	return os.fsdecode(result.stdout), result.stderr.decode(errors="replace").strip(), result.returncode == 0


def is_test(path: str) -> bool:
	return path.endswith(TESTS)


def line_of(text: str, index: int) -> int:
	return text.count("\n", 0, index) + 1


def folders(paths) -> tuple[str, ...]:
	return tuple(path.removeprefix("./").strip("/") for path in paths)


def blank_comments(text: str) -> str:
	"""The same text with spaces for comments, so lines and columns stay where they are."""
	return TOKEN.sub(lambda found: re.sub(r"[^\n]", " ", found[0]) if found["comment"] else found[0], text)


def function_bodies(text: str) -> list[tuple[int, int]]:
	"""Where each function starts and ends, by its braces, or by the parentheses after "=>". A require() inside runs later, not when the file loads."""
	code = TOKEN.sub(lambda found: re.sub(r"[^\n]", " ", found[0]), text)
	bodies: list[tuple[int, int]] = []
	# What is open: where, and whether it is a function. For a parenthesis, also the word before it.
	parentheses: list[tuple[int, bool, str]] = []
	braces: list[tuple[int, bool]] = []
	# The end of the last parentheses when no brace came after them, and the word before them.
	closed, word = -1, ""
	for match in re.finditer(r"[(){}]", code):
		at, sign = match.start(), match[0]
		before = code[max(0, at - 60):at].rstrip()
		if sign == "(":
			parentheses.append((at, before.endswith("=>"), re.search(r"[\w$]*\Z", before)[0]))
		elif sign == "{":
			# Between the names a function takes and its body may stand the type it returns.
			has_names = closed >= 0 and word not in BLOCKS and re.fullmatch(r"\s*(?::\s*[\w$][^;{}()=]*)?", code[closed + 1:at])
			braces.append((at, bool(has_names) or before.endswith("=>")))
			closed = -1
		elif sign == ")" and parentheses:
			opened, is_function, word = parentheses.pop()
			closed = at
			if is_function:
				bodies.append((opened, at))
		elif sign == "}" and braces:
			opened, is_function = braces.pop()
			closed = -1
			if is_function:
				bodies.append((opened, at))
	return bodies


def circles(links: dict[str, list[str]]) -> list[tuple[list[str], int]]:
	"""The shortest circle of each group of files that can all reach each other, and how many files the group has.

	The order depends only on the names, so two runs say the same.
	"""
	return sorted((shortest_circle(group, links), len(group)) for group in groups(links) if len(group) > 1 or group[0] in links[group[0]])


def groups(links: dict[str, list[str]]) -> list[list[str]]:
	"""The files that can all reach each other. It keeps its own list of what is open, because a long chain of imports is deeper than Python can go."""
	found: list[list[str]] = []
	number: dict[str, int] = {}
	lowest: dict[str, int] = {}
	# Seen, and not in a group yet.
	waiting: dict[str, None] = {}
	for start in links:
		if start in number:
			continue
		number[start] = lowest[start] = len(number)
		waiting[start] = None
		steps = [(start, iter(links[start]))]
		while steps:
			file, targets = steps[-1]
			for target in targets:
				if target not in number:
					number[target] = lowest[target] = len(number)
					waiting[target] = None
					steps.append((target, iter(links[target])))
					break
				if target in waiting:
					lowest[file] = min(lowest[file], number[target])
			else:
				steps.pop()
				if steps:
					above = steps[-1][0]
					lowest[above] = min(lowest[above], lowest[file])
				if lowest[file] == number[file]:
					group = []
					while not group or group[-1] != file:
						group.append(waiting.popitem()[0])
					found.append(group)
	return found


def shortest_circle(group: list[str], links: dict[str, list[str]]) -> list[str]:
	"""Starts at the first name in it. When two are as short, the first name decides."""
	best: list[str] = []
	left = set(group)
	for start in sorted(group):
		before: dict[str, str] = {}
		level, length = [start], 1
		while level and (not best or length < len(best)):
			last = next((file for file in level if start in links[file]), None)
			if last:
				best = [last]
				while best[-1] != start:
					best.append(before[best[-1]])
				best.reverse()
				break
			further = []
			for file in level:
				for target in links[file]:
					if target in left and target not in before and target != start:
						before[target] = file
						further.append(target)
			level, length = further, length + 1
		# Every circle through this file was looked at.
		left.remove(start)
	return best


def result(repo: Path, **found) -> dict:
	"""How a check came out, in the form that check.json keeps. Without anything found, it is a check that could not be made."""
	commit, _, has_commit = git(repo, "rev-parse", "--short", "HEAD")
	changes, _, worked = git(repo, "--no-optional-locks", "status", "--porcelain", "--untracked-files=normal", "--", ".")
	return {
		"specx": 1,
		"project": repo.resolve().name,
		"commit": commit.strip() if has_commit else None,
		"changed": bool(changes) if worked else None,
		"checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
		"ends_with": COULD_NOT_CHECK,
		"rules": [],
		"problems": [],
		"left_out": {"unread": [], "not_followed": [], "not_opened": {}},
		"counts": {"notes": 0, "rules": 0, "files": 0},
		**found,
	}


def could_not_check(repo: Path, why: str) -> dict:
	return result(repo, could_not_check=why)


def as_json(checked: dict) -> str:
	return json.dumps(checked, indent="\t") + "\n"


def place(file: str, line: int, why: str) -> dict:
	return {"file": file, "line": line, "why": why}


def in_order(places: list[dict]) -> list[dict]:
	return sorted(places, key=lambda row: (row["file"], row["line"]))


def external_name(spec: str) -> str:
	"""The installed package an import names, without the path inside it."""
	if spec.startswith("node:"):
		return "node:"
	return "/".join(spec.split("/")[:2 if spec.startswith("@") else 1])


class Break(NamedTuple):
	"""One import against one rule."""
	# The id of the rule, as in Project.rules().
	rule: str
	why: str
	# The note says that this file breaks it today.
	known: bool = False


def rule(file: str, line: int, kind: str, about: str, says: str, which: str = "") -> dict:
	return {"id": f"{file}#{kind}{which}", "about": about, "kind": kind, "says": says, "note": file, "line": line, "by": "specx"}


def allows(may_import, may_import_types=()) -> str:
	"""What the two lists of a rule let in, in words."""
	types = ", ".join(name for name in may_import_types if name not in may_import)
	if not may_import:
		return f"only types from {types}" if types else "no other package"
	return f"only {', '.join(may_import)}" + (f", and types from {types}" if types else "")


def known_files(note: Note) -> dict[str, tuple[str, int]]:
	"""The files that may break the rule of this note today: each path, as the note writes it and on which line."""
	return {os.path.normpath(name): (name, line) for name, line in note.values.get("known", {}).items()}


class Project:
	"""Reads the notes of one folder. "config" is specx.local.json, for a project whose notes declare no package."""

	def __init__(self, repo: Path, config: dict | None = None):
		self.repo = repo
		config = config or {}
		self.unread: list[str] = []
		self.files: set[str] = set()
		self.folders: set[str] = set()
		listed, complaint, worked = git(repo, "ls-files", "-t", "--cached", "--others", "--exclude-standard", "-z")
		self.git_error = "" if worked else complaint or "git failed"
		for entry in filter(None, listed.split("\0")):
			tag, path = entry[0], entry[2:]
			if tag == "?" and "node_modules" in path.split("/"):
				# Installed, in a project that does not tell git to ignore it.
				continue
			self.list_file(path)
		if worked:
			# Git goes on without a folder it may not open, and only says so.
			closed = re.findall(r"could not open directory '(.*?)/?': ", complaint)
			self.unread += closed
			self.folders.update(closed)
		self.folders.update(parent.as_posix() for path in self.files for parent in Path(path).parents if parent.name)
		self.problems: list[dict] = []
		self.notes: dict[str, Note] = {}
		self.read_notes()
		self.declared = [note for note in self.notes.values() if "package" in note.values]
		if self.declared:
			self.packages_from_notes(config)
		else:
			self.packages_from_config(config)
		self.compare_notes()
		self.read_manifests()

	def list_file(self, path: str) -> None:
		if os.path.isdir(self.repo / path):
			# Another repository inside this one. Git lists its folder, not its files.
			self.folders.add(path.rstrip("/"))
			return
		try:
			os.lstat(self.repo / path)
		except (FileNotFoundError, NotADirectoryError):
			# Git still lists a tracked file after someone deletes it.
			return
		except OSError:
			# It is there, in a folder that cannot be opened. Reading it will say so.
			pass
		self.files.add(path)

	def read(self, path: str) -> str | None:
		"""The text of a file. None when it cannot be read or is not text, and then it is on the list of unread files."""
		try:
			data = (self.repo / path).read_bytes()
		except OSError:
			data = b"\0"
		if b"\0" in data:
			if path not in self.unread:
				self.unread.append(path)
			return None
		return data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")

	# The notes

	def read_notes(self) -> None:
		# The root note first: it says which folders are generated, and the notes in those are not read.
		self.generated = self.own_images = ()
		if ROOT_NOTE in self.files:
			self.add_note(ROOT_NOTE, "")
		if "" in self.notes:
			root = self.notes[""].values
			self.generated = folders(root.get("generated", ()))
			self.own_images = tuple(root.get("own_images", ()))
		for path in sorted(self.files - {ROOT_NOTE}):
			name = path.rpartition("/")[2].lower()
			if (name != ROOT_NOTE and not name.endswith(SUFFIX)) or self.skip_source(path):
				continue
			target = path.removesuffix(SUFFIX)
			if target == path or target.endswith("/") or not target:
				self.problem(path, 1, f"is not beside anything. The note of a folder is <folder>{SUFFIX}, next to the folder, and the note of the whole project is {ROOT_NOTE} at the top.")
				continue
			self.add_note(path, target)

	def add_note(self, file: str, target: str) -> None:
		text = self.read(file)
		if text is None:
			return
		note = read_note(file, target, text)
		for line, why in note.problems:
			self.problem(file, line, why)
		self.check_place(note)
		self.notes[target] = note

	def check_place(self, note: Note) -> None:
		"""A key that means nothing where the note sits is a rule that is off, so it is a problem, and it is dropped."""
		is_file, is_folder = note.target in self.files, not note.target or note.target in self.folders
		if not is_file and not is_folder:
			self.problem(note.file, note.lines.get("about", 1), f"describes {note.target}, which is not in the project: it moved, was removed, or git ignores it")
			return
		place = note.target or "."
		if "about" in note.values and os.path.normpath(note.values["about"]) != place:
			self.problem(note.file, note.lines["about"], f"says it is about {note.values['about']}, but it sits where the note about {place} goes")
		if not is_folder:
			self.misplaced(note, "package", "describes a file, and only a folder can be a package")
		if note.target and note.values.get("package") == ROOT:
			self.misplaced(note, "package", f'cannot call its folder "{ROOT}". The map calls the files outside every package that')
		if not is_file:
			self.misplaced(note, "only_tests", "describes a folder, and only_tests works on one file")
		for key, what in (("may_import_types", "the list it adds to"), ("known", "the rule that its files break")):
			if "may_import" in note.lines and "may_import" not in note.values:
				# The list is there and cannot be read, which is already a problem.
				note.values.pop(key, None)
			elif "may_import" not in note.values:
				self.misplaced(note, key, f"sets {key} without may_import, {what}")
		if note.target:
			self.misplaced(note, "circles", f"cannot set circles. Only {ROOT_NOTE} at the top can")
			self.misplaced(note, "generated", f"cannot set generated. Only {ROOT_NOTE} at the top can")
			self.misplaced(note, "own_images", f"cannot set own_images. Only {ROOT_NOTE} at the top can")

	def misplaced(self, note: Note, key: str, why: str) -> None:
		if key in note.values:
			self.problem(note.file, note.lines[key], why)
			del note.values[key]

	def compare_notes(self) -> None:
		"""What only shows when the notes are read together."""
		first: dict[str, Note] = {}
		for note in self.declared:
			name = note.values["package"]
			if name in first:
				self.problem(note.file, note.lines["package"], f"declares the package {name}, and so does {first[name].at('package')}")
			first.setdefault(name, note)
		names = {package["name"] for package in self.packages} if self.declared else set()
		for note in self.notes.values():
			allowed, types = note.values.get("may_import"), note.values.get("may_import_types", {})
			if allowed is None:
				continue
			if not self.declared:
				self.problem(note.file, note.lines["may_import"], "sets may_import, but no note declares a package, so there is nothing to compare")
				continue
			for name, line in [*allowed.items(), *types.items()]:
				if name not in names:
					self.problem(note.file, line, f"allows {name}, which no note declares as a package")
			for name in types:
				if name in allowed:
					self.problem(note.file, types[name], f"allows only the types of {name}, but may_import allows all of it")

	def problem(self, file: str, line: int, why: str) -> None:
		self.problems.append(place(file, line, why))

	# The packages

	def packages_from_notes(self, config: dict) -> None:
		"""The notes say everything about them, except where a card starts on this machine's map."""
		places = {item.get("name"): item.get("at") for item in config.get("packages", [])}
		cards: dict[str, dict] = {}
		self.prefixes = []
		for note in sorted(self.declared, key=lambda note: note.target):
			name, path = note.values["package"], note.target and note.target + "/"
			self.prefixes.append((path, name))
			cards.setdefault(name, {"path": path, "name": name, "role": note.role, "at": places.get(name)})
		# The deepest folder wins.
		self.prefixes.sort(key=lambda item: -len(item[0]))
		root = {"path": "", "name": ROOT, "at": config.get("root", {}).get("at")}
		if "" in self.notes:
			root["role"] = self.notes[""].role
			root["name"] = self.notes[""].values.get("package", ROOT)
			cards.pop(root["name"], None)
		self.packages = [*cards.values(), root]
		self.test_only: tuple[str, ...] = ()
		self.package_rules: dict[str, list[str]] = {}

	def packages_from_config(self, config: dict) -> None:
		packages = config.get("packages", [])
		self.packages = [*packages, {"path": "", "name": ROOT, **config.get("root", {})}]
		# The first match wins, so a folder inside another package's folder goes before it.
		self.prefixes = [(item["path"], item["name"]) for item in packages]
		self.generated += folders(config.get("generated", ()))
		self.own_images += tuple(config.get("own_images", ()))
		# Exports only a test file may import.
		self.test_only = tuple(config.get("test_only", ()))
		# A package without a "may_import" has no rule; an empty list means it may import nothing in the workspace.
		self.package_rules = {item["name"]: item["may_import"] for item in self.packages if "may_import" in item}

	def package_of(self, path: str) -> str:
		return next((name for prefix, name in self.prefixes if path.startswith(prefix)), ROOT)

	def skip_source(self, path: str) -> bool:
		"""Listed in the tree, not opened: dependencies, builds and generated files. A file git knows is source, whatever its folder is called."""
		return self.is_generated(path) or (path not in self.files and bool(set(path.split("/")) & SKIP_DIRS))

	def is_generated(self, path: str) -> bool:
		return any(path == item or path.startswith(item + "/") for item in self.generated)

	def rules(self) -> list[dict]:
		"""The rules the project wrote, each with an id and in words. Specx has none of its own."""
		rows = []
		for target, note in sorted(self.notes.items()):
			if target and target not in self.files and target not in self.folders:
				# What it was about is gone, and that is a problem. Nobody can say that its rule holds.
				continue
			about = target or "."
			if "may_import" in note.values and self.has_packages():
				rows.append(rule(note.file, note.lines["may_import"], "may_import", about, f"may import {allows(note.values['may_import'], note.values.get('may_import_types', ()))}"))
			if note.values.get("only_tests"):
				rows.append(rule(note.file, note.lines["only_tests"], "only_tests", about, "only a test may import it"))
			if "circles" in note.values:
				may = "should" if note.values["circles"] == "warn" else "may"
				rows.append(rule(note.file, note.lines["circles"], "circles", about, f"files {may} not import each other in a circle"))
		for name, allowed in self.package_rules.items():
			rows.append(rule(SETTINGS, 1, "may_import", name, f"may import {allows(allowed)}", f" {name}"))
		return rows + [rule(SETTINGS, 1, "only_tests", name, "only a test may import it", f" {name}") for name in self.test_only]

	def has_packages(self) -> bool:
		"""Whether there is another package to import, as the notes or the settings say. Without one, may_import compares nothing."""
		return bool(self.declared) or len(self.packages) > 1

	# The imports

	def read_manifests(self) -> None:
		"""The names other packages import, each with its folder and the source file behind each of its exports."""
		self.manifests: dict[str, dict] = {}
		# What the project installs, by the names in every package.json.
		self.installed: set[str] = set()
		declared = {prefix.rstrip("/"): name for prefix, name in self.prefixes}
		# A folder nobody wrote a note for is still another package.
		others = sorted(os.path.dirname(path) for path in self.files if os.path.basename(path) == "package.json" and not self.skip_source(path))
		names: list[tuple[str, dict]] = []
		for folder in dict.fromkeys([*declared, *(others if self.notes else [])]):
			data = self.read_manifest(os.path.join(folder, "package.json"))
			# The settings know only the packages they list. To them this one is installed, like any other.
			package = self.package_of(folder + "/") if self.declared or folder in declared else None
			manifest = {"package": package, "folder": folder, "exports": self.read_exports(folder, data)}
			for field in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
				if isinstance(data.get(field), dict):
					self.installed.update(data[field])
			if folder in declared:
				# The name in the note holds even when package.json has another one, or is not there.
				self.manifests.setdefault(declared[folder], manifest)
			if isinstance(data.get("name"), str):
				names.append((data["name"], manifest))
		for name, manifest in names:
			self.manifests.setdefault(name, manifest)

	def read_manifest(self, file: str) -> dict:
		text = self.read(file) if file in self.files or os.path.lexists(self.repo / file) else None
		if text is None:
			return {}
		try:
			data = json.loads(text)
		except ValueError:
			self.unread.append(file)
			return {}
		return data if isinstance(data, dict) else {}

	def read_exports(self, folder: str, data: dict) -> dict[str, str]:
		"""Subpath, such as "." or "./testing", to source file."""
		raw = data.get("exports") or data.get("types") or data.get("main") or "./src/index.ts"
		if not isinstance(raw, dict) or not any(key.startswith(".") for key in raw):
			raw = {".": raw}
		mapped: dict[str, str] = {}
		for key, target in raw.items():
			while isinstance(target, dict):
				target = target.get("default") or target.get("import") or target.get("types")
			source = isinstance(target, str) and self.dist_to_src(folder, target)
			if source:
				mapped[key] = source
		fallback = self.source_of(os.path.join(folder, "src/index.ts")) or self.source_of(os.path.join(folder, "index"))
		if fallback:
			mapped.setdefault(".", fallback)
		return mapped

	def dist_to_src(self, folder: str, target: str) -> str | None:
		target = target.removeprefix("./").replace("dist/", "src/", 1)
		return self.source_of(os.path.join(folder, re.sub(r"(\.d)?\.[cm]?[jt]sx?$", "", target)))

	def source_of(self, path: str) -> str | None:
		"""The file behind the path in an import. The TypeScript comes before what is built from it."""
		stem, end = os.path.splitext(path)
		for name in [*(stem + other for other in BUILT_FROM.get(end, ())), *(path + other for other in ENDINGS)]:
			if os.path.isfile(self.repo / name):
				return os.path.normpath(name)
		return None

	def resolve(self, from_file: str, spec: str) -> tuple[str | None, str | None]:
		"""The package an import goes to and the file, each None when it is not known. An installed package gives neither."""
		spec = spec.partition("?")[0]
		if spec.startswith("."):
			base = os.path.normpath(os.path.join(os.path.dirname(from_file), spec))
			found = self.source_of(base)
			if found:
				return self.package_of(found), found
			# The file is gone or not built yet. The folder still says whose it is.
			return self.package_of(from_file if base.startswith("..") else base + "/"), None
		name = self.manifest_name(spec)
		if not name:
			return None, None
		manifest, sub = self.manifests[name], spec[len(name) + 1:]
		file = manifest["exports"].get("./" + sub if sub else ".")
		if not file and sub:
			# No such export by name: a pattern such as "./*", or a package without exports.
			file = self.source_of(os.path.join(manifest["folder"], sub)) or self.source_of(os.path.join(manifest["folder"], "src", sub))
		return manifest["package"], file

	def manifest_name(self, spec: str) -> str | None:
		"""The package of this project that an import names. None for an installed one, and for what Node brings: that one wins over a package."""
		return None if spec in NODE else next((name for name in self.manifests if spec == name or spec.startswith(name + "/")), None)

	def imports(self, path: str, text: str) -> list[dict]:
		"""Every import in a file: what it asks for, the line, where it goes, whether it is for types only, and whether it runs when the file loads."""
		found = []
		text = blank_comments(text)
		bodies: list[tuple[int, int]] | None = None
		for kind, pattern in (("from", IMPORT_FROM), ("call", CALL_IMPORT), ("bare", BARE_IMPORT)):
			for match in pattern.finditer(text):
				spec, at = match["spec"], match.start()
				package, resolved = self.resolve(path, spec)
				clause = match["clause"].strip() if kind == "from" else ""
				types = TYPES.match(clause)
				loads = not types
				if kind == "call":
					required = match[0].startswith("require")
					types = required and TYPES_REQUIRED.search(text, max(0, at - 200), at)
					if required and bodies is None:
						bodies = function_bodies(text)
					loads = required and not types and not text[max(0, at - 60):at].rstrip().endswith("=>") and not any(start < at < end for start, end in bodies)
				found.append({
					"specifier": spec,
					"line": line_of(text, match.start("spec")),
					"kind": match["kind"] if kind == "from" else kind,
					"clause": clause[types.end():] if kind == "from" and types else clause,
					"package": package,
					"resolved": resolved,
					"types": bool(types),
					"loads": loads and not path.endswith(DECLARATIONS),
				})
		return found

	# The check

	def rule_for(self, path: str) -> Note | None:
		"""The nearest note that sets may_import: beside the file, then beside its folder, and up to the top."""
		while True:
			note = self.notes.get(path)
			if note and "may_import" in note.values:
				return note
			if not path:
				return None
			path = path.rpartition("/")[0]

	def only_tests(self, file: str | None) -> Note | None:
		"""The note that keeps a file for tests. A .d.ts beside a JavaScript file is about that file, so its note counts too."""
		stem, end = os.path.splitext(file or "")
		for name in (file, stem + DECLARED_IN.get(end, end)):
			note = self.notes.get(name)
			if note and note.values.get("only_tests"):
				return note
		return None

	def why_not(self, path: str, item: dict) -> list[Break]:
		"""What is wrong with one import, and which note says so."""
		spec, target, source = item["specifier"], item["package"], self.package_of(path)
		found = []
		marked = self.only_tests(item["resolved"])
		if marked and not is_test(path) and path in self.files:
			found.append(Break(f"{marked.file}#only_tests", f"imports {spec}, which only a test may import ({marked.at('only_tests')})"))
		if target is None or target == source:
			return found
		note = self.rule_for(path)
		if not note:
			return found or self.why_not_by_config(source, target, spec, path)
		allowed, types = note.values["may_import"], note.values.get("may_import_types", ())
		if target in allowed or (target in types and item["types"]) or path not in self.files:
			return found
		where = "" if spec == target else ", outside every package" if target == ROOT else f", in {target}"
		if target in types:
			why = f'{note.at("may_import_types")} allows only its types: write "{"export" if item["kind"] == "export" else "import"} type"'
		else:
			why = f"{note.at('may_import')} allows {allows(allowed, types)}"
		return [*found, Break(f"{note.file}#may_import", f"imports {spec}{where}. {why}", path in known_files(note))]

	def why_not_by_config(self, source: str, target: str, spec: str, path: str) -> list[Break]:
		"""The rules of specx.local.json, for a project whose notes declare no package."""
		if spec.startswith(self.test_only) and not is_test(path):
			name = next(item for item in self.test_only if spec.startswith(item))
			return [Break(f"{SETTINGS}#only_tests {name}", f"production file imports {name}")]
		allowed = self.package_rules.get(source)
		if allowed is not None and target not in allowed:
			return [Break(f"{SETTINGS}#may_import {source}", f"{source} is only set to import {', '.join(allowed) or 'nothing in the workspace'}")]
		return []

	def not_followed(self, path: str, item: dict) -> list[str]:
		"""The ids of the rules that may be about this import, when Specx cannot tell because it does not know where the import goes."""
		spec = item["specifier"]
		if item["resolved"]:
			return []
		rules = []
		# In a path or in a package of the project only the file is not known. So may_import was checked, and the rules below were not.
		if not spec.startswith(".") and not self.manifest_name(spec):
			name = external_name(spec)
			types = "@types/" + name.removeprefix("@").replace("/", "__")
			if name in NODE or spec.startswith(RUNTIME) or {name, types} & self.installed:
				return []
			rules += self.may_import_id(path)
		if not is_test(path):
			rules += [f"{note.file}#only_tests" for note in self.notes.values() if note.values.get("only_tests")]
		if item["loads"] and "" in self.notes and "circles" in self.notes[""].values:
			rules.append(f"{ROOT_NOTE}#circles")
		return rules

	def may_import_id(self, path: str) -> list[str]:
		"""The rule that says what a file may import, when there is one."""
		note = self.rule_for(path)
		if note:
			return [f"{note.file}#may_import"] if self.has_packages() else []
		source = self.package_of(path)
		return [f"{SETTINGS}#may_import {source}"] if source in self.package_rules else []

	def is_source(self, path: str) -> bool:
		return path.endswith(SOURCES) and not self.skip_source(path)

	def sources(self) -> list[str]:
		return sorted(filter(self.is_source, self.files))

	def check(self) -> dict:
		"""Compares every source file with the notes. What "specx check" prints, what check.json keeps and what the map shows all come from this one answer."""
		if self.git_error:
			return could_not_check(self.repo, f"git cannot list the files of {self.repo}: {self.git_error}")
		rows = {row["id"]: {**row, "state": "holds", "files": 0, "broken": [], "known": [], "warnings": [], "not_followed": 0} for row in self.rules()}
		if not (self.notes or self.problems or self.unread or rows):
			return could_not_check(self.repo, f"{self.repo} has no notes to check. The README of Specx says how to write one.")
		files, lost = 0, {}
		# For each file, the files it needs to load and the line that asks for each.
		loads: dict[str, dict[str, int]] = {}
		for path in self.sources():
			text = self.read(path)
			if text is None:
				continue
			files += 1
			for rule_id in self.may_import_id(path):
				rows[rule_id]["files"] += 1
			loads[path] = {}
			for item in self.imports(path, text):
				line = item["line"]
				for found in self.why_not(path, item):
					rows[found.rule]["known" if found.known else "broken"].append(place(path, line, found.why))
				if item["loads"] and item["resolved"]:
					loads[path][item["resolved"]] = min(line, loads[path].get(item["resolved"], line))
				asked = self.not_followed(path, item)
				for rule_id in asked:
					rows[rule_id]["not_followed"] += 1
				if asked:
					# One name for all that an alias or a missing package brings in, and the whole path for a file that is not there.
					spec = item["specifier"]
					name = spec if spec.startswith(".") or self.manifest_name(spec) else external_name(spec)
					lost.setdefault(name, {"name": name, "file": path, "line": line, "times": 0})["times"] += 1
		if f"{ROOT_NOTE}#circles" in rows:
			self.look_for_circles(rows[f"{ROOT_NOTE}#circles"], loads)
		problems = [*self.problems, *(problem for note in self.notes.values() if f"{note.file}#may_import" in rows
			for problem in self.compare_known(note, rows[f"{note.file}#may_import"]["known"]))]
		for row in rows.values():
			if row["kind"] != "may_import":
				row["files"] = files
			for key in ("broken", "known", "warnings"):
				row[key] = in_order(row[key])
			row["state"] = "broken" if row["broken"] else "warns" if row["warnings"] else "known" if row["known"] else "holds"
		others = Counter(end for end in (os.path.splitext(path)[1].lower() for path in self.files if not self.skip_source(path)) if end in LANGUAGES and end not in SOURCES)
		return result(
			self.repo,
			ends_with=DISAGREES if problems or any(row["broken"] for row in rows.values()) else COULD_NOT_CHECK if self.unread or not files else AGREES,
			rules=list(rows.values()),
			problems=in_order(problems),
			left_out={
				"unread": list(self.unread),
				"not_followed": sorted(lost.values(), key=lambda row: -row["times"]),
				"not_opened": dict(others.most_common()),
			},
			counts={"notes": len(self.notes), "rules": len(rows), "files": files},
		)

	def look_for_circles(self, row: dict, loads: dict[str, dict[str, int]]) -> None:
		note = self.notes[""]
		links = {path: sorted(target for target in targets if target in loads) for path, targets in loads.items()}
		for circle, size in circles(links):
			first, second = circle[0], circle[1 % len(circle)]
			why = f"is in a circle of imports: {' -> '.join([*circle, first])} ({note.at('circles')})"
			if size > len(circle):
				why += f". It is the shortest one among {size} files that all lead to each other"
			row["broken" if note.values["circles"] == "fail" else "warnings"].append(place(first, loads[first][second], why))

	def compare_known(self, note: Note, broken: list[dict]) -> list[dict]:
		"""What is wrong with the list of known files. It can only get shorter, so a file with no reason to be on it is a problem."""
		found, still = [], {row["file"] for row in broken}
		for path, (name, line) in known_files(note).items():
			nearest = self.rule_for(path)
			if path in self.folders:
				why = "which is a folder. It takes files"
			elif path not in self.files:
				if any(path.startswith(folder + "/") for folder in self.unread):
					continue
				why = "which is not in the project: it moved, was removed, or git ignores it"
			elif nearest is not note:
				why = f"but {nearest.file} decides for it" if nearest else "but this note does not decide for it"
			elif not self.is_source(path):
				why = "which Specx does not open"
			elif path in still or self.unread:
				# When something could not be read, the break may be in there.
				continue
			else:
				why = "where nothing breaks this rule any more. Take it off the list"
			found.append(place(note.file, line, f"known lists {name}, {why}"))
		return found
