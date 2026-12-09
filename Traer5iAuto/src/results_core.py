"""計測値の中身(画面を持たない)。保存先の Results.csv(機器の結果表。このアプリが取り込んだもの)を読み、
ファイル No ごとの元素の値・誤差を返す。計測値タブの表(各行 / セット)の値を作る。

Results.csv は、アプリ(モード)が変わるたびに見出しの行が入り、その後ろの列(元素)の並びが変わる。
見出しの行(先頭が「File #」)が出るたびに見出しを取り替えて読む。値の `< LOD` は "LOD"、空欄・列が無い元素は None。"""
from __future__ import annotations

import csv, io, os
from collections import Counter

from gui_config import UI
from ledger_core import keys_of

LOD = "LOD"


def _num(text: str):
    t = (text or "").strip()
    if not t:
        return None
    if t.replace(" ", "").upper().startswith("<LOD"):
        return LOD
    try:
        return float(t)
    except ValueError:
        return None


def parse(data: bytes) -> dict[str, dict]:
    """Results.csv の中身 -> {ファイル No(文字): {"app": モード, "vals": {元素: 数 / "LOD" / None}, "errs": {元素: 数 / None},
    "elements": その行の見出しにある元素の集合}}"""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp932", "replace")
    out: dict[str, dict] = {}
    head: list[str] = []
    for row in csv.reader(io.StringIO(text)):
        if not row:
            continue
        if row[0].strip() == "File #":
            head = [h.strip() for h in row]
            continue
        no = row[0].strip()
        try:
            no = str(int(float(no)))
        except ValueError:
            continue
        cells = dict(zip(head, row))
        vals, errs, have = {}, {}, set()
        for el in UI.VALUES_ELEMENTS:
            if el in cells:
                have.add(el)
            vals[el] = _num(cells.get(el, ""))
            errs[el] = _num(cells.get(el + " Err", ""))
            if errs[el] == LOD:
                errs[el] = None
        out[no] = {"app": (cells.get("Application") or "").strip(), "vals": vals, "errs": errs, "elements": have}
    return out


class ResultsFile:
    """保存先の Results.csv(更新されたときだけ読み直す)"""

    def __init__(self, folder: str):
        self.path = os.path.join(folder, "Results.csv")
        self._sig = None
        self.records: dict[str, dict] = {}

    def load(self) -> dict[str, dict]:
        try:
            st = os.stat(self.path)
        except OSError:
            self._sig, self.records = None, {}
            return self.records
        sig = (st.st_mtime_ns, st.st_size)
        if sig != self._sig:
            try:
                with open(self.path, "rb") as f:
                    self.records = parse(f.read())
                self._sig = sig
            except OSError:
                self.records = {}
        return self.records

    def candidates(self) -> dict[str, list[str]]:
        """元素 -> その元素を測れるモード(Results.csv の見出しにその元素がある)。UI.VALUES_MODE_ORDER のモードだけを、その順で"""
        have: dict[str, set] = {el: set() for el in UI.VALUES_ELEMENTS}
        for r in self.records.values():
            for el in r["elements"]:
                if r["app"] in UI.VALUES_MODE_ORDER:
                    have[el].add(r["app"])
        return {el: [m for m in UI.VALUES_MODE_ORDER if m in ms] for el, ms in have.items()}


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
    その組で使用モードが 2 行以上(重複)・台帳と結果表でモードが違う行の値は出さず、⚠ を付ける。出す行の無い組は出さない。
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


def values_payload(book, results: ResultsFile, picks: dict, show_err: bool = False) -> dict:
    """計測値タブの表: show_err(誤差を下の段に出す)・cols(名前の並び)・n_head(先頭の列の数)・
    rows(資料の行 = set_rows。kids を持つ)・live(計測中の行)・modes(元素 -> 使用モード)・menu(元素 -> 候補のモード)。
    台帳(book = LedgerBook)の行を、ファイル No で結果表の行と照らす。失敗の行は出さない"""
    records = results.load()
    cand = results.candidates()
    els = UI.VALUES_ELEMENTS
    modes = {el: mode_of(el, cand, picks) for el in els}
    return {"show_err": bool(show_err), "cols": list(UI.VALUES_HEAD) + list(els), "n_head": len(UI.VALUES_HEAD),
            "rows": set_rows(book, records, modes), "live": live_rows(book), "modes": modes, "menu": cand}
