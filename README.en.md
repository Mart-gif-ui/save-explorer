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
| GTA VI (ASAV) | Inspect and edit existing JSAV values, export an edited version, back up and restore slots. |
| Other binary files | Inspect the header and navigate a read-only hex view. |

## Saving and restoring

- **Ctrl+S** writes to the original except for GTA VI, which always exports a new file. The first `.bak` is retained across saves. If a backup cannot be created, the write stops.
- **Сохранить копию** writes to a separate file and leaves the original open with changes pending.
- **Восстановить из копии** restores the first backup. Verify compatibility in the game using a separate copy. Editing a Ren’Py store invalidates its original signature.
- State exports (`*.state.json`) contain local paths and game data. Review them before sharing. Imports match editable fields by path.

## GTA VI slots

Open **Файл → Слоты GTA VI…** (Ctrl+Shift+G). On Windows the dialog checks the
standard Vodka Launcher GTA VI save directory. Choose a different `saves` or
`SARC…` folder with **Выбрать папку…**. Press F5 to refresh. Double-click a row
to inspect its metadata and verified JSAV tree. You can also open a standalone
`0` file. ASAV editing requires a local format key (64 hex characters) in `gta_vi.key`
beside `main.py` or the `GTA_VI_KEY` environment variable. No key is bundled.
Without it you can still inspect headers, back up slots and restore them.
Use the section selector above the tree to edit verified
wallets, bank accounts, existing ammunition and consumables, attributes and
experimental statistics. Mission records are read-only.
**Отменить правку** undoes a change together with its linked fields.
See the [Russian guide and technical field map](docs/gta-vi-guide.ru.md).
Edit permitted scalar values in the advanced tree. Search by name, hash or type
`value:123` to find leaves whose value is exactly 123. Duplicate JSON keys
are preserved and numbered for display.

Ctrl+S exports a new edited ZIP containing the selected version (or a new raw
ASAV for standalone files). For a complete Xbox-style slot, both files `0`
and `1` are rebuilt and checked; `blobs` and `manifest` are copied unchanged.
Export does not modify the source. Restore replaces all versions after backing
them up, so choose the intended slot version before exporting.

Close the game, select a slot and choose **Создать ZIP-копию…**. Pick a new ZIP
name outside the save directory. The backup includes all versions and companion
files in that slot, excluding other slots, profiles and settings. The selected
version requires `0`, `1`, `blobs` and `manifest`. Every archived file is checked
against the source. Keep backups private.

Close the game and launcher, open the target slot in the tree and choose
**Файл → Восстановить слот из ZIP…**. Select your backup outside the saves
directory and check the title and date. Confirmation backs up the current slot
to a new `-before-` ZIP beside the selected archive before replacing **all
versions of the slot**. Select that ZIP to undo the restore.

Both slots must be complete and match in archive path and platform. Restore
supports up to 256 versions and 64 MiB of data, with only the four files above
per version. ZIP and header checks cannot guarantee in-game compatibility.
Supported editing format: story ASAV v1/v2, mode 3, flags 0x180, JSAV v3.
Unverified/unsupported inputs remain read-only. Field meaning is often unresolved. Linked money/inventory rows are edited via
the checked quick fields; actual mission advancement and item creation are not supported.
File-level verification does not establish in-game compatibility.
No game files are bundled. Format references: [alfizari](https://github.com/alfizari/GTA-6-Save-decrypt),
[Noamb15](https://github.com/Noamb15/gta6-save-to-anything),
[TJohn00](https://github.com/TJohn00/ps5-to-larp-saves).

## Development

Each format has a handler in [core/parsers](core/parsers). For a custom format, start with the [plugin template](plugins/template_engine.py.example) and save your implementation as a Python file in `plugins/`. The app imports plugins at startup.

Run the tests from the project directory. On Windows, use `.\.venv\Scripts\python.exe` instead of `python` if the environment is inactive.

```bash
python -m unittest discover -v
python smoke_test.py
```

The tests use temporary data and run the Qt interface offscreen. To check code style, install Ruff separately and run `ruff check .`.
