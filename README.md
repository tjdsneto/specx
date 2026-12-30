# Specx

A picture of a codebase that you and an agent correct until it matches the form you believe is there. Say it "specs".

It draws the packages of a TypeScript or JavaScript project, which one imports which, and the imports that break a rule you set. The packages and the rules come from [notes](#the-notes) the project keeps about itself, and [`specx check`](#the-check) says how the code stands against each rule. Specx has no rule of its own: a project that writes none has none. It also shows the files, the database tables (Drizzle), the dependencies, and a side-by-side review of local changes, two versions, or a GitHub pull request.

Early and made for one person's use. It needs Python 3 and git (tested with Python 3.15, on macOS); the pull request review also needs `gh`.

## Run it

```bash
cp specx.example.json specx.local.json   # then point it at your project
./specx scan                             # reads the project and writes the map
./specx serve 8791                       # http://127.0.0.1:8791/
./specx check ~/projects/my-app          # compares a project with its notes; needs no settings
python3 -m unittest                      # the tests
```

Specx never edits the project it draws. Reviewing a pull request may fetch its commits into that project's git. The server answers only on your machine. `python3 scan.py` and `python3 serve.py [port]` do the same as `scan` and `serve`.

`specx.local.json` says what to draw:

| Key | What it is |
|---|---|
| `id`, `name` | What the page calls the project. The places of the cards are saved under the `id` |
| `repo` | The project's folder |
| `private` | When `true`, a test fails if a file in this repository names the project, its packages or their roles |
| `packages` | Each package's folder (`path`), `name`, `role`, the packages it `may_import`, and where its card starts (`at`) |
| `root` | The same, for files outside every package |
| `generated` | Folders of generated files: listed, not opened |
| `own_images` | Docker images the project builds itself, which are not dependencies |
| `test_only` | Exports that only a test file may import |

A package without `may_import` has no rule. An empty list means it may import nothing in the workspace.

When the project's notes declare packages, Specx takes the packages, roles and rules from the notes only, and `generated` and `own_images` from the root note. Then this file needs only `id`, `name`, `repo`, `private`, and the `name` and `at` of each card you want to place.

The scan writes the project's source code into `index.html`, `graph.json` and `sources.json`, and how each rule stands into [`check.json`](#the-result-in-a-file). Those files and `specx.local.json` stay out of git.

## The notes

Each project keeps its own notes, in its own repository. A note sits beside the thing it describes and takes that thing's name plus `.specx.md`. It is markdown with front matter.

| What it describes | The note |
|---|---|
| The file `shared/src/clock.ts` | `shared/src/clock.ts.specx.md` |
| The folder `server` | `server.specx.md`, beside the folder |
| The folder `server/src` | `server/src.specx.md` |
| The whole repository | `specx.md` at the root |

```md
---
about: web
package: "@my-app/web"
may_import: ["@my-app/shared"]
---
The screens. They talk to the API over HTTP, so they never import the server.
```

Every key is optional:

| Key | Where | What it says |
|---|---|---|
| `about` | Any note | The path the note describes. It must match where the note sits, so a note that was moved or copied shows up |
| `package` | A folder | The name other packages import this folder by. It becomes a card on the map |
| `may_import` | Any note | The packages the files here may import. An empty list allows no other package |
| `may_import_types` | Beside `may_import` | The packages the files here may import for their types only |
| `known` | Beside `may_import` | The files that break that rule today |
| `only_tests` | A file | `true` when only a test file may import this file. A test has `.test.` or `.spec.` before the ending of its name, such as `clock.test.ts` |
| `circles` | `specx.md` | `warn` or `fail`: what to do about files that import each other in a circle. Without it, Specx does not look for circles |
| `generated` | `specx.md` | Folders of generated files: listed, not opened and not checked |
| `own_images` | `specx.md` | Docker images the project builds itself, which are not dependencies |

**The nearest `may_import` decides for a file:** its own note, then the note of its folder, then the folder above, up to `specx.md`. When none has the key, there is no rule. So an exception is a note beside the one file that needs it, with the reason in its text. `root` in the list means the files outside every package.

**Types only:** an import may name a package of `may_import_types` when its statement starts with `import type` or `export type`. `import { type Port }` is not enough, because with some settings of TypeScript the package is still loaded. A package goes on one of the two lists, not on both.

**A rule that the code does not keep yet:** put the files that break it today under `known`, by their path from the root. The check still says each one, and it fails only when another file breaks the rule. The list can only get shorter: a file that no longer breaks the rule fails the check until you take it off, and so does one that is gone or that a nearer note decides for. It holds for the `may_import` and `may_import_types` of the same note, not for `only_tests` or `circles`.

```md
---
about: web
package: "@my-app/web"
may_import: ["@my-app/shared"]
may_import_types: ["@my-app/server"]
known:
  - web/src/old.ts
---
```

**A part of a package can have rules of its own.** Write a note beside its folder with `package:` and a name, such as `web/src/jobs.specx.md` with `package: "@my-app/jobs"`. From then on that folder is another package: its `may_import` decides for it, and the rest of `web` needs its name on the list to import it.

**The text is plain markdown.** Its first paragraph is the role the map shows for a package. The panel of a file or a folder shows the whole text, as it was written.

**Specx reads a small part of YAML:** a text, `true` or `false`, a list as `[a, b]` or as one `- item` per line, quotes, and comments. Put quotes around a name that starts with `@`, as YAML asks; Specx also reads it without them. Anything else is reported with its line, and so is a key Specx does not know, because a typo in `may_import` would switch the rule off.

A comment above a class or a function stays in the code. Specx is meant to show it beside the symbol.

## The check

`specx check [folder]` compares a project with its notes. It takes any folder of a git checkout, a worktree too, and checks that whole checkout. Without a folder it takes the current one. It does not read `specx.local.json`.

```
web/src/old.ts:3: known: imports @my-app/server. web.specx.md:5 allows only its types: write "import type"
shared/src/clock.ts:1: warning: is in a circle of imports: shared/src/clock.ts -> shared/src/time.ts -> shared/src/clock.ts (specx.md:2)
server.specx.md:3: "may_imports" is not a key Specx knows. Did you mean may_import?
web/src/index.ts:1: imports @my-app/server. web.specx.md:5 allows only its types: write "import type"
/home/me/my-app: 4 notes, 3 rules, 212 source files. 2 disagreements; 1 import known to break a rule; 1 warning.
```

It reports:

- an import that the nearest `may_import` does not allow, and one that needs more than the types of a package on `may_import_types`;
- a file that is not a test and imports a file marked `only_tests`;
- files that import each other in a circle, when `circles` asks for it;
- a note whose file or folder is gone, or whose `about` says another path;
- a name in `may_import` or `may_import_types` that no note declares as a package, and two notes that declare the same one;
- a file in `known` that has no reason to be there;
- a key it does not know, a key where it means nothing, and front matter it cannot read.

| It ends with | When |
|---|---|
| 0 | Nothing disagrees. Known files and warnings do not change that. The last line says when there are any, and when something was left out |
| 1 | Something disagrees |
| 2 | It could not check: no such folder, not a git checkout, no notes, no TypeScript or JavaScript file, or a file or folder it could not read |

The map shows the same imports that break a rule, from the same code, the known ones too. The scan names the files it could not read.

**What it reads:** the TypeScript and JavaScript files that git tracks or would add: `.ts`, `.tsx`, `.mts`, `.cts`, `.js`, `.jsx`, `.mjs` and `.cjs`. A file git ignores is not checked. A folder called `dist` or `coverage` is checked when git does not ignore it, so ignore build output or list it under `generated`. Installed packages in `node_modules` are not opened, unless git tracks them. The map also opens the TypeScript that git ignores, but not the JavaScript, which is mostly built or downloaded.

**What it leaves out, and says so:** when something was left out, the last line names it and does not say "Everything agrees".

- Source files in another language, such as `.py` or `.vue`, are counted, not opened.
- An import it cannot follow is listed, when a rule may be about it: a path with no file behind it, or a name that is not in any `package.json` of the project and does not come with Node, such as the alias `@/components` from `tsconfig.json`. These do not change how the check ends.

```
Not checked, because Specx cannot tell which file or package they mean:
  @/components in web/src/index.ts:2 and 11 more
/home/me/my-app: 3 notes, 2 rules, 212 source files. No disagreement; 12 imports could not be checked; 5 other source files not opened, because Specx reads only TypeScript and JavaScript (4 .py, 1 .vue).
```

**What it leaves out, and does not say:** a script whose name has no ending, such as `bin/deploy`, what styles, HTML and data files load, and the files of another git repository inside this one. They are not counted.

**How it finds imports:** by their form, without a TypeScript parser. Code inside a text, such as a template that writes a file, is reported when it has the form of an import. An import whose name is put together while the program runs, such as ``import(`./${name}.js`)``, is not seen, and neither is a name given to another function, such as `require.resolve("x")`. The type `import("x").Port` looks like an import that runs later, so `may_import_types` does not allow it.

**How it finds circles:** by the imports that run when a file loads. That leaves out `import type`, `import()`, a `require()` inside a function, and every import in a `.d.ts` file. `import { type A }` counts. Files that can all reach each other are one line, with the shortest circle among them. When there are more files than that circle has, the line says how many, because another circle may show after you open this one.

**How it knows a package of the project:** by the name in its note and by the name in its `package.json`. So a folder of the project with the name of an installed package, such as `examples/zod` with a `package.json` called `zod`, makes every import of `zod` count as an import of that folder.

A note whose name does not end in `.specx.md` is an ordinary file.

## The result in a file

`specx check [folder] --json FILE` also writes how each rule stands to a file that any tool can read. It prints and ends the same as without it. With `-` for the file it prints only the JSON.

`specx scan` writes the same file as `check.json`, beside the map. The Rules page reads that file each time it opens. So to see a new check there without a new scan, run this in the folder of Specx:

```bash
./specx check ~/projects/my-app --json check.json
```

An example, with one of its three rules:

```json
{
	"specx": 1,
	"project": "my-app",
	"commit": "1e5adb0",
	"changed": true,
	"checked_at": "2026-12-30T15:00:00Z",
	"ends_with": 1,
	"rules": [
		{
			"id": "web.specx.md#may_import",
			"about": "web",
			"kind": "may_import",
			"says": "may import only @my-app/shared, and types from @my-app/server",
			"note": "web.specx.md",
			"line": 4,
			"by": "specx",
			"state": "broken",
			"files": 40,
			"broken": [{ "file": "web/src/index.ts", "line": 1, "why": "imports @my-app/server. web.specx.md:5 allows only its types: write \"import type\"" }],
			"known": [{ "file": "web/src/old.ts", "line": 3, "why": "imports @my-app/server. web.specx.md:5 allows only its types: write \"import type\"" }],
			"warnings": [],
			"not_followed": 12
		}
	],
	"problems": [{ "file": "server.specx.md", "line": 3, "why": "\"may_imports\" is not a key Specx knows. Did you mean may_import?" }],
	"left_out": {
		"unread": [],
		"not_followed": [{ "name": "@/components", "file": "web/src/index.ts", "line": 2, "times": 12 }],
		"not_opened": { ".py": 4 }
	},
	"counts": { "notes": 4, "rules": 3, "files": 212 }
}
```

| In the file | What it is |
|---|---|
| `specx` | The version of this format |
| `commit`, `changed` | The commit that was checked, and whether the folder has changes that are not in it. `null` when git cannot say |
| `ends_with` | How the check ends: 0, 1 or 2 |
| `could_not_check` | Why the check could not be made. It is there only then, and the lists are empty |
| `rules` | One row for each rule the project wrote. `kind` is `may_import`, `only_tests` or `circles` |
| `state` | `broken`: something new breaks the rule. `known`: only listed files break it. `warns`: there are only warnings. `holds`: nothing that was looked at breaks it |
| `files` | How many files that were read the rule is about. With 0, nobody looked at it |
| `not_followed` in a rule | How many imports the rule may be about and Specx could not follow |
| `problems` | What is wrong in the notes themselves. A note whose file or folder is gone is here and has no row in `rules` |
| `left_out` | What was not looked at: files that could not be read, imports that could not be followed, and source files in other languages |

For a project whose notes declare no package, the scan has the rules of `specx.local.json` here too.
