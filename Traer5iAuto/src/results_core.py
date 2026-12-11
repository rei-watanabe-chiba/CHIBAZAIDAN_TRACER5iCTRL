"""計測値の中身(画面を持たない)。保存先の pdz(機器の測定ファイル。このアプリがセットの後に取り込んだもの)を読み、
ファイル No ごとの元素の値・誤差を返す。計測値タブの表(各行 / セット)の値を作る。結果表(Results.csv)は使わない。

pdz の型 6 の記録が元素 1 つ分: 名前の字数(4)・名前(UTF-16)・原子番号(4)・フラグ(1)・値(%、float)・float・誤差(float)。
結果表との対応(手元の pdz で確かめた): 値は小数 4 桁・誤差は 3 倍して小数 4 桁・値が誤差の 3 倍より小さければ "< LOD"。"""
from __future__ import annotations

import os, struct
from collections import Counter

from gui_config import UI
from instrument_files import PDZ_DIR, pdz_records
from ledger_core import keys_of

LOD = "LOD"
SIGMA = 3                                   # 結果表の誤差の倍率(結果表の Multiplier 列の値)


def parse_pdz(data: bytes) -> dict:
    """pdz の中身 -> {"vals": {元素: 数 / "LOD" / None}, "errs": {元素: 数 / None}, "elements": この回で測った元素の集合}"""
    found = {}
    for kind, body in pdz_records(data):
        if kind != 6:
            continue
        try:
            n = struct.unpack_from("<I", body, 0)[0]
            name = body[4:4 + 2 * n].decode("utf-16-le")
            value, _, err = struct.unpack_from("<3f", body, 4 + 2 * n + 5)
        except (struct.error, UnicodeDecodeError):
            continue
        found[name] = (value, err)
    vals, errs = {}, {}
    for el in UI.VALUES_ELEMENTS:
        value, err = found.get(el, (None, None))
        vals[el] = None if value is None else LOD if value < SIGMA * err else round(value, 4)
        errs[el] = None if err is None else round(SIGMA * err, 4)
    return {"vals": vals, "errs": errs, "elements": {el for el in UI.VALUES_ELEMENTS if el in found}}


class PdzFolder:
    """保存先の pdz/NNNNN-<モード>.pdz(増えた・変わったファイルだけ読み直す)。records = {ファイル No(文字): 結果 + "app": モード}"""

    def __init__(self, folder: str):
        self.path = os.path.join(folder, PDZ_DIR)
        self._read: dict[str, tuple] = {}            # 名前 -> (更新日時と大きさ, 結果)
        self.records: dict[str, dict] = {}

    def load(self) -> dict[str, dict]:
        try:
            with os.scandir(self.path) as it:
                files = [(e.name, e.path, e.stat()) for e in it if e.name.lower().endswith(".pdz")]
        except OSError:
            files = []
        read, records = {}, {}
        for name, path, st in sorted(files, key=lambda f: f[2].st_mtime_ns):     # 同じ No があれば新しいほうを使う
            head, _, rest = name.partition("-")
            if not head.isdigit():
                continue
            sig = (st.st_mtime_ns, st.st_size)
            old = self._read.get(name)
            if old is None or old[0] != sig:
                try:
                    with open(path, "rb") as f:
                        old = (sig, {"app": rest[:-4], **parse_pdz(f.read())})
                except OSError:
                    continue
            read[name] = old
            records[str(int(head))] = old[1]
        self._read, self.records = read, records
        return records

    def candidates(self) -> dict[str, list[str]]:
        """元素 -> その元素を測れるモード(取り込んだ pdz にその元素がある)。UI.VALUES_MODE_ORDER のモードだけを、その順で"""
        have: dict[str, set] = {el: set() for el in UI.VALUES_ELEMENTS}
        for r in self.records.values():
            for el in r["elements"]:
                if r["app"] in UI.VALUES_MODE_ORDER:
                    have[el].add(r["app"])
        return {el: [m for m in UI.VALUES_MODE_ORDER if m in ms] for el, ms in have.items()}


def missing_pdz(book, records: dict) -> list[str]:
    """台帳の有効な行のうち、pdz が保存先に無い(か、モードが違う)ファイル No"""
    nos = {r["No"].strip(): r["モード"] for r in book.rows.values() if not r["failed"] and r["No"].strip().isdigit()}
    return sorted((n for n, mode in nos.items() if records.get(str(int(n)), {}).get("app") != mode), key=int)


def text(v) -> str:
    """表の文字: 数(%)-> ppm の整数 / LOD -> 「LOD」/ 無い -> 「-」"""
    return UI.VALUES_LOD if v == LOD else UI.VALUES_NONE if v is None else f"{v * UI.VALUES_SCALE:.0f}"


def mode_of(element: str, cand: dict, picks: dict) -> str:
    """元素の使用モード: 選んだモード(候補にあれば)、無ければ候補の先頭"""
    c = cand.get(element, [])
    m = picks.get(element)
    return m if m in c else (c[0] if c else "")


def warn_text(book, rids, extra=()) -> str:
    """行に出す ⚠ の説明: extra(重複・モード不一致)+ 台帳の警告"""
    marks = dict.fromkeys(k for x in rids for k in book.warn.get(x, []))
    return "・".join(list(extra) + [UI.LEDGER_WARN[k] for k in marks])


