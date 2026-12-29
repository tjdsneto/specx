# Specx

A picture of a codebase that you and an agent correct until it matches the form you believe is there. Say it "specs".

It draws the packages of a TypeScript project, which one imports which, and the imports that break a rule you set. The packages and the rules come from [notes](#the-notes) the project keeps about itself, and [`specx check`](#the-check) says when the code and a note disagree. It also shows the files, the database tables (Drizzle), the dependencies, and a side-by-side review of local changes, two versions, or a GitHub pull request.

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

The scan writes the project's source code into `index.html`, `graph.json` and `sources.json`. Those files and `specx.local.json` stay out of git.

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
| `only_tests` | A file | `true` when only a test file (`.test.ts` or `.test.tsx`) may import this file |
| `generated` | `specx.md` | Folders of generated files: listed, not opened and not checked |
| `own_images` | `specx.md` | Docker images the project builds itself, which are not dependencies |

**The nearest `may_import` decides for a file:** its own note, then the note of its folder, then the folder above, up to `specx.md`. When none has the key, there is no rule. So an exception is a note beside the one file that needs it, with the reason in its text. `root` in the list means the files outside every package.

**The text is plain markdown.** Its first paragraph is the role the map shows for a package. The panel of a file or a folder shows the whole text, as it was written.

**Specx reads a small part of YAML:** a text, `true` or `false`, a list as `[a, b]` or as one `- item` per line, quotes, and comments. Put quotes around a name that starts with `@`, as YAML asks; Specx also reads it without them. Anything else is reported with its line, and so is a key Specx does not know, because a typo in `may_import` would switch the rule off.

A comment above a class or a function stays in the code. Specx is meant to show it beside the symbol.

## The check

`specx check [folder]` compares a project with its notes. It takes any folder of a git checkout, a worktree too, and checks that whole checkout. Without a folder it takes the current one. It does not read `specx.local.json`.

```
web/src/index.ts:1: imports @my-app/server. web.specx.md:4 allows only @my-app/shared
server.specx.md:3: "may_imports" is not a key Specx knows. Did you mean may_import?
/home/me/my-app: 3 notes, 2 rules, 212 TypeScript files. 2 disagreements.
```

It reports:

- an import that the nearest `may_import` does not allow;
- a file that is not a test and imports a file marked `only_tests`;
- a note whose file or folder is gone, or whose `about` says another path;
- a name in `may_import` that no note declares as a package, and two notes that declare the same one;
- a key it does not know, a key where it means nothing, and front matter it cannot read.

| It ends with | When |
|---|---|
| 0 | Nothing disagrees. The last line says when something was left out |
| 1 | Something disagrees |
| 2 | It could not check: no such folder, not a git checkout, no notes, no `.ts` or `.tsx` file, or a file or folder it could not read |

The map shows the same disagreements, from the same code, and the scan names the files it could not read.

**What it reads:** the `.ts` and `.tsx` files that git tracks or would add. A file git ignores is not checked. A folder called `dist` or `coverage` is checked when git does not ignore it, so ignore build output or list it under `generated`. Installed packages in `node_modules` are not opened, unless git tracks them.

**What it leaves out, and says so:** when something was left out, the last line names it and does not say "Everything agrees".

- Files that end in `.js`, `.jsx`, `.mjs`, `.cjs`, `.mts` or `.cts` are counted, not opened.
- An import it cannot follow is listed, when a rule may be about it: a path with no file behind it, or a name that is not in any `package.json` of the project and does not come with Node, such as the alias `@/components` from `tsconfig.json`. These do not change how the check ends.

```
Not checked, because Specx cannot tell which file or package they mean:
  @/components in web/src/index.ts:2 and 11 more
/home/me/my-app: 3 notes, 2 rules, 212 TypeScript files. No disagreement; 12 imports could not be checked; 2 other source files not opened, because Specx reads only .ts and .tsx (1 .mjs, 1 .js).
```

**How it finds imports:** by their form, without a TypeScript parser. Code inside a text, such as a template that writes a file, is reported when it has the form of an import. An import whose name is put together while the program runs, such as ``import(`./${name}.js`)``, is not seen, and neither is a name given to another function, such as `require.resolve("x")`.

**How it knows a package of the project:** by the name in its note and by the name in its `package.json`. So a folder of the project with the name of an installed package, such as `examples/zod` with a `package.json` called `zod`, makes every import of `zod` count as an import of that folder.

A note whose name does not end in `.specx.md` is an ordinary file.
