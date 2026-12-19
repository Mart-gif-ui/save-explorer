"""Regression tests for Ren'Py object recipes and repeated saves."""
import datetime
import io
import pickle
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from core.parsers.renpy import RenPyEngine
from core.utils import pickle_dump_lenient, pickle_load_lenient


class GameDict(dict):
    pass


class GameObject:
    def callback(self):
        return self.hp


class GameTimezone(datetime.tzinfo):
    def utcoffset(self, dt):
        return datetime.timedelta(hours=3)

    def dst(self, dt):
        return datetime.timedelta(0)


def zero_factory():
    return "factory-result"


class ZeroRecipe:
    def __reduce__(self):
        return zero_factory, ()


class ConstructorArgs:
    def __new__(cls, value, *, label="default"):
        obj = object.__new__(cls)
        obj.value = value
        obj.label = label
        return obj

    def __getnewargs_ex__(self):
        return (self.value,), {"label": self.label}


ORIGINALS = {"GameDict": GameDict, "GameObject": GameObject}


class GameUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        if module == __name__ and name in ORIGINALS:
            return ORIGINALS[name]
        return super().find_class(module, name)


class RegressionTests(unittest.TestCase):
    def test_datetime_with_external_timezone(self):
        original = datetime.datetime(2026, 9, 27, 12, 30, tzinfo=GameTimezone())
        for protocol in (2, 4, 5):
            with self.subTest(protocol=protocol):
                loaded = pickle_load_lenient(pickle.dumps(original, protocol=protocol))
                restored = pickle.loads(pickle_dump_lenient(loaded))
                self.assertEqual(restored, original)
                self.assertIs(type(restored.tzinfo), GameTimezone)
                self.assertIs(datetime.datetime, type(original))

    def test_zero_argument_reduce_stays_reduce(self):
        loaded = pickle_load_lenient(pickle.dumps(ZeroRecipe()))
        self.assertEqual(loaded.shim_kind(), "call")
        self.assertEqual(pickle.loads(pickle_dump_lenient(loaded)), "factory-result")

    def test_constructor_arguments_survive(self):
        original = ConstructorArgs(42, label="test")
        loaded = pickle_load_lenient(pickle.dumps(original, protocol=4))
        restored = pickle.loads(pickle_dump_lenient(loaded))
        self.assertEqual((restored.value, restored.label), (42, "test"))

    def test_unknown_module_is_not_installed(self):
        module = "save_explorer_missing_game_module"
        loaded = pickle_load_lenient(
            bytes([128, 2]) + b"c" + module.encode() + b"\nThing\n)" + bytes([129]) + b".")
        self.assertNotIn(module, sys.modules)
        reopened = pickle_load_lenient(pickle_dump_lenient(loaded))
        self.assertEqual(type(reopened)._pickle_global, (module, "Thing"))

    def test_edit_nested_tuple(self):
        from core.utils import set_by_ref
        root = {"value": ((1, 2), 3)}
        set_by_ref(root, ("value", 0, 1), 9)
        self.assertEqual(root, {"value": ((1, 9), 3)})

    def test_integer_keys_and_bound_method(self):
        obj = ORIGINALS["GameObject"]()
        obj.hp = 10
        mapping = ORIGINALS["GameDict"]({0: "zero", 42: "answer", -1: "negative"})
        raw = pickle.dumps((mapping, obj, obj.callback), protocol=4)
        loaded = pickle_load_lenient(raw)
        self.assertEqual(loaded[0][42], "answer")
        loaded[0][42] = "edited"
        loaded[1]["hp"] = 20
        restored = GameUnpickler(io.BytesIO(pickle_dump_lenient(loaded))).load()
        self.assertEqual(dict(restored[0]), {0: "zero", 42: "edited", -1: "negative"})
        self.assertEqual(restored[1].hp, 20)
        self.assertIs(restored[2].__self__, restored[1])
        self.assertEqual(restored[2](), 20)

    def test_repeated_save_keeps_edit_and_cleared_signature(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.save"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("log", pickle.dumps(({"store.money": 10}, None)))
                archive.writestr("json", "{}")
                archive.writestr("signatures", "old-signature")
            engine = RenPyEngine()
            data = engine.open(str(source))
            node = data.root.find(lambda n: n.key == "money")
            self.assertTrue(engine.apply_edit(data, node, 20))
            first = str(Path(directory) / "first.save")
            second = str(Path(directory) / "second.save")
            engine.save(data, first)
            engine.save(data, second)
            self.assertEqual(engine.open(second).metadata["root_obj"]["store.money"], 20)
            with zipfile.ZipFile(second) as archive:
                self.assertEqual(archive.read("signatures"), b"")


if __name__ == "__main__":
    unittest.main()