def make_row(row_id: str, first: dict, nos: list, modes_used: list, recs_by_el: dict, warn: str, rids: list) -> dict:
    """計測値の表の 1 行: cells = ID・subID・No・モード・元素の値、errs = 元素と同じ順の誤差(無ければ空)、
    modes = モードの欄に札で出すモード。recs_by_el = 元素 -> その元素に使う結果(無い元素は値が「-」)"""
    els = UI.VALUES_ELEMENTS
    cells = [first["ID"], first["subID"], UI.VALUES_NO_JOIN.join(n for n in nos if n),
             " ".join(UI.VALUES_MODE_SHORT.get(m, m[:3]) for m in modes_used)]
    cells += [text(recs_by_el[e]["vals"][e]) if e in recs_by_el else UI.VALUES_NONE for e in els]
    errs = [text(recs_by_el[e]["errs"][e]) if e in recs_by_el and recs_by_el[e]["errs"][e] is not None else "" for e in els]
    return {"id": row_id, "cells": cells, "errs": errs, "modes": modes_used, "warn": warn, "tag": "warn" if warn else "", "rids": rids}


def shown_ids(book, rids) -> list[str]:
    """値を出す行: 失敗の行と、終わっていないセット(計測中)の行は出さない"""
    live = book.live_ids()
    return [x for x in rids if not book.rows[x]["failed"] and not (book.rows[x]["turn"] is not None and book.rows[x]["turn"] in live)]


def set_rows(book, records: dict, modes: dict) -> list[dict]:
    """資料の行(親): 台帳の Database・ID・subID が同じ行を 1 組にする(同じ試料の同じ箇所を続けて測ったもの。
    セット番号は使わない。ID が空の行は 1 行で 1 組)。平均はせず、元素ごとに使用モードの行の値をそのまま出す。
    その組で使用モードが 2 行以上(重複)・台帳と pdz でモードが違う行の値は出さず、⚠ を付ける。出す行の無い組は出さない。
    kids = 組の測定ごとの行(開いたとき親の下に出す。adopted = 元素ごとに親の値に使われたか)。
    rids は失敗の行も含む組の行すべて(台帳で選んで消せるように)"""
    groups: dict = {}
    for rid, r in book.rows.items():
        groups.setdefault(tuple(keys_of(r)) if r["ID"].strip() else rid, []).append(rid)
    rows = []
    els = UI.VALUES_ELEMENTS
    for rids in groups.values():
        shown = shown_ids(book, rids)
        good = [book.rows[x] for x in shown]
        if not good:
            continue
        count = Counter(r["モード"] for r in good)
        recs, wrong = {}, False                              # モード -> そのモードの結果(1 行だけのとき)
        for r in good:
            rec = records.get(r["No"].strip())
            if rec and rec["app"] != r["モード"]:
                wrong = True
            elif rec and count[r["モード"]] == 1:
                recs[r["モード"]] = rec
        issues = [UI.VALUES_DUP] * (max(count.values()) > 1) + [UI.VALUES_MISMATCH] * wrong
        by_el = {e: recs[modes[e]] for e in els if modes[e] in recs}
        row = make_row(f"g{rids[0]}", good[0], [r["No"].strip() for r in good], list(count), by_el,
                       warn_text(book, rids, issues), rids)
        kids = []
        for rid in shown:
            r = book.rows[rid]
            rec = records.get(r["No"].strip())
            kid = make_row(f"k{rid}", {"ID": "", "subID": ""}, [r["No"].strip()], [r["モード"]], {e: rec for e in els} if rec else {},
                           warn_text(book, [rid]), [rid])
            kid["adopted"] = [bool(rec) and by_el.get(e) is rec for e in els]
            kids.append(kid)
        row["kids"] = kids
        rows.append(row)
    return rows


def live_rows(book) -> list[dict]:
    """計測中(開いているセット)の行: 値の欄に「計測中」だけを出す灰色の行。開けない・済むと資料の行になる"""
    live = book.live_ids()
    out = []
    for rid, r in book.rows.items():
        if r["failed"] or r["turn"] is None or r["turn"] not in live:
            continue
        cells = [r["ID"], r["subID"], r["No"].strip(), UI.VALUES_MODE_SHORT.get(r["モード"], r["モード"][:3]), UI.VALUES_LIVE]
        cells += [""] * (len(UI.VALUES_ELEMENTS) - 1)
        out.append({"id": f"l{rid}", "cells": cells, "errs": [], "modes": [r["モード"]], "warn": "", "tag": "live", "rids": [rid]})
    return out


def values_payload(book, results: PdzFolder, picks: dict, show_err: bool = False) -> dict:
    """計測値タブの表: show_err(誤差を下の段に出す)・cols(名前の並び)・n_head(先頭の列の数)・
    rows(資料の行 = set_rows。kids を持つ)・live(計測中の行)・modes(元素 -> 使用モード)・menu(元素 -> 候補のモード)。
    台帳(book = LedgerBook)の行を、ファイル No で pdz の値と照らす。失敗の行は出さない"""
    records = results.load()
    cand = results.candidates()
    els = UI.VALUES_ELEMENTS
    modes = {el: mode_of(el, cand, picks) for el in els}
    return {"show_err": bool(show_err), "cols": list(UI.VALUES_HEAD) + list(els), "n_head": len(UI.VALUES_HEAD),
            "rows": set_rows(book, records, modes), "live": live_rows(book), "modes": modes, "menu": cand}
