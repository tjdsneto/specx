# Specx

A picture of a codebase that you and an agent correct until it matches the form you believe is there. Say it "specs".

It draws the packages of a TypeScript project, which one imports which, and the imports that break a rule you set. It also shows the files, the database tables (Drizzle), the dependencies, and a side-by-side review of local changes, two versions, or a GitHub pull request.

Early and made for one person's use. It needs Python 3 and git (tested with Python 3.15, on macOS); the pull request review also needs `gh`.

## Run it

```bash
cp specx.example.json specx.local.json   # then point it at your project
python3 scan.py                          # reads the project and writes the map
python3 serve.py 8791                    # http://127.0.0.1:8791/
python3 -m unittest                      # the tests
```

Specx never edits the project it draws. Reviewing a pull request may fetch its commits into that project's git. The server answers only on your machine.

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

The scan writes the project's source code into `index.html`, `graph.json` and `sources.json`. Those files and `specx.local.json` stay out of git.

## The notes

This is the plan. Nothing reads or writes the notes yet.

Each project keeps its own notes, in its own repository. A note sits beside the thing it describes and takes that thing's name plus `.specx.md`. It is markdown with front matter.

| What it describes | The note |
|---|---|
| The file `shared/src/clock.ts` | `shared/src/clock.ts.specx.md` |
| The folder `server` | `server.specx.md`, beside the folder |
| The folder `server/src` | `server/src.specx.md` |
| The whole repository | `specx.md` at the root |

```md
---
about: shared/src/clock.ts
---
The only place that reads the time. Tests pass a fixed one.
```

A comment above a class or a function stays in the code. Specx is meant to show it beside the symbol.
