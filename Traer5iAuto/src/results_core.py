"""計測値の中身(画面を持たない)。保存先の Results.csv(機器の結果表。このアプリが取り込んだもの)を読み、
ファイル No ごとの元素の値・誤差を返す。計測値タブの表(各行 / セット)の値を作る。

Results.csv は、アプリ(モード)が変わるたびに見出しの行が入り、その後ろの列(元素)の並びが変わる。
見出しの行(先頭が「File #」)が出るたびに見出しを取り替えて読む。値の `< LOD` は "LOD"、空欄・列が無い元素は None。"""
from __future__ import annotations

import csv, io, os

from gui_config import UI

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


def average(recs: list[dict]) -> tuple[dict, dict]:
    """同じモードの回(有効な行)の平均 -> (値, 誤差)。LOD は除いて平均し、数が 1 つも無く LOD があれば LOD。
    誤差は数のあるものの平均。どちらも無ければ None"""
    vals, errs = {}, {}
    for el in UI.VALUES_ELEMENTS:
        nums = [r["vals"][el] for r in recs if isinstance(r["vals"][el], float)]
        vals[el] = sum(nums) / len(nums) if nums else (LOD if any(r["vals"][el] == LOD for r in recs) else None)
        es = [r["errs"][el] for r in recs if isinstance(r["errs"][el], float)]
        errs[el] = sum(es) / len(es) if es else None
    return vals, errs


def text(v) -> str:
    """表の文字: 数 -> 小数 4 桁 / LOD -> 「LOD」/ 無い -> 「-」"""
    return UI.VALUES_LOD if v == LOD else UI.VALUES_NONE if v is None else f"{v:.4f}"


def mode_of(element: str, cand: dict, picks: dict) -> str:
    """元素の使用モード: 選んだモード(候補にあれば)、無ければ候補の先頭"""
    c = cand.get(element, [])
    m = picks.get(element)
    return m if m in c else (c[0] if c else "")


def values_payload(book, results: ResultsFile, view: str, picks: dict, locked: bool) -> dict:
    """計測値タブの表: view(今の表示)・can_sets・cols(名前の並び)・n_head(先頭の列の数)・rows [{id, cells, tag, rids}]・
    modes(元素 -> 使用モード)・menu(元素 -> 候補のモード)。台帳(book = LedgerBook)の行を、ファイル No で結果表の行と照らす。
    計測中(開いているセットがある間 = live か locked)はセット表示にできず、各行表示にする。
    各行: 開いているセットの行は値を空に(結果表に入る前)、結果表に無い回は「-」。
    セット: 有効な行だけを、使用モードごとに平均する(失敗の回は除き、状態に「⚠ n 回失敗」)。セットに入っていない行は出さない"""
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
        groups: dict[int, list[str]] = {}
        for rid, r in book.rows.items():
            if r["turn"] is not None:
                groups.setdefault(r["turn"], []).append(rid)
        for tid, rids in groups.items():
            good = [x for x in rids if not book.rows[x]["failed"]]
            bad = len(rids) - len(good)
            per: dict[str, list] = {}                         # モード -> そのセットの有効な行の結果
            for x in good:
                rec = records.get(book.rows[x]["No"].strip())
                if rec:
                    per.setdefault(book.rows[x]["モード"], []).append(rec)
            avg = {m: average(recs) for m, recs in per.items()}
            counts = " ".join(f"{UI.VALUES_MODE_SHORT.get(m, m[:3])}{len(per[m])}" for m in per if m in modes.values())
            vals = [text(avg[modes[el]][0][el]) if modes[el] in avg else UI.VALUES_NONE for el in els]
            errs = [text(avg[modes[el]][1][el]) if modes[el] in avg else UI.VALUES_NONE for el in els]
            tag = "warn" if any(x in book.warn for x in rids) else "failed" if bad and not good else ""
            state = UI.VALUES_SET_FAILED.format(n=bad) if bad else UI.VALUES_SET_DONE
            rows.append({"id": f"t{tid}", "cells": [UI.VALUES_SET_NAME.format(turn=tid), book.rows[rids[0]]["ID"], state,
                                                     counts or UI.VALUES_NONE] + vals + errs, "tag": tag, "rids": rids})
    return {"view": view, "can_sets": not busy, "cols": list(head) + val_cols, "n_head": len(head), "rows": rows,
            "modes": modes, "menu": cand}
