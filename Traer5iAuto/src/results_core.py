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
        """元素 -> その元素を測れるモード(Results.csv の見出しにその元素がある)。UI.VALUES_MODE_ORDER の順、あとは名前順"""
        have: dict[str, set] = {el: set() for el in UI.VALUES_ELEMENTS}
        for r in self.records.values():
            for el in r["elements"]:
                if r["app"]:
                    have[el].add(r["app"])
        order = {m: i for i, m in enumerate(UI.VALUES_MODE_ORDER)}
        return {el: sorted(ms, key=lambda m: (order.get(m, len(order)), m)) for el, ms in have.items()}


def text(v) -> str:
    """表の文字: 数 -> 小数 4 桁 / LOD -> 「LOD」/ 無い -> 「-」"""
    return UI.VALUES_LOD if v == LOD else UI.VALUES_NONE if v is None else f"{v:.4f}"


def mode_of(element: str, cand: dict, picks: dict) -> str:
    """元素の使用モード: 選んだモード(候補にあれば)、無ければ候補の先頭"""
    c = cand.get(element, [])
    m = picks.get(element)
    return m if m in c else (c[0] if c else "")


def set_rows(book, records: dict, modes: dict) -> list[dict]:
    """セット表示の行: 台帳の Database・ID・subID が同じ行を 1 組にする(同じ試料の同じ箇所を続けて測ったもの。
    セット番号は使わない。ID が空の行は 1 行で 1 組)。平均はせず、元素ごとに使用モードの有効な行の値をそのまま出す。
    その組で使用モードが 2 行以上(重複)・台帳と結果表でモードが違う行の値は出さない。有効な行の無い組は出さない。
    rids は失敗の行も含む組の行すべて(台帳で選んで消せるように)"""
    groups: dict = {}
    for rid, r in book.rows.items():
        groups.setdefault(tuple(keys_of(r)) if r["ID"].strip() else rid, []).append(rid)
    els = UI.VALUES_ELEMENTS
    rows = []
    for rids in groups.values():
        good = [book.rows[x] for x in rids if not book.rows[x]["failed"]]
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
        issues = [UI.VALUES_SET_DUP] * (max(count.values()) > 1) + [UI.VALUES_SET_MISMATCH] * wrong
        issues += [UI.VALUES_SET_WARN.format(warn=UI.LEDGER_WARN[k])
                   for k in dict.fromkeys(k for x in rids for k in book.warn.get(x, []))]
        nums = [text(recs[modes[el]][part][el]) if modes[el] in recs else UI.VALUES_NONE
                for part in ("vals", "errs") for el in els]
        head = [good[0]["ID"], good[0]["subID"], UI.VALUES_SET_JOIN.join(r["No"] for r in good if r["No"].strip()),
                " ".join(UI.VALUES_MODE_SHORT.get(m, m[:3]) for m in count), "・".join(issues) or UI.VALUES_SET_DONE]
        rows.append({"id": f"g{rids[0]}", "cells": head + nums, "tag": "warn" if issues else "", "rids": rids})
    return rows


def values_payload(book, results: ResultsFile, view: str, picks: dict, locked: bool) -> dict:
    """計測値タブの表: view(今の表示)・can_sets・cols(名前の並び)・n_head(先頭の列の数)・rows [{id, cells, tag, rids}]・
    modes(元素 -> 使用モード)・menu(元素 -> 候補のモード)。台帳(book = LedgerBook)の行を、ファイル No で結果表の行と照らす。
    計測中(開いているセットがある間 = live か locked)はセット表示にできず、各行表示にする。
    各行: 開いているセットの行は値を空に(結果表に入る前)、結果表に無い回は「-」。
    セット: set_rows(Database・ID・subID が同じ行を 1 組にする)"""
    records = results.load()
    cand = results.candidates()
    live = book.live_ids()
    busy = bool(live) or locked
    view = "rows" if busy else view
    els = UI.VALUES_ELEMENTS
    modes = {el: mode_of(el, cand, picks) for el in els}
    val_cols = list(els) + [UI.VALUES_ERR.format(el=el) for el in els]
    rows = []
    if view == "rows":
        head, n_cells = UI.VALUES_HEAD, len(els) * 2
        for rid, r in book.rows.items():
            state, turn, tag = book.shown(rid, live)
            rec = records.get(r["No"].strip())
            if tag == "live":
                nums = [""] * n_cells
            elif rec:
                nums = [text(rec["vals"][el]) for el in els] + [text(rec["errs"][el]) for el in els]
            else:
                nums = [UI.VALUES_NONE] * n_cells
            rows.append({"id": rid, "cells": [r["No"], r["モード"], r["ID"], "・".join(x for x in (turn, state) if x)] + nums,
                         "tag": tag, "rids": [rid]})
    else:
        head = UI.VALUES_SET_HEAD
        rows = set_rows(book, records, modes)
    return {"view": view, "can_sets": not busy, "cols": list(head) + val_cols, "n_head": len(head), "rows": rows,
            "modes": modes, "menu": cand}
