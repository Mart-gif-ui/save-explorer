"""Semantic views of the observed JSAV layout, with checked scalar-only transactions.

Technical identifiers/capacities: NotHGM/gta6-hash-database, Save Garage
(engine/money.py, savedit.py, consumables.py, player.py, missions.py).
Independent implementation; no structural insertion or deletion of inventory rows.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from core.parsers.gta_vi_codec import Document, Token, joaat


def h(name: str) -> int:
    return joaat(name.encode("ascii"))


@lru_cache(maxsize=1)
def names():
    try:
        return json.loads(
            (Path(__file__).resolve().parents[2] / "data/gta_vi_names.json").read_text(encoding="utf-8")
        )["maps"]
    except (OSError, ValueError, KeyError):
        return {}


ALIASES = {
    "d3f59a5e": "Inventory",
    "0635cbd9": "Statistics",
    "fc8f2620": "MainItems",
    "1085013f": "CharacterItems",
    "789bdd41": "Inventories",
    "3e226822": "InventoryId",
    "b4bfeab1": "Guids",
    "c5730137": "ParentGuidIndices",
    "be8e255c": "ItemIds",
    "12ae4287": "SlotIds",
    "e3fead7a": "Quantities",
    "63b44f39": "EquippedFlags",
    "d558e4da": "ParentGuids",
    "abb1e011": "Items",
    "50983a95": "UniqueBaseIds",
    "592f1d24": "UniqueItemIds",
    "e93457ea": "UniqueScopes",
    "92f37a48": "BaseIds",
    "4d20ff5b": "ItemIds",
    "46be9d78": "Scopes",
    "450ce2f0": "DataValues",
    "97232209": "UInt64Data",
    "1e1e8a08": "CheckingLedger",
    "f4a14422": "SavingsLedger",
    "9d8e7980": "EntryId",
    "a662d8be": "Delta",
    "818f6f6d": "Balance",
    "dad204f6": "AttributeSet",
    "749dbb9e": "Attributes",
    "ab1347a3": "Relationship",
    "177caa16": "CriminalProfile",
    "7ed0c5af": "CompletionRecords",
    "ea0ddfb4": "ContentId",
    "56a4ee91": "CompletionType",
}


def key_label(key: str) -> str:
    if not key.startswith("$0x"):
        return key
    code = key[3:].lower()
    if code in ALIASES:
        return f"{ALIASES[code]} · {key}"
    found = names().get("keys", {}).get(code) or names().get("sections", {}).get(code)
    if found:
        return f"{found[0]}{' [?]' if found[1] != 'confirmed' else ''} · {key}"
    return key


def name_for(category, number):
    number = number & 0xFFFFFFFF
    return names().get(category, {}).get(f"{number:08x}", f"0x{number:08x}")


class LayoutError(ValueError):
    pass


def require(ok, message="Нет ожидаемой структуры JSAV."):
    if not ok:
        raise LayoutError(message)


def member(token: Token, key: str) -> Token:
    hits = [v for k, v in token.children if k == key]
    require(len(hits) == 1, f"Отсутствующее или неоднозначное поле {key}.")
    return hits[0]


def get(token, key):
    return member(token, "$0x" + key)


def array(token):
    if token.kind == "object":
        hits = [v for k, v in token.children if k == "$data"]
        if not hits and len(token.children) == 1 and token.children[0][0] == "$content":
            return []
        token = member(token, "$data")
    require(token.kind == "array")
    return [v for _, v in token.children]


def leaves(token):
    if token.kind == "scalar":
        yield token.start
    else:
        for _, child in token.children:
            yield from leaves(child)


def integer(token):
    require(token.kind == "scalar" and type(token.value) is int)
    return token.value


def unsigned(token):
    return integer(token) & 0xFFFFFFFF


def hash_string(token):
    val = member(token, "$data").value
    require(isinstance(val, str) and val.startswith("0x") and len(val) == 10)
    return int(val, 16)


def sections(doc):
    output = {}
    for _, group in doc.root.children:
        for _, block in group.children:
            if not block.children:
                continue
            inner = block.children[0][1]
            if inner.children:
                key, value = inner.children[0]
                if key in output:
                    output[key] = None  # ambiguous: never use for semantic editing
                else:
                    output[key] = value
    return {key[3:]: value for key, value in output.items() if key.startswith("$0x") and value is not None}


OWNERS = {0xC0000002: ("lucia", "Люсия"), 0xC0000003: ("jason", "Джейсон")}
CASH = h("currency_cash")
CHECKING = [
    (0x26457C8E, 0x006854CF, 15000),
    (0x33894998, 0x81CC2559, 85000),
    (0x00FC0216, 0x9E5F7B71, 400000),
    (0xDB44180C, 0x33AFF5CF, 1500000),
]
SAVINGS = [
    (key, h(f"slotid_currency_cash_{cap}"), cap)
    for key, cap in [
        (0xCFEFDCF1, 5000),
        (0xB84A2DA6, 95000),
        (0xA61B8949, 400000),
        (0x6AB81283, 500000),
        (0x88E64EDF, 1000000),
    ]
]
MONEY_STATS = {
    "moneyownednow",
    "moneyownednowpocket",
    "moneyownednowbank",
    "moneyownednowsavings",
    "moneyownednowstash",
}
MONEY_HASHES = {h(n) for n in MONEY_STATS}
COUNTERS = {
    "kills": "Убийства",
    "deaths": "Смерти",
    "headshots": "Попадания в голову",
    "shots": "Выстрелы",
    "shotscombat": "Выстрелы в бою",
    "numconsumed": "Использовано предметов",
    "numvisits": "Посещения",
    "numpurchased": "Количество покупок",
    "drivebykills": "Убийства из транспорта",
    "tirespoppedbygunshot": "Простреленные шины",
}
AMMO = {
    "pistol": 100,
    "shotgun": 100,
    "marksman": 120,
    "rifle": 300,
    "sniper": 80,
    "revolver": 100,
    "smg": 300,
    "mg": 200,
    "minigun": 300,
    "sporting": 200,
    "pistol_rubber": 100,
    "rifle_rubber": 300,
    "sniper_non_lethal": 80,
    "launched_grenade": 12,
    "launched_rpg": 5,
    "special_flare": 6,
    "special_stun": 12,
    "launched_spear": 10,
}
POCKET = {
    "consumable_pocket_bullshark_001": ("Адреналин", 3),
    "consumable_pocket_pills_001": ("Zombix", 5),
    "consumable_pocket_cigarettes_001": ("Сигареты", 40),
    "consumable_pocket_cigars_001": ("Сигары", 3),
    "consumable_pocket_vape_001": ("Вейп", 3),
    "consumable_pocket_weed_420": ("Joint", 3),
    "consumable_pocket_manifestick_001": ("Manifestick", 10),
    "consumable_pocket_manifestick_002": ("Manifestick Pure", 10),
}
AMMO_RU = {
    "pistol": "Пистолет",
    "shotgun": "Дробовик",
    "marksman": "Тактическая винтовка",
    "rifle": "Штурмовая винтовка",
    "sniper": "Снайперская винтовка",
    "revolver": "Револьвер",
    "smg": "Пистолет-пулемёт",
    "mg": "Пулемёт",
    "minigun": "Миниган",
    "pistol_rubber": "Резиновые пули для пистолета",
    "rifle_rubber": "Резиновые пули для винтовки",
    "sniper_non_lethal": "Несмертельные снайперские патроны",
    "launched_grenade": "Гранаты",
    "launched_rpg": "Ракеты",
    "special_flare": "Сигнальные ракеты",
    "special_stun": "Электрошокер",
    "sporting": "Охотничья винтовка",
    "launched_spear": "Гарпун",
}


@dataclass
class Field:
    ident: str
    group: str
    label: str
    value: object
    note: str
    minimum: int | float | None = None
    maximum: int | float | None = None
    planner: Callable | None = None

    @property
    def editable(self):
        return self.planner is not None


@dataclass
class Row:
    index: int
    guid: int
    parent: int | None
    item: int
    slot: int
    quantity: Token
    equipped: bool
    registered: bool


class Inventory:
    def __init__(self, token):
        self.owner = unsigned(get(token, "3e226822"))
        main = get(token, "fc8f2620")
        columns = [
            array(get(main, k))
            for k in ("b4bfeab1", "c5730137", "be8e255c", "12ae4287", "e3fead7a", "63b44f39")
        ]
        require(len({len(c) for c in columns}) == 1, "Разная длина колонок инвентаря.")
        parents = [integer(t) for t in array(get(token, "d558e4da"))]
        reg = Counter(integer(t) for t in array(get(token, "abb1e011")))
        self.rows = []
        for i, (guid, parent, item, slot, qty, eq) in enumerate(zip(*columns)):
            p = integer(parent)
            require(type(eq.value) is bool and type(qty.value) is int)
            self.rows.append(
                Row(
                    i,
                    integer(guid),
                    parents[p] if 0 <= p < len(parents) else None,
                    unsigned(item),
                    unsigned(slot),
                    qty,
                    eq.value,
                    reg[(i << 4) | 1] == 1,
                )
            )
        require(len({r.guid for r in self.rows}) == len(self.rows), "Повтор GUID инвентаря.")
        self.by_guid = {r.guid: r for r in self.rows}
        self.character = None
        char = get(token, "1085013f")
        gids, items, slots = [array(get(char, k)) for k in ("b4bfeab1", "be8e255c", "12ae4287")]
        require(len(gids) == len(items) == len(slots))
        num = 0 if self.owner == 0xC0000002 else 1
        chars = [
            integer(g)
            for i, (g, it, sl) in enumerate(zip(gids, items, slots))
            if unsigned(it) == h("character")
            and unsigned(sl) == h(f"slotid_character_{num}")
            and reg[(i << 4) | 5] == 1
        ]
        if len(chars) == 1:
            self.character = chars[0]

    def matching(self, item):
        return [r for r in self.rows if r.item == item]

    def children(self, row):
        return [r for r in self.rows if r.parent == row.guid]

    def parent_row(self, row):
        return self.by_guid.get(row.parent)


class SemanticModel:
    """Immutable offset bindings to the parsed original. Edits are checked against
    the current pending changes, and planned atomically without mutating tokens."""

    def __init__(self, document: Document):
        self.document = document
        self.blocks = sections(document)
        self.fields: dict[str, Field] = {}
        self.labels: dict[int, str] = {}
        self.protected: set[int] = set()
        self.issues = []
        self.invs = {}
        self.stats = {}
        self.stat_limits = {}
        self.stat_rows = []
        self.story_tokens = {}
        self.changes = {}
        # These columns are relational structures. Never mutate them one at a time.
        for key in ("d3f59a5e", "6296c122", "0635cbd9", "22a87829", "5299e475", "d9851844", "8496351d"):
            if key in self.blocks:
                self.protected.update(leaves(self.blocks[key]))
        # Script blocks include mission flow and persistent script state.
        self.protected.update(leaves(document.root.children[1][1]))
        for _, block in document.root.children[0][1].children:
            key, contents = block.children[0][1].children[0]
            if key[3:] in ("d3f59a5e", "0635cbd9", "22a87829") and key[3:] not in self.blocks:
                self.protected.update(leaves(contents))
        for task in (self._read_stats, self._read_inventory, self._money, self._attributes, self._progress):
            try:
                task()
            except (LayoutError, KeyError, IndexError, TypeError, ValueError) as exc:
                self.issues.append(f"{task.__name__}: {exc}")

    def current(self, token):
        return self.changes.get(token.start, token.value)

    def bind(self, ident, group, label, value, note, minimum=None, maximum=None, planner=None):
        self.fields[ident] = Field(ident, group, label, value, note, minimum, maximum, planner)

    def scalar(self, ident, group, label, token, low, high, note):
        value = self.current(token)
        require(type(value) in (int, float))
        self.bind(ident, group, label, value, note, low, high, lambda new, token=token: {token.start: new})
        self.protected.add(token.start)

    def _read_stats(self):
        stat = self.blocks["0635cbd9"]
        ids = [[unsigned(t) for t in array(get(stat, k))] for k in ("50983a95", "592f1d24", "e93457ea")]
        for tablekey, table in stat.children:
            if tablekey[3:] in ("50983a95", "592f1d24", "e93457ea", "d0372968"):
                continue
            try:
                cols = [array(get(table, k)) for k in ("92f37a48", "4d20ff5b", "46be9d78", "450ce2f0")]
                require(len({len(c) for c in cols}) == 1)
                for bi, ii, si, value in zip(*cols):
                    indexes = [integer(t) for t in (bi, ii, si)]
                    require(all(0 <= x < len(ids[j]) for j, x in enumerate(indexes)))
                    base, qual, scope = [ids[j][x] for j, x in enumerate(indexes)]
                    if value.kind != "scalar":
                        continue
                    bn = name_for("stat_bases", base)
                    sn = name_for("stat_owners", scope)
                    qn = name_for("stat_qualifiers", qual)
                    self.labels[value.start] = f"{bn} · {sn} · {qn} · 0x{base:08x}"
                    self.stat_rows.append((bn, sn, qn, value))
                    if tablekey == "$0x97232209" and qual == 0:
                        self.stats.setdefault((base, scope), []).append(value)
                    # A known identifier alone does not establish a safe range.
                    limit = {"$0x085ee24c": 2**31 - 1, "$0x40ee3695": 2**32 - 1}.get(tablekey)
                    if (
                        bn in COUNTERS
                        and base not in MONEY_HASHES
                        and limit is not None
                        and type(value.value) is int
                        and 0 <= value.value <= limit
                    ):
                        self.stat_limits[value.start] = (0, limit)
                        self.protected.discard(value.start)
            except (LayoutError, KeyError, IndexError, TypeError, ValueError) as exc:
                self.issues.append(f"Статистика {tablekey}: {exc}")

    def _read_inventory(self):
        inventory = self.blocks["d3f59a5e"]
        inventories = array(get(inventory, "789bdd41"))
        owners = Counter(unsigned(get(t, "3e226822")) for t in inventories)
        require(all(owners[o] <= 1 for o in OWNERS), "Дублирующийся инвентарь героя.")
        for token in inventories:
            owner = unsigned(get(token, "3e226822"))
            owner_label = OWNERS.get(owner, ("", f"0x{owner:08x}"))[1]
            for table_key in ("fc8f2620", "6ebbccb1", "c500ddf4", "9098d12e", "1085013f"):
                try:
                    table = get(token, table_key)
                    item_col, slot_col, qty_col = [
                        array(get(table, k)) for k in ("be8e255c", "12ae4287", "e3fead7a")
                    ]
                    require(len(item_col) == len(slot_col) == len(qty_col))
                    for it, sl, qty in zip(item_col, slot_col, qty_col):
                        item_hash, slot_hash = unsigned(it), unsigned(sl)
                        name = name_for("items", item_hash)
                        slotname = name_for("slots", slot_hash)
                        self.labels[it.start] = f"{name} · 0x{item_hash:08x}"
                        self.labels[sl.start] = f"{slotname} · 0x{slot_hash:08x}"
                        self.labels[qty.start] = f"{owner_label} · {name} · 0x{item_hash:08x}"
                except (LayoutError, KeyError, TypeError, ValueError):
                    continue
            if owner not in OWNERS:
                continue
            try:
                require(owner not in self.invs, "Дублирующийся инвентарь героя.")
                inv = Inventory(token)
                self.invs[owner] = inv
                char, ru = OWNERS[owner]
                counts = Counter((r.item, r.slot) for r in inv.rows if r.parent == inv.character)
                for row in inv.rows:
                    nm = name_for("items", row.item)
                    self.labels[row.quantity.start] = f"{ru} · {nm} · 0x{row.item:08x}"
                    if (
                        inv.character is None
                        or row.parent != inv.character
                        or not row.registered
                        or row.equipped
                        or counts[row.item, row.slot] != 1
                    ):
                        continue
                    if row.slot == h("slotid_ammo") and nm.startswith("ammo_") and nm[5:] in AMMO:
                        typ = nm[5:]
                        text, cap = AMMO_RU.get(typ, typ), AMMO[typ]
                        group = f"Боеприпасы · {ru}"
                    elif row.slot == h("slotid_pocket") and nm in POCKET:
                        text, cap = POCKET[nm]
                        group = f"Предметы · {ru}"
                    else:
                        continue
                    if 1 <= row.quantity.value <= cap:
                        self.scalar(
                            f"item:{char}:{row.index}",
                            group,
                            f"{text} · {nm} · 0x{row.item:08x}",
                            row.quantity,
                            1,
                            cap,
                            "Количество существующего предмета; ноль и создание новых строк не поддерживаются.",
                        )
            except (LayoutError, KeyError, IndexError, TypeError, ValueError) as exc:
                self.issues.append(f"Инвентарь {owner:08x}: {exc}")

    def _stat(self, name, owner):
        tag = OWNERS[owner][0]
        hits = self.stats.get((h(name), h("char" + tag)), [])
        require(len(hits) == 1 and type(hits[0].value) is int, f"Нет однозначной статистики {tag}/{name}.")
        return hits[0]

    def _wallet(self, inv):
        rows = []
        for r in inv.matching(CASH):
            box = inv.parent_row(r)
            wallet = inv.parent_row(box) if box else None
            if (
                r.slot == h("slotid_currency_cash_20000")
                and box
                and wallet
                and box.item == h("currency_container_wallet_001")
                and wallet.item == h("currency_container_wallet")
                and r.registered
                and box.registered
                and wallet.registered
                and len(inv.children(box)) == 1
                and len(inv.children(wallet)) == 1
            ):
                rows.append(r.quantity)
        require(len(rows) == 1, "Не найдена единственная зарегистрированная строка кошелька.")
        return rows[0]

    def _bank(self, name, tiers):
        roots = [(inv, r) for inv in self.invs.values() for r in inv.matching(h(name))]
        require(len(roots) == 1, "Счёт отсутствует или дублируется.")
        inv, root = roots[0]
        require(root.registered and root.slot == h("slotid_banks"))
        available = {item: (slot, cap) for item, slot, cap in tiers}
        result = {}
        for box in inv.children(root):
            require(
                box.item in available and box.registered and box.item not in result,
                "Неизвестный либо повторный банковский контейнер.",
            )
            slot, cap = available[box.item]
            children = inv.children(box)
            require(
                len(children) == 1
                and children[0].item == CASH
                and children[0].slot == slot
                and children[0].registered,
                "Нестандартные банковские строки; правка отключена.",
            )
            result[box.item] = (children[0].quantity, cap)
        require(bool(result), "Нет существующих контейнеров счёта.")
        order = [i for i, _, _ in tiers]
        require([k for k in order if k in result] == order[: len(result)], "Пропущен банковский уровень.")
        return inv.owner, [result[k] for k in order if k in result]

    def _ledger(self, key):
        bank = get(self.blocks["6296c122"], "45a134ec")
        entries = array(get(bank, key))
        require(bool(entries), "Нет банковской истории.")
        ids = [integer(get(e, "9d8e7980")) for e in entries]
        require(len(set(ids)) == len(ids), "Неоднозначная банковская история.")
        last = entries[ids.index(max(ids))]
        return get(last, "a662d8be"), get(last, "818f6f6d")

    def _total(self, rows):
        vals = [self.current(t) for t, c in rows]
        require(
            all(type(v) is int and 0 <= v <= c for v, (_, c) in zip(vals, rows)),
            "Сумма вне ёмкости контейнера.",
        )
        return sum(vals)

    def _money(self):
        group = "Деньги"
        for owner, inv in self.invs.items():
            char, ru = OWNERS[owner]
            try:
                cash = self._wallet(inv)
                pocket = self._stat("moneyownednowpocket", owner)
                combined = self._stat("moneyownednow", owner)
                bank = self._stat("moneyownednowbank", owner)
                stash = self._stat("moneyownednowstash", owner)

                def plan(new, cash=cash, pocket=pocket, combined=combined, bank=bank, stash=stash):
                    old = self.current(cash)
                    require(
                        self.current(pocket) == old
                        and self.current(stash) == 0
                        and self.current(combined) == old + self.current(bank),
                        "Кошелёк и статистика расходятся; правка отменена.",
                    )
                    return {cash.start: new, pocket.start: new, combined.start: new + self.current(bank)}

                v = self.current(cash)
                require(0 <= v <= 20000 and self.current(bank) >= 0)
                plan(v)
                self.bind(
                    "wallet:" + char,
                    group,
                    "Наличные · " + ru,
                    v,
                    "Деньги в кошельке + две связанные записи статистики.",
                    0,
                    20000,
                    plan,
                )
            except (LayoutError, KeyError, IndexError, TypeError, ValueError) as exc:
                self.issues.append(f"Кошелёк {ru}: {exc}")
        for kind, tiers, ledger_key, title in (
            ("checking", CHECKING, "1e1e8a08", "Банковский счёт · BuckMe"),
            ("savings", SAVINGS, "f4a14422", "Семейные накопления"),
        ):
            try:
                owner, rows = self._bank("bank_" + kind, tiers)
                delta, balance = self._ledger(ledger_key)
                integer(delta)
                integer(balance)
                old = self._total(rows)
                savings_mirrors = []
                if kind == "savings":
                    for o in self.invs:
                        stat = self._stat("moneyownednowsavings", o)
                        if self.current(stat) == old:
                            savings_mirrors.append(stat)
                    require(
                        self._stat("moneyownednowsavings", owner) in savings_mirrors,
                        "Нет совпадающей суммы накоплений владельца.",
                    )

                def plan(
                    new,
                    kind=kind,
                    owner=owner,
                    rows=rows,
                    delta=delta,
                    balance=balance,
                    savings_mirrors=savings_mirrors,
                ):
                    old = self._total(rows)
                    require(self.current(balance) == old, "Последний баланс истории расходится со счётом.")
                    # Allocate increases/decreases in documented bank tier order, keeping rows.
                    remaining = new - old
                    out = {}
                    for token, cap in rows:
                        current = self.current(token)
                        adjust = min(remaining, cap - current) if remaining >= 0 else max(remaining, -current)
                        out[token.start] = current + adjust
                        remaining -= adjust
                    require(remaining == 0, "Недостаточно существующих контейнеров.")
                    dv = self.current(delta) + new - old
                    require(-(1 << 63) <= dv < (1 << 63))
                    out.update({delta.start: dv, balance.start: new})
                    if kind == "checking":
                        require(set(self.invs) == set(OWNERS), "Не найдены оба героя.")
                        for o, inv in self.invs.items():
                            bank = self._stat("moneyownednowbank", o)
                            combined = self._stat("moneyownednow", o)
                            pocket = self._stat("moneyownednowpocket", o)
                            stash = self._stat("moneyownednowstash", o)
                            require(
                                self.current(bank) == old
                                and self.current(pocket) == self.current(self._wallet(inv))
                                and self.current(stash) == 0
                                and self.current(combined) == old + self.current(pocket),
                                "Банковские зеркала статистики не совпадают.",
                            )
                            out[bank.start] = new
                            out[combined.start] = new + self.current(pocket)
                    else:
                        for stat in savings_mirrors:
                            require(self.current(stat) == old, "Зеркало накоплений расходится со счётом.")
                            out[stat.start] = new
                    return out

                old = self._total(rows)
                plan(old)
                cap = sum(c for _, c in rows)
                self.bind(
                    "bank:" + kind,
                    group,
                    title,
                    old,
                    "Синхронно: денежные контейнеры, статистика и последняя запись истории. "
                    "Лимит текущих уровней счёта.",
                    0,
                    cap,
                    plan,
                )
            except (LayoutError, KeyError, IndexError, TypeError, ValueError) as exc:
                self.issues.append(f"{title}: {exc}")

    def _attributes(self):
        player = self.blocks["22a87829"]
        seen = set()
        for entry in array(get(player, "dad204f6")):
            code = hash_string(get(entry, "acec22be"))
            for char, ru in OWNERS.values():
                if code != h(char):
                    continue
                require(char not in seen, "Повтор атрибутов героя.")
                seen.add(char)
                attrs = array(get(entry, "749dbb9e"))
                require(len(attrs) == 37)
                for i in (9, 10, 13, 15, 19, 20, 35, 24):
                    token = attrs[i]
                    cap = 100 if i == 24 else 99
                    if type(token.value) is int and 0 <= token.value <= cap:
                        self.scalar(
                            f"attr:{char}:{i}",
                            f"Атрибуты · {ru}",
                            "Шкала способности [24]" if i == 24 else f"Навык [{i}] (экспериментально)",
                            token,
                            token.value,
                            cap,
                            "Исследованный индекс; только повышение. "
                            "Точное название отдельных навыков не подтверждено.",
                        )
        rel = get(player, "ab1347a3")
        low, high = integer(get(player, "e32a3fbf")), integer(get(player, "41319109"))
        if (
            get(player, "a166f47a").value is False
            and get(player, "5a51aa09").value is False
            and 0 <= low <= integer(rel) <= high <= 100
        ):
            self.scalar(
                "relationship",
                "Атрибуты · пара",
                "Отношения Люсии и Джейсона",
                rel,
                low,
                high,
                "В пределах сюжетных ограничений; экспериментально, уровень отношений отдельно не меняется.",
            )

    def _progress(self):
        group = "Сюжет и прогресс · просмотр"
        for i, (base, scope, qual, token) in enumerate(self.stat_rows):
            if base in ("totalprogressmade", "lastmissionname", "completionstate"):
                if base == "completionstate" and not token.value:
                    continue
                title_ru = {
                    "totalprogressmade": "Прогресс",
                    "lastmissionname": "Последняя миссия",
                    "completionstate": "Состояние прохождения",
                }[base]
                self.bind(
                    f"story:{i}",
                    group,
                    f"{title_ru} · {base} · {scope} · {qual}",
                    token.value,
                    "Только просмотр. Процент не определяет состояние миссий.",
                )
                self.story_tokens[token.start] = f"story:{i}"
                if (
                    base == "totalprogressmade"
                    and scope == "story000"
                    and type(token.value) is float
                    and 0 <= token.value <= 100
                ):
                    title = {"story": "Сюжетная статистика (%)", "0x00000000": "Общая статистика (%)"}.get(
                        qual, f"{qual} (%)"
                    )
                    self.scalar(
                        f"progress:stat:{i}",
                        "Процентные счётчики · экспериментально",
                        f"{title} · totalprogressmade",
                        token,
                        0.0,
                        100.0,
                        "Меняет исключительно сохранённый процентный счётчик. Не завершает миссии, "
                        "не разблокирует контент; игра может пересчитать значение.",
                    )
        comp = get(self.blocks["5299e475"], "45a134ec")
        records = array(get(comp, "7ed0c5af"))
        for i, record in enumerate(records):
            try:
                content = hash_string(get(record, "ea0ddfb4"))
                typ = integer(get(record, "56a4ee91"))
                nm = name_for("stat_owners", content)
                if nm.startswith("0x"):
                    nm = name_for("stat_qualifiers", content)
                self.bind(
                    f"progress:record:{i}",
                    group,
                    f"Запись {i}: {nm} · 0x{content:08x}",
                    typ,
                    "CompletionType — тип сохранённой записи, не булев флаг завершения.",
                )
            except (LayoutError, ValueError):
                continue
        self.bind(
            "progress:count",
            group,
            "Количество записей CompletionRecords",
            len(records),
            "Число записей, а не процент или число пройденных сюжетных миссий.",
        )

    def refresh(self, changes):
        self.changes = changes
        for pos, ident in self.story_tokens.items():
            self.fields[ident].value = changes.get(pos, self.document.leaves[pos].value)
        # Derive virtual values from plans' current state through original bindings.
        for ident, f in self.fields.items():
            if not f.editable:
                continue
            if ident.startswith("wallet:"):
                owner = next(o for o, (c, _) in OWNERS.items() if c == ident.split(":")[1])
                f.value = self.current(self._wallet(self.invs[owner]))
            elif ident.startswith("bank:"):
                kind = ident.split(":")[1]
                _, rows = self._bank("bank_" + kind, CHECKING if kind == "checking" else SAVINGS)
                f.value = self._total(rows)
            else:
                # Single-token planners have exactly one target.
                pos = next(iter(f.planner(f.value)))
                f.value = changes.get(pos, self.document.leaves[pos].value)

    def plan(self, ident, new, changes):
        self.refresh(changes)
        field = self.fields[ident]
        require(field.editable, "Поле доступно только для просмотра.")
        require(
            type(new) is type(field.value) and field.minimum <= new <= field.maximum,
            f"Допустимый диапазон: {field.minimum}–{field.maximum}.",
        )
        out = field.planner(new)
        require(
            all(
                pos in self.document.leaves and type(value) is type(self.document.leaves[pos].value)
                for pos, value in out.items()
            ),
            "Несовпадение типа связанного поля.",
        )
        return out
