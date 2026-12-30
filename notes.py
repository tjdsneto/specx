"""Read one .specx.md note: a few keys of front matter, then plain markdown.

Python has no YAML parser, so this reads the small part a note needs.
A line it cannot read is a problem with a line number, never a guess: a rule that is misread is a rule that is off.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import get_close_matches

SUFFIX = ".specx.md"
ROOT_NOTE = "specx.md"
# What each key holds: a kind of value, or the only words it can be.
KEYS = {
	"about": str,
	"package": str,
	"may_import": list,
	"may_import_types": list,
	"known": list,
	"only_tests": bool,
	"circles": ("warn", "fail"),
	"generated": list,
	"own_images": list,
}
EXPECTED = {str: "one text", list: "a list, such as [a, b] or one \"- item\" per line", bool: "true or false"}

KEY_LINE = re.compile(r"([^\s:#-][^:]*):(?:\s+(.*))?")
ITEM_LINE = re.compile(r"\s*-\s+(.*)")
# A text in quotes, or one without that does not start with a sign that means something else in YAML.
# "@" means something else too, but package names start with it.
TEXT = re.compile(r"""("[^"\\]+"|'[^']+'|[^\s"'\[\]{},#&*!|>%`-](?:(?!\s#).)*)(?:\s+#.*)?""")
# The same inside brackets, where a comma or a bracket ends it.
LIST_ITEM = re.compile(r"""\s*("[^"\\]+"|'[^']+'|[^\s"'\[\]{},#&*!|>%`-](?:(?!\s#)[^\[\]{},"'])*)\s*(?:,|(?=\]))""")
LIST_END = re.compile(r"\s*\](?:\s+#.*)?")


@dataclass
class Note:
	file: str
	# The path it describes. Empty for the note of the whole project.
	target: str
	values: dict = field(default_factory=dict)
	lines: dict[str, int] = field(default_factory=dict)
	# (line, what is wrong)
	problems: list[tuple[int, str]] = field(default_factory=list)
	body: str = ""

	@property
	def role(self) -> str:
		"""The first paragraph, on one line. A heading is not a paragraph."""
		for block in re.split(r"\n[ \t]*\n", self.body):
			lines = [line.strip() for line in block.split("\n") if not re.match(r"\s*#{1,6}\s", line)]
			if any(lines):
				return " ".join(filter(None, lines))
		return ""

	def at(self, key: str) -> str:
		"""Where the note says it, as file:line."""
		return f"{self.file}:{self.lines.get(key, 1)}"


def read_value(raw: str) -> str | bool | list[str] | None:
	"""A text, true or false, or a list in brackets. None when it is something else."""
	if raw.startswith("["):
		return read_list(raw)
	found = TEXT.fullmatch(raw)
	if not found:
		return None
	return {"true": True, "false": False}.get(found[1].strip(), unquote(found[1]))


def read_list(raw: str) -> list[str] | None:
	"""One item at a time, so a long list with a mistake at its end is refused at once."""
	items, at = [], 1
	while not LIST_END.fullmatch(raw, at):
		item = LIST_ITEM.match(raw, at)
		if not item:
			return None
		items.append(unquote(item[1]))
		at = item.end()
	return items


def fits(value: str | bool | list[str] | None, kind: type | tuple[str, ...]) -> bool:
	return value in kind if isinstance(kind, tuple) else type(value) is kind


def unquote(text: str) -> str:
	text = text.strip()
	return text[1:-1] if text[0] in "\"'" else text


def read_note(file: str, target: str, text: str) -> Note:
	note = Note(file, target)
	lines = text.split("\n")
	if lines[0].rstrip() != "---":
		note.body = text.strip()
		first = next((i for i, line in enumerate(lines) if line.strip()), 0)
		key = KEY_LINE.fullmatch(lines[first].rstrip())
		if lines[first].rstrip() == "---" or (key and key[1].strip() in KEYS):
			note.problems.append((first + 1, "front matter has to start on line 1, with a line of three dashes"))
		return note
	end = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---"), None)
	if end is None:
		note.problems.append((1, "the front matter has no closing line of three dashes"))
		return note
	note.body = "\n".join(lines[end + 1:]).strip()
	read_front_matter(note, lines[1:end])
	return note


def read_front_matter(note: Note, lines: list[str]) -> None:
	# The list that the "- item" lines below a key belong to. A list keeps the line of each item: {item: line}.
	items: dict[str, int] | None = None
	waiting: str | None = None
	for number, line in enumerate(lines, 2):
		line = line.rstrip()
		if not line or line.lstrip().startswith("#"):
			continue
		item = ITEM_LINE.fullmatch(line)
		if item and items is not None:
			value = read_value(item[1])
			if isinstance(value, str):
				items[value] = number
			else:
				note.problems.append((number, f"cannot read this item: {item[1]}"))
			waiting = None
			continue
		no_value(note, waiting)
		items = waiting = None
		found = KEY_LINE.fullmatch(line)
		if not found:
			note.problems.append((number, f"cannot read this line of the front matter: {line.strip()}"))
			continue
		key, raw = found[1].strip(), found[2] or ""
		if raw.startswith("#"):
			raw = ""
		if key not in KEYS:
			close = get_close_matches(key.lower(), KEYS, 1)
			note.problems.append((number, f'"{key}" is not a key Specx knows.' + (f" Did you mean {close[0]}?" if close else "")))
			items = {}
			continue
		if key in note.lines:
			note.problems.append((number, f"{key} is already set on line {note.lines[key]}"))
			items = {}
			continue
		note.lines[key] = number
		if not raw:
			waiting = key
			if KEYS[key] is list:
				items = note.values[key] = {}
			continue
		value = read_value(raw)
		if not fits(value, KEYS[key]):
			note.problems.append((number, f"{key} has to be {EXPECTED.get(KEYS[key]) or ' or '.join(KEYS[key])}, not: {raw}"))
			items = {}
		else:
			note.values[key] = dict.fromkeys(value, number) if isinstance(value, list) else value
	no_value(note, waiting)


def no_value(note: Note, key: str | None) -> None:
	"""A key with nothing after it could mean "nothing is allowed" or "no rule", so it means neither."""
	if key:
		note.values.pop(key, None)
		note.problems.append((note.lines[key], f"{key} has no value." + (" Write [] for an empty list." if KEYS[key] is list else "")))
