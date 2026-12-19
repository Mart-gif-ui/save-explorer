# Save Explorer

[Русский](README.md) · **English**

Save Explorer is a desktop editor for game saves built with Python and PySide6.
Search a tree of game variables, compare edits and save a separate copy.
The application interface is in Russian.

![Save Explorer showing the player health field and the corresponding JSON document](docs/save-explorer.png)

## Try a sample save

1. Start the app using the instructions below. Press **Ctrl+O** and open [examples/demo.json](examples/demo.json).
2. Select `player → health`. In **Детали** (Details), click **Изменить значение…** (Edit value).
3. Change `85` to `100`, click **Применить** (Apply) and review the difference.
4. Choose **Файл → Сохранить копию** (File → Save a copy) and pick a new filename.
5. Reopen the copy and check that `health` is `100`. Discard pending edits to the original when prompted to keep the sample unchanged.

> [!WARNING]
> Use only your own trusted saves and follow the rules of the game. Close the game before editing.
> Ren’Py saves can contain pickle data that may execute code. Only install plugins you trust.

## Installation

Use Python 3.11 or later. Clone the repository or extract the archive from **Code → Download ZIP**. Open a terminal in the project directory.

### Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

### Linux and macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python main.py
```

## Supported formats

| Format | What you can do |
| --- | --- |
| Ren’Py | Inspect and edit supported store variables and text JSON metadata. Binary metadata is preserved. Some custom objects may be unsupported. |
| JSON | Edit individual values or an entire document with an object or array at the root. |
| SQLite | Inspect up to 1,000 rows per table with a row ID. Binary cells are read-only. |
| ZIP and 7z | Browse entries, extract individual files and edit nested JSON values. Keep enough memory for decompressed 7z contents. |
| Other binary files | Inspect the header and navigate a read-only hex view. |

## Saving and restoring

- **Ctrl+S** writes to the original. The first `.bak` is retained across saves. If a backup cannot be created, the write stops.
- **Сохранить копию** writes to a separate file and leaves the original open with changes pending.
- **Восстановить из копии** restores the first backup. Verify compatibility in the game using a separate copy. Editing a Ren’Py store invalidates its original signature.
- State exports (`*.state.json`) contain local paths and game data. Review them before sharing. Imports match editable fields by path.

## Development

Each format has a handler in [core/parsers](core/parsers). For a custom format, start with the [plugin template](plugins/template_engine.py.example) and save your implementation as a Python file in `plugins/`. The app imports plugins at startup.

Run the tests from the project directory. On Windows, use `.\.venv\Scripts\python.exe` instead of `python` if the environment is inactive.

```bash
python -m unittest discover -v
python smoke_test.py
```

The tests use temporary data and run the Qt interface offscreen. To check code style, install Ruff separately and run `ruff check .`.
