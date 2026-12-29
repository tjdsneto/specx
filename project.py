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
from pathlib import Path
from typing import NamedTuple

from notes import ROOT_NOTE, SUFFIX, Note, read_note

SKIP_DIRS = {"node_modules", "dist", "coverage", ".git", "__pycache__"}
# What the map calls the files outside every package.
ROOT = "root"

SOURCES = (".ts", ".tsx")
# Files with imports that Specx does not open. The check counts them, so nobody thinks they were checked.
NOT_OPENED = (".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
# An import names the file that will be built. These are the files it can be built from, or be.
BUILT_FROM = {
	".js": (".ts", ".tsx", ".d.ts", ".js", ".jsx"),
	".jsx": (".tsx", ".d.ts", ".jsx"),
	".mjs": (".mts", ".d.mts", ".mjs"),
	".cjs": (".cts", ".d.cts", ".cjs"),
}
ENDINGS = ("", ".ts", ".tsx", ".d.ts", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", "/index.ts", "/index.tsx", "/index.d.ts", "/index.js", "/index.jsx")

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
	return path.endswith((".test.ts", ".test.tsx"))


def line_of(text: str, index: int) -> int:
	return text.count("\n", 0, index) + 1


def folders(paths) -> tuple[str, ...]:
	return tuple(path.removeprefix("./").strip("/") for path in paths)


def blank_comments(text: str) -> str:
	"""The same text with spaces for comments, so lines and columns stay where they are."""
	return TOKEN.sub(lambda found: re.sub(r"[^\n]", " ", found[0]) if found["comment"] else found[0], text)


def external_name(spec: str) -> str:
	"""The installed package an import names, without the path inside it."""
	if spec.startswith("node:"):
		return "node:"
	return "/".join(spec.split("/")[:2 if spec.startswith("@") else 1])


class Checked(NamedTuple):
	found: list[dict]
	# Source files read.
	files: int
	# How many files of each kind in NOT_OPENED there are.
	not_opened: Counter
	# (what the import names, where), for each import that a rule may be about and Specx cannot tell.
	unplaced: list[tuple[str, str]]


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
		if note.target:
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
		known = {package["name"] for package in self.packages} if self.declared else set()
		for note in self.notes.values():
			allowed = note.values.get("may_import")
			if allowed is None:
				continue
			if not self.declared:
				self.problem(note.file, note.lines["may_import"], "sets may_import, but no note declares a package, so there is nothing to compare")
				continue
			for name, line in allowed.items():
				if name not in known:
					self.problem(note.file, line, f"allows {name}, which no note declares as a package")

	def problem(self, file: str, line: int, why: str) -> None:
		self.problems.append({"file": file, "line": line, "why": why})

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
		rows = []
		for target, note in sorted(self.notes.items()):
			label = note.values.get("package") or target or ROOT
			if "may_import" in note.values:
				rows.append({"package": label, "may_import": list(note.values["may_import"])})
			if note.values.get("only_tests"):
				rows.append({"package": label, "only_tests": True})
		return rows + [{"package": name, "may_import": allowed} for name, allowed in self.package_rules.items()]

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
		fallback = self.source_of(os.path.join(folder, "src/index.ts"))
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
		"""Every import in a file: what it asks for, the line, and where it goes."""
		found = []
		text = blank_comments(text)
		for kind, pattern in (("from", IMPORT_FROM), ("call", CALL_IMPORT), ("bare", BARE_IMPORT)):
			for match in pattern.finditer(text):
				spec = match["spec"]
				package, resolved = self.resolve(path, spec)
				found.append({
					"specifier": spec,
					"line": line_of(text, match.start("spec")),
					"kind": match["kind"] if kind == "from" else kind,
					"clause": re.sub(r"^type\s+", "", match["clause"].strip()) if kind == "from" else "",
					"package": package,
					"resolved": resolved,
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

	def why_not(self, path: str, item: dict) -> list[str]:
		"""What is wrong with one import, and which note says so."""
		spec, target, source = item["specifier"], item["package"], self.package_of(path)
		reasons = []
		marked = self.notes.get(item["resolved"])
		if marked and marked.values.get("only_tests") and not is_test(path) and path in self.files:
			reasons.append(f"imports {spec}, which only a test may import ({marked.at('only_tests')})")
		if target is None or target == source:
			return reasons
		rule = self.rule_for(path)
		if not rule:
			return reasons or self.why_not_by_config(source, target, spec, path)
		allowed = rule.values["may_import"]
		if target not in allowed and path in self.files:
			place = "" if spec == target else ", outside every package" if target == ROOT else f", in {target}"
			reasons.append(f"imports {spec}{place}. {rule.at('may_import')} allows {'only ' + ', '.join(allowed) if allowed else 'no other package'}")
		return reasons

	def why_not_by_config(self, source: str, target: str, spec: str, path: str) -> list[str]:
		"""The rules of specx.local.json, for a project whose notes declare no package."""
		if spec.startswith(self.test_only) and not is_test(path):
			return [f"production file imports {next(item for item in self.test_only if spec.startswith(item))}"]
		allowed = self.package_rules.get(source)
		if allowed is not None and target not in allowed:
			return [f"{source} is only set to import {', '.join(allowed) or 'nothing in the workspace'}"]
		return []

	def is_unplaced(self, path: str, item: dict) -> bool:
		"""Whether a rule may be about this import and Specx cannot tell, because it does not know where the import goes."""
		spec = item["specifier"]
		if item["resolved"]:
			return False
		only_tests = not is_test(path) and any(note.values.get("only_tests") for note in self.notes.values())
		if spec.startswith(".") or self.manifest_name(spec):
			# The package is known, so may_import was checked. Only the file is not.
			return only_tests
		name = external_name(spec)
		types = "@types/" + name.removeprefix("@").replace("/", "__")
		if name in NODE or spec.startswith(RUNTIME) or {name, types} & self.installed:
			return False
		return only_tests or self.rule_for(path) is not None

	def sources(self) -> list[str]:
		return sorted(path for path in self.files if path.endswith(SOURCES) and not self.skip_source(path))

	def check(self) -> Checked:
		"""Compares every source file with the notes."""
		found, files, unplaced = list(self.problems), 0, []
		for path in self.sources():
			text = self.read(path)
			if text is None:
				continue
			files += 1
			for item in self.imports(path, text):
				found += [{"file": path, "line": item["line"], "why": why} for why in self.why_not(path, item)]
				if self.is_unplaced(path, item):
					spec = item["specifier"]
					# One line for all that an alias or a missing package brings in, and the whole path for a file that is not there.
					name = spec if spec.startswith(".") or self.manifest_name(spec) else external_name(spec)
					unplaced.append((name, f"{path}:{item['line']}"))
		others = Counter(os.path.splitext(path)[1] for path in self.files if path.endswith(NOT_OPENED) and not self.skip_source(path))
		return Checked(sorted(found, key=lambda row: (row["file"], row["line"])), files, others, unplaced)
