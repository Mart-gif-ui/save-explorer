"""Проверка ядра и интерфейса без показа окон."""
import json
import os
import pickle
import shutil
import sqlite3
import sys
import tempfile
import zipfile

sys.stdout.reconfigure(encoding="utf-8")

from core.parsers.renpy import RenPyEngine
from core.plugins import PluginManager
from core.utils import diff_lines, safe_unpickle

TMP = tempfile.mkdtemp(prefix="sev_test_")
mgr = PluginManager()
mgr.load()


def _renpy_ctor(module, name):
    return {"module": module, "name": name, "state": None}


class _RenpyThing:
    def __reduce__(self):
        return (_renpy_ctor, ("renpy.game", "PickleSafe"))


def ok(name, cond):
    print(("  PASS " if cond else "  FAIL ") + name)
    return cond


results = []


def check(name, cond):
    results.append((name, bool(cond)))


# ---------------------------------------------------------------- Ren'Py
def test_renpy():
    print("== Ren'Py ==")
    p = os.path.join(TMP, "1-1.save")
    store = {"store.money": 100, "store.name": "Anna", "store.flags": {"saw_cat": True, "hits": 5}}
    obj = (store, {"rollback": None})
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("log", pickle.dumps(obj, protocol=2))
        z.writestr("json", json.dumps({"_save_name": "Глава 1", "_version": "1.0"}))
        z.writestr("renpy_version", "8.2.4")
        z.writestr("screenshot.png", b"PNGDATA")
        z.writestr("signatures", "signature AAAA BBBB\n")

    cls = mgr.detect(p)
    check("detect -> renpy", cls.engine_name == "renpy")

    engine = mgr.make(cls)
    data = engine.open(p, allow_code=False)
    check("open ok", data.engine == "renpy")
    nodes = [n.key for n in data.root.find(lambda n: n.key == "Переменные стора").children]
    check("store keys", set(nodes) == {"money", "name", "flags"})
    money = data.root.find(lambda n: n.key == "money")
    check("money==100", money.value == 100)

    applied = engine.apply_edit(data, money, 250)
    check("apply_edit money", applied and money.value == 250)
    check("dirty set", data.dirty is True)

    out = os.path.join(TMP, "1-1_edited.save")
    engine.save(data, out)
    check("save written", os.path.exists(out))
    check("bak created", os.path.exists(p + ".bak"))
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        check("entries preserved", "screenshot.png" in names and "json" in names)
        got = pickle.loads(z.read("log"))
        check("re-pickled store", got[0]["store.money"] == 250)
        check("nesting preserved", got[0]["store.flags"]["saw_cat"] is True)
        check("json preserved", json.loads(z.read("json"))["_save_name"] == "Глава 1")
        check("signatures cleared", z.read("signatures") == b"")

    # --- "мягкий" (lenient) unpickle: объекты движка заменяются состоянием ---
    p3 = os.path.join(TMP, "1-2.save")
    obj3 = ({"store.money": 777, "store.hero": {"hp": 50}}, {"sys": _RenpyThing()})
    with zipfile.ZipFile(p3, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("log", pickle.dumps(obj3, protocol=2))
        z.writestr("json", json.dumps({"_save_name": "Лент"}))
        z.writestr("renpy_version", "8.2.4")
    data3 = RenPyEngine().open(p3, allow_code=False)
    check("lenient открыл без renpy", data3.metadata.get("lenient") is True)
    money3 = data3.root.find(lambda n: n.key == "money")
    check("lenient money==777", money3 is not None and money3.value == 777)
    check("lenient листья редактируются", money3.meta.get("editable") is True)
    engine3 = mgr.make(mgr.detect(p3))
    applied = engine3.apply_edit(data3, money3, 999)
    check("lenient правка применилась", applied and money3.value == 999)
    out3 = os.path.join(TMP, "1-2_edited.save")
    engine3.save(data3, out3)
    check("lenient save пересобрал log", os.path.exists(out3))
    with zipfile.ZipFile(out3) as z:
        raw_log = z.read("log")
        check("log воспроизводит GLOBAL-имена",
              b"store.hero" in raw_log and b"_renpy_ctor" in raw_log and b"store.money" in raw_log)
        data3b = RenPyEngine().open(out3, allow_code=False)
        money3b = data3b.root.find(lambda n: n.key == "money")
        check("пересохранённое money==999",
              money3b is not None and money3b.value == 999)
        herohp = data3b.root.find(lambda n: n.key == "hp" and n.value == 50)
        hero3 = data3b.root.find(lambda n: n.key == "hero")
        check("пересохранённый hero сохранён",
              hero3 is not None and hero3.node_type == "dir"
              and herohp is not None and herohp.node_type == "value")

    # --- UTF-16-обёртка валидного ZIP: распаковка в памяти ---
    with open(p, "rb") as fh:
        raw = fh.read()
    wrapped = "".join(chr(b) for b in raw).encode("utf-16-be")
    p4 = os.path.join(TMP, "1-3_wrapped.save")
    with open(p4, "wb") as fh:
        fh.write(b"\xfe\xff" + wrapped)  # BOM FE FF (big-endian) + пары «байт-00»
    check("detect utf16-wrap -> renpy", mgr.detect(p4).engine_name == "renpy")
    data4 = RenPyEngine().open(p4, allow_code=False)
    check("utf16 открыт", data4.metadata.get("utf16_wrap") is True)
    out4 = os.path.join(TMP, "1-3_plain.save")
    RenPyEngine().save(data4, out4)
    check("utf16 сохранён обычным zip", zipfile.is_zipfile(out4))
    check("utf16 флаг сброшен", data4.metadata.get("utf16_wrap") is False)


# ---------------------------------------------------------------- ZIP
def test_zip():
    print("== Zip ==")
    p = os.path.join(TMP, "save.zip")
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Save.gd/json_data.json", json.dumps({"hp": 80, "items": ["sword"]}))
        z.writestr("Save.gd/notes.txt", "Привет мир\nвторая строка")
        z.writestr("level.bin", b"\x00\x01\x02PK\x03\x04test")

    cls = mgr.detect(p)
    check("detect -> zip", cls.engine_name == "zip")
    engine = mgr.make(cls)
    data = engine.open(p)
    root = data.root
    check("tree top dirs", {c.key for c in root.children} == {"Save.gd", "level.bin"})
    json_file = root.find(lambda n: n.key == "json_data.json")
    check("json file found", json_file is not None and json_file.meta.get("is_json"))
    hp = json_file.children[0]
    check("hp==80", hp.value == 80)
    applied = engine.apply_edit(data, hp, 500)
    check("apply json edit", applied)
    items_node = next(c for c in json_file.children if c.key == "items")
    item0 = items_node.children[0]
    engine.apply_edit(data, item0, "axe")
    check("nested edit applied", item0.value == "axe")
    out = os.path.join(TMP, "save_edit.zip")
    engine.save(data, out)
    with zipfile.ZipFile(out) as z:
        got = json.loads(z.read("Save.gd/json_data.json").decode("utf-8"))
        check("saved hp==500", got["hp"] == 500)
        check("saved nested items[0]=='axe'", got["items"] == ["axe"])
        check("txt untouched", z.read("Save.gd/notes.txt").decode("utf-8").startswith("Привет"))
        check("bin untouched", z.read("level.bin") == b"\x00\x01\x02PK\x03\x04test")


# ---------------------------------------------------------------- JSON
def test_json():
    print("== JSON ==")
    p = os.path.join(TMP, "state.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"player": {"xp": 12, "name": "Вася"}, "items": [1, 2, 3]}, f)
    cls = mgr.detect(p)
    check("detect -> json", cls.engine_name == "json")
    engine = mgr.make(cls)
    data = engine.open(p)
    xp = data.root.find(lambda n: n.key == "xp")
    check("xp==12", xp.value == 12)
    engine.apply_edit(data, xp, 999)
    out = os.path.join(TMP, "state_copy.json")
    engine.save(data, out)
    with open(out, encoding="utf-8") as f:
        check("saved xp==999", json.load(f)["player"]["xp"] == 999)


# ---------------------------------------------------------------- SQLite
def test_sqlite():
    print("== SQLite ==")
    p = os.path.join(TMP, "game.db")
    conn = sqlite3.connect(p)
    conn.execute("CREATE TABLE players (id INTEGER PRIMARY KEY, name TEXT, level INT)")
    conn.execute("INSERT INTO players VALUES (1, 'Герой', 3)")
    conn.commit()
    conn.close()

    cls = mgr.detect(p)
    check("detect -> sqlite", cls.engine_name == "sqlite")
    engine = mgr.make(cls)
    data = engine.open(p)
    table = data.root.find(lambda n: n.node_type == "table")
    check("table found", table is not None and table.key == "players")
    level = table.children[0].children[0]  # первая строка, колонка id
    check("row cell exists", level.node_type == "cell")
    engine.apply_edit(data, level, 12345)
    engine.save(data, p)
    conn = sqlite3.connect(p)
    idval = conn.execute("SELECT id FROM players WHERE id = 12345 AND level = 3").fetchone()
    conn.close()
    check("cell saved", idval is not None)


# ---------------------------------------------------------------- Binary
def test_binary():
    print("== Binary ==")
    p = os.path.join(TMP, "raw.dat")
    with open(p, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n\x00\x01\x02" + b"\x00" * 32)
    cls = mgr.detect(p)
    engine = mgr.make(cls)
    data = engine.open(p)
    check("binary raw loaded", data.raw is not None and data.raw[:4] == b"\x89PNG")
    check("binary magic", data.metadata["magic"].hex().startswith("89504e47"))
    check("describe has hint text", any("формат не определён" in l for l in engine.describe_detected(data)))


# ---------------------------------------------------------------- utils
def test_utils():
    print("== utils ==")
    a = ["x=1", "y=2", "z=3"]
    b = ["x=1", "z=9"]
    res = diff_lines(a, b)
    check("diff marks remove", any(k == "-" for t, k in res))
    check("diff marks add", any(k == "+" for t, k in res))
    roundtrip = {"a": [1, 2, {"б": True}], "n": None, "b": b"bytes"}
    from core.utils import to_jsonable

    check("jsonable", to_jsonable(roundtrip)["a"][2]["б"] is True)
    check("safe unpickle dict", safe_unpickle(pickle.dumps({"a": 1})) == {"a": 1})


# ---------------------------------------------------------------- main window (offscreen)
def test_gui():
    print("== GUI (offscreen) ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    from ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    from ui.theme import apply_dark_theme

    apply_dark_theme(app)
    win = MainWindow()
    win.show()
    check("window shown", win.isVisible())

    pj = os.path.join(TMP, "state.json")
    cls = mgr.detect(pj)
    engine = mgr.make(cls)
    data = engine.open(pj)
    win._set_data(data, engine)
    check("tree model root set", win.model.root_node() is data.root)
    check("save action enabled", win.act_save.isEnabled())
    check("detail labels filled", win.detail_key.text() != "—")
    idx = win.model.index(0, 0)
    win.tree.setCurrentIndex(idx)
    win._on_selection(idx, None)
    check("directory not editable", not win.btn_edit.isEnabled())
    leaf = data.root.find(lambda n: n.key == "xp")
    win.tree.setCurrentIndex(win.model.index_from_node(leaf))
    check("JSON value editable", win.btn_edit.isEnabled())

    # бинарный в окне (hex-вкладка)
    pb = os.path.join(TMP, "raw.dat")
    cls2 = mgr.detect(pb)
    data2 = mgr.make(cls2).open(pb)
    win._set_data(data2, mgr.make(cls2))
    check("hex data set", win.hex_view.data_size() > 0)
    win.hex_view.goto(2)
    check("hex goto", win.hex_view._sel_end == 2 or win.hex_info.text() != "")
    closed = win.close()
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()
    check("close ok", closed)


# ----------------------------------------------------------------
test_utils()
test_renpy()
test_zip()
test_json()
test_sqlite()
test_binary()
test_gui()

fails = [n for n, c in results if not c]
print()
print(f"Итого: {len(results)} проверок, провалено: {len(fails)}")
if fails:
    print("FAILED:", "; ".join(fails))
    sys.exit(1)
print("ALL OK")
shutil.rmtree(TMP, ignore_errors=True)
