# -*- coding: utf-8 -*-
"""官方「成績紀錄」籤表本 PDF → 逐場比分 matches[] + 參賽名單 entries[](source=draw)。

為什麼要這支:全國國小盃(338839 / 334198)的 mylivescore API 一直回空,庫裡只有官方
總成績的前四名(115 年連一個人都沒有)。但 documents 裡掛的「成績紀錄_MMDD」**不是成績
總表,是整本籤表樹**(~110 頁、1,600 場),主辦每天把打完的結果填回籤表重新公告。
每個節點都印著場次編號、日期、時間、勝方、逐局比分與比賽分鐘數,而且是向量文字。

版面(以 114 / 115 全國國小盃實測):

    1、男子六年級團體組 63 隊, 62 場, 取四名 (第三名並列)      ← 頁首:組別 + 宣告數 + 取幾名
    六男團資格賽 2-2        日期   12/4   12/4                    ← 每一欄的比賽日期
    33  國立竹科實中 ───┐ Q#17 國立竹科實中                       ← 座位 → 節點(勝方印在右側)
    34  新竹市北區舊社國小┘ 11:40      3-1                         ← 時間在標籤下方、比分在勝方下方

- 樹形是完整二元樹(輪空也有節點),所以「第 c 欄第 i 個節點 = 第 c-1 欄 2i、2i+1」,
  不必沿著線條追。**自我檢查**:每個打完的節點印出來的勝方,必須是它兩個來源之一。
- 一組常拆成「資格賽 16 頁 + 會內賽 4 頁」:資格賽每頁右側印「Q25」,會內賽座位上也印
  「Q25 + 選手」,兩邊必須是同一人(跨頁銜接檢查)。會內賽 4 頁時四強與冠軍戰另畫在
  第 1 頁右上角(「121勝 … #125/#126/#127」);2 頁時冠軍戰 #63 是兩頁共同的最後一欄。
- 勝方印在節點右側、**靠右對齊到下一欄的豎線**,所以一欄的範圍要到下一欄標籤的右緣。
  冠軍戰節點另有兩種擺法(勝方在標籤下一列、或在標籤上方 11pt 而比分與標籤同列)。
- **雙打的勝方只印姓氏縮寫**(「葉/蔡」)。兩隊姓氏剛好相同時改看紅線:勝方那一席的
  底線是紅色填色長方形(fill=(1,0,0))。
- **團體組只有隊名與點數(3-1),沒有隊員**。比分照收(單位查得到),團體賽不產生
  entries(同 scrape_lapgo._draw_entries)。verify_data 認 `bracketSource` 放行這種比分。
- 座位號、單位欄、姓名欄的 x 位置**每頁都不一樣**(團體會內賽的座位號甚至印在單位右邊),
  一律依該頁自己的分布推:座位號 = 最大一群右緣對齊的整數、姓名欄 = 最右一群左對齊起點。
- 長單位名會和姓名黏成一個 word(「啟鑫桃市大溪國小邱計勝」),用 rawdict 的逐字座標
  在姓名欄起點切開;等寬假設會差一格(長單位名是縮小字型)。
- 比分一律「勝方在前」。主辦偶爾多按一個 2(212-16、221-15、19-221),去掉重複的 2
  之後合法才還原;還原不了的勝負照收、比分留空(勝負由籤表樹決定,不靠比分)。
- **未打的節點不放進 matches**(沒有勝負會被 rebuild_index 算進出賽統計)。

驗證(以 114 年最終版):1,599 場解出 1,596 場、跨頁銜接 256/256,由比分推出的
冠亞軍與兩位季軍和官方 pdf 名次 56/56 一致。守門以「組」為單位:形狀、跨頁銜接、
勝方、座位數 = 宣告數 任一項不過,那一組整組不寫。

用法:
    python -X utf8 scripts/parse_bracket_pdf.py --openid 338839            # 只看報告
    python -X utf8 scripts/parse_bracket_pdf.py --openid 338839 --apply    # 寫入
    python -X utf8 scripts/parse_bracket_pdf.py --all --apply              # 月更用(進行中 + 追蹤中)
    python -X utf8 scripts/parse_bracket_pdf.py --backlog                  # 已結束的舊賽事,只看報告
"""
import argparse
import hashlib
import json
import re
import sys
import urllib.parse
import urllib.request
from collections import Counter, OrderedDict, defaultdict
from datetime import date, timedelta
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parent.parent
TOURN_DIR = ROOT / "docs" / "data" / "tournaments"
sys.path.insert(0, str(ROOT / "scripts"))
from scrape import MATCH_KEYS, parse_group_tags                          # noqa: E402
from sources_common import (SRC_MYLIVESCORE, merge_standings,             # noqa: E402
                            norm_group_key, source_of, standings_rank,
                            write_if_changed)

CACHE = ROOT / "inbox" / "bracketpdf"          # inbox 已 gitignore
# 結束後還追多久:主辦常在賽後隔天才補上最後一天的成績(同 fetch_docs 的 60 天)
FOLLOW_DAYS = 60

LABEL = re.compile(r"^Q?#\d+$")
TIME = re.compile(r"^\d{1,2}:\d{2}$")
GAME = re.compile(r"^(\d{1,3})-(\d{1,3})$")
DUR = re.compile(r"^(Ret\.)?\d+'$")
DATE = re.compile(r"^(\d{1,2})/(\d{1,2})$")
SEED = re.compile(r"\[\d+(/\d+)?\]")
QOUT = re.compile(r"^Q\d+$")
INT = re.compile(r"^\d+$")
WINS = re.compile(r"(\d+)勝$")
# 比分列會出現的東西(含主辦打錯的變形),用來把它們跟勝方姓名分開
SCORE_LIKE = re.compile(
    r"^(\d{1,3}\+?-\d{1,3}|\d+'|Ret\.?\S*|DNS|w\.?o\.?|\d{3,4})$", re.I)
WIN_JUNK = ("還有決賽", "第一、二名")
HEADER_RE = re.compile(r"\d+、\s*(\S+?(?:團體組|團體賽|單打|雙打))")
DECLARED_RE = re.compile(r"(\d+)\s*(隊|人|組)\s*[，,]\s*(\d+)\s*場")
OFFICIAL_NAME = re.compile(r"^\S{0,8}?(男子|女子|男生|女生)\S{0,10}?(組|單打|雙打)$")
RED = (1.0, 0.0, 0.0)


# ---------- 小工具 ----------

def yc(w):
    return (w[1] + w[3]) / 2


def clusters(vals, tol):
    out = []
    for v in sorted(vals):
        if out and v - out[-1][-1] <= tol:
            out[-1].append(v)
        else:
            out.append([v])
    return out


def kind_of(group):
    return "team" if "團體" in group else ("doubles" if "雙打" in group else "single")


def group_key(name):
    """「六年級男子單打」「男子六年級單打」→ 同一把鍵;「男子六年級組」=團體組。
    籤表頁首、首頁統計表、官方總成績三處寫法不同,要靠這把鍵對齊到同一個組名,
    否則同一組在 standings 裡會以兩種名字並存,名次被算兩次。"""
    s = (name or "").replace("臺", "台")
    sex = "男" if "男" in s else ("女" if "女" in s else "")
    ev = "雙" if "雙" in s else ("單" if "單" in s else "團")
    core = re.sub(r"男子|女子|男生|女生|男|女|單打|雙打|混合|團體組|團體賽|團體|組", "", s)
    return sex, ev, core


def good_game(a, b):
    hi, lo = max(a, b), min(a, b)
    return (hi == 21 and lo <= 19) or (21 < hi <= 30 and hi - lo == 2) or (hi == 30 and lo == 29)


def fix_game(tok):
    """「21-16」→(21,16)。主辦多按一個 2(212-16、221-15、19-221)時去掉重複的 2,
    還原後合法才採用。回傳 ((勝方分, 敗方分), 是否還原) 或 (None, False)。"""
    m = GAME.match(tok)
    if m and good_game(int(m.group(1)), int(m.group(2))):
        return (int(m.group(1)), int(m.group(2))), False
    for a, b in (("212-", "21-"), ("221-", "21-"), ("-221", "-21"), ("-212", "-21")):
        if a in tok:
            m = GAME.match(tok.replace(a, b, 1))
            if m and good_game(int(m.group(1)), int(m.group(2))):
                return (int(m.group(1)), int(m.group(2))), True
    return None, False


_GLUED = re.compile(r"^(Q?#\d+)(\D.*)$")


def split_labels(ws, chars):
    """勝方隊名太長時會往左溢出、壓到場次標籤上,PDF 把兩者排成同一段文字
    (115 年男五團會內賽「#2市新化國小」,第一輪 16 個節點只認得到 13 個)。
    用逐字座標把開頭的標籤切出來,剩下的當一般文字(就是勝方隊名的後半截,
    團體賽本來就以包含關係比對隊名)。"""
    out = []
    for w in ws:
        m = _GLUED.match(w[4])
        if not m:
            out.append(w)
            continue
        cs = sorted([bb for bb, ch in chars if ch.strip()
                     and w[0] - 1 <= (bb[0] + bb[2]) / 2 <= w[2] + 1
                     and w[1] - 1 <= (bb[1] + bb[3]) / 2 <= w[3] + 1], key=lambda bb: bb[0])
        k = len(m.group(1))
        if len(cs) != len(w[4]):
            out.append(w)
            continue
        out.append((w[0], w[1], cs[k - 1][2], w[3], m.group(1)) + tuple(w[5:]))
        out.append((cs[k][0], w[1], w[2], w[3], m.group(2)) + tuple(w[5:]))
    return out


# ---------- 單頁 ----------

def page_header(ws):
    top = [w for w in ws if w[1] < 95]
    txt = " ".join(w[4] for w in sorted(top, key=lambda w: (round(w[1]), w[0])))
    m = HEADER_RE.search(txt)
    if not m:
        return None
    flat = txt.replace(" ", "")
    d = DECLARED_RE.search(txt)
    take = re.search(r"取([一二三四五六七八])名", flat)
    return {"group": m.group(1),
            "stage": "會內賽" if "會內賽" in txt else ("資格賽" if "資格賽" in txt else None),
            "declared": int(d.group(1)) if d else None,
            "take": take.group(1) if take else None,
            "tied3": "第三名並列" in flat}


def parse_page(p):
    """一頁籤表 → 座位、各欄節點、晉級標記。不是籤表頁回 None。"""
    ws = p.get_text("words")
    hd = page_header(ws)
    if not hd:
        return None
    kind = kind_of(hd["group"])
    # 「日期」列的高度每頁不同(女六團會內賽印在 y=183),取最上面、而且同一列真的有日期的那個
    datew = sorted([w for w in ws if w[4] == "日期" and w[1] < 300
                    and any(DATE.match(v[4]) and abs(yc(v) - yc(w)) < 3 for v in ws)],
                   key=lambda w: w[1])[:1]
    cut = (yc(datew[0]) + 4.5) if datew else 95
    dates = sorted([w for w in ws if DATE.match(w[4]) and datew and abs(yc(w) - yc(datew[0])) < 3],
                   key=lambda w: w[0])
    chars = [(c["bbox"], c["c"]) for b in p.get_text("rawdict")["blocks"]
             for ln in b.get("lines", []) for s in ln["spans"] for c in s["chars"]]
    body = split_labels([w for w in ws if yc(w) > cut], chars)
    vreds = []          # 紅色的豎線段(節點的連接線,勝方那半段是紅的)
    for d in p.get_drawings():
        f = d.get("fill")
        if f and tuple(round(x, 2) for x in f) == RED:
            for it in d["items"]:
                if it[0] == "re" and it[1].width < 3 <= it[1].height:
                    vreds.append(it[1])

    # 四強小籤表(會內賽第 1 頁右上角):「121勝」那一塊
    winw = [w for w in body if WINS.search(w[4])]
    mini_box = None
    if winw:
        mini_box = (min(w[0] for w in winw) - 2, min(w[1] for w in winw) - 6,
                    max(w[3] for w in winw) + 12)

    def in_mini(w):
        return bool(mini_box) and mini_box[0] <= w[0] and mini_box[1] <= w[1] <= mini_box[2]

    labels = [w for w in body if LABEL.match(w[4]) and not in_mini(w)]
    mini_labels = [w for w in body if LABEL.match(w[4]) and in_mini(w)]
    out = dict(hd, kind=kind, seats=[], cols=[], outs=[], mini=None, problem=None)
    if not labels:
        out["problem"] = "找不到場次標籤"
        return out
    first_label_x = min(w[0] for w in labels)

    # 座位號:標籤欄左邊、右緣對齊的最大一群整數;「Bye N」的 N 不算
    bye_nums = set()
    for w in body:
        if w[4] == "Bye":
            for v in body:
                if INT.match(v[4]) and abs(yc(v) - yc(w)) < 2 and 0 <= v[0] - w[2] < 8:
                    bye_nums.add(id(v))
    ints = [w for w in body if INT.match(w[4]) and w[2] < first_label_x - 2 and id(w) not in bye_nums]
    if not ints:
        out["problem"] = "找不到座位號"
        return out
    best = max(clusters([round(w[2]) for w in ints], 10), key=len)
    seats = sorted([w for w in ints if min(best) - 0.5 <= round(w[2]) <= max(best) + 0.5],
                   key=lambda w: w[1])
    seat_ids = {id(w) for w in seats}
    rows_all = [w for w in body if w[0] < first_label_x - 2 and id(w) not in seat_ids
                and not LABEL.match(w[4]) and not TIME.match(w[4]) and not in_mini(w)]

    name_x = None
    if kind != "team":
        cand = [w for w in rows_all if not QOUT.match(w[4]) and not SEED.fullmatch(w[4])
                and id(w) not in bye_nums]
        byes = [w for w in cand if w[4] == "Bye"]
        if byes:
            name_x = min(w[0] for w in byes) - 4         # 「Bye」就印在姓名欄
        else:
            cl = [c for c in clusters([round(w[0]) for w in cand], 12)
                  if len(c) >= max(3, len(seats) * 0.25)]
            if len(cl) >= 2:
                name_x = min(cl[-1]) - 4

    def split_word(w):
        if name_x is None or not (w[0] < name_x < w[2] - 4):
            return [w]
        cs = sorted([(bb, ch) for bb, ch in chars
                     if w[0] - 1 <= (bb[0] + bb[2]) / 2 <= w[2] + 1
                     and w[1] - 1 <= (bb[1] + bb[3]) / 2 <= w[3] + 1 and ch.strip()],
                    key=lambda t: t[0][0])
        left = "".join(ch for bb, ch in cs if bb[0] < name_x)
        right = "".join(ch for bb, ch in cs if bb[0] >= name_x)
        if not left or not right or left + right != w[4].replace(" ", ""):
            return [w]
        return [(w[0], w[1], name_x - 1, w[3], left), (name_x, w[1], w[2], w[3], right)]

    prev_y = cut
    for s in seats:
        y = yc(s)
        # 雙打一席兩列:上一個座位號到這個座位號之間的列都屬於這一席
        lo = prev_y + 4.5 if kind == "doubles" else y - 4.5
        prev_y = y
        lines = OrderedDict()
        qtag, is_bye = None, False
        for w in sorted([w for w in rows_all if lo < yc(w) <= y + 4.5],
                        key=lambda w: (round(yc(w)), w[0])):
            if w[4] == "Bye":
                is_bye = True
            elif id(w) in bye_nums or SEED.fullmatch(w[4]):
                continue
            elif QOUT.match(w[4]):
                qtag = w[4]
            else:
                for v in split_word(w):
                    lines.setdefault(round(yc(w)), []).append(v)
        names, units = [], []
        for ln in lines.values():
            if name_x is None:
                u = SEED.sub("", "".join(w[4] for w in ln)).strip()
                if u:
                    units.append(u)
            else:
                nm = SEED.sub("", "".join(w[4] for w in ln if w[0] >= name_x)).strip()
                u = "".join(w[4] for w in ln if w[0] < name_x).strip()
                if nm:
                    names.append(nm)
                if u:
                    units.append(u)
        out["seats"].append({"no": int(s[4]), "line_y": s[3], "bye": is_bye or not (names or units),
                             "names": names, "units": units, "q": qtag})

    colx = [(min(c), max(c)) for c in clusters([w[2] for w in labels], 12)]

    def col_of(w):
        for i, (a, b) in enumerate(colx):
            if a - 3 <= w[2] <= b + 3:
                return i

    def date_near(x):
        if not dates:
            return ""
        return min(dates, key=lambda w: abs((w[0] + w[2]) / 2 - x))[4]

    def node_info(w, right_bound, next_dy):
        ly = yc(w)
        region = [v for v in body if w[2] - 1 <= v[0] < right_bound and v is not w
                  and not LABEL.match(v[4]) and (in_mini(w) or not in_mini(v))]

        def is_name(v):
            return not (SCORE_LIKE.match(v[4]) or TIME.match(v[4]) or QOUT.match(v[4])
                        or DATE.match(v[4]) or WINS.search(v[4]) or v[4] in WIN_JUNK)

        lim = min(24, next_dy - 3)
        win = [v for v in region if -9 <= yc(v) - ly <= 2.5 and is_name(v)]
        below = [v for v in region if 2.5 < yc(v) - ly <= lim and SCORE_LIKE.match(v[4])]
        if below:
            y0 = min(yc(v) for v in below)
            below = [v for v in below if yc(v) - y0 < 3]
        if not win:
            # 冠軍戰 #63 的一種擺法:勝方在標籤下一列(跟時間同列),比分再下一列
            nb = [v for v in region if 2.5 < yc(v) - ly <= min(14, lim) and is_name(v)]
            if nb:
                y0 = min(yc(v) for v in nb)
                win = [v for v in nb if yc(v) - y0 < 3]
                sc = [v for v in region if 2.5 < yc(v) - y0 <= 14 and SCORE_LIKE.match(v[4])]
                if sc:
                    y1 = min(yc(v) for v in sc)
                    below = [v for v in sc if yc(v) - y1 < 3]
        if not win:
            # 另一種:勝方在標籤上方約 11pt,比分與標籤同列
            up = [v for v in region if -14 <= yc(v) - ly < -9 and is_name(v)]
            if up:
                win = up
                below = [v for v in region if abs(yc(v) - ly) <= 2.5 and SCORE_LIKE.match(v[4])] or below
        wtxt = SEED.sub("", "".join(v[4] for v in sorted(win, key=lambda v: v[0])))
        for j in WIN_JUNK:
            wtxt = wtxt.replace(j, "")
        toks = [v[4] for v in sorted(below, key=lambda v: v[0])]
        tm = [v for v in body if TIME.match(v[4]) and abs(v[2] - w[2]) < 8 and 0 < yc(v) - ly <= lim]
        return {"id": w[4], "label_x": w[2], "line_y": w[3], "winner": wtxt.strip(), "score": toks,
                "time": min(tm, key=yc)[4] if tm else "", "date": date_near(w[2])}

    by_col = defaultdict(list)
    for w in labels:
        by_col[col_of(w)].append(w)
    for c in sorted(by_col):
        rb = colx[c + 1][1] + 3 if c + 1 < len(colx) else 9e9
        col = sorted(by_col[c], key=lambda w: w[1])
        out["cols"].append([node_info(w, rb, (yc(col[i + 1]) - yc(w)) if i + 1 < len(col) else 99)
                            for i, w in enumerate(col)])
    out["outs"] = [w[4] for w in sorted([w for w in body if QOUT.match(w[4]) and w[0] > colx[-1][1]
                                         and not in_mini(w)], key=lambda w: w[1])]
    if mini_labels:
        ml = sorted(mini_labels, key=lambda w: w[0])
        first = max(clusters([w[2] for w in ml], 8)[0])
        out["mini"] = {
            "semis": [node_info(w, 9e9, 99) for w in sorted([w for w in ml if w[2] <= first + 1],
                                                              key=lambda w: w[1])],
            "final": [node_info(w, 9e9, 99) for w in ml if w[2] > first + 1],
            "slots": [int(WINS.search(w[4]).group(1)) for w in sorted(winw, key=lambda w: w[1])]}
    out["vreds"] = vreds
    return out


def red_winner(vreds, nd, a, b):
    """雙打勝方只印姓氏縮寫、兩隊同姓時判不出來,改看紅線。

    紅線的意思是「贏了上一場」:座位底線與上一場的輸出線,兩條進線**都可能是紅的**
    (後面幾輪兩方都是贏上來的),不能拿來判這一場。分出這一場勝負的是節點的**豎線**:
    從勝方進線到本場輸出線的那半段是紅的。ya/yb 是兩方進線所在文字的底緣,
    ym 是本場標籤的底緣(輸出線就貼在下面)。
    """
    vx = nd["label_x"] + 2.7
    ya, yb, ym = a.get("line_y"), b.get("line_y"), nd["line_y"]
    if ya is None or yb is None or not (ya < ym < yb):
        return None
    segs = [r for r in vreds if abs((r.x0 + r.x1) / 2 - vx) < 3]

    def cover(lo, hi):
        tot = sum(max(0.0, min(r.y1, hi) - max(r.y0, lo)) for r in segs)
        return tot / max(hi - lo, 1e-6)

    ca, cb = cover(ya + 3, ym - 1), cover(ym + 3, yb - 1)
    if ca > 0.6 and cb < 0.2:
        return "A"
    if cb > 0.6 and ca < 0.2:
        return "B"
    return None


# ---------- 整本 ----------

def official_names(doc, upto):
    """首頁統計表的「項目」欄(男子六年級組、女子五年級單打…)是官方組名,
    之後的總成績也用這套寫法 → 組名一律對齊到這裡,parse_result_pdf 才對得起來。"""
    names = []
    for i in range(min(upto, doc.page_count)):
        for w in doc[i].get_text("words"):
            if OFFICIAL_NAME.match(w[4]) and w[4] not in names:
                names.append(w[4])
    return names


class Side(dict):
    """比賽的一方:{names, units, line_y}。pending=尚未產生(上一場還沒打)。"""


def side_of(seat):
    return Side(names=seat["names"], units=seat["units"], line_y=seat["line_y"])


PENDING = Side(pending=True)


def side_key(s, kind):
    return tuple(sorted(s["names"])) if kind != "team" else ("".join(s["units"]),)


def who_won(wtxt, a, b, kind):
    def ok(side):
        if kind == "team":
            u = "".join(side["units"])
            return bool(wtxt) and (wtxt == u or (len(wtxt) >= 3 and (wtxt in u or u in wtxt)))
        if kind == "doubles":
            return len(side["names"]) == 2 and "/".join(n[0] for n in side["names"]) == wtxt
        return wtxt in side["names"]
    oa, ob = ok(a), ok(b)
    return "A" if oa and not ob else "B" if ob and not oa else "?" if oa and ob else None


def unit_text(units):
    """雙打兩列的單位:同校就一個,跨校用全形斜線並列(既有比分資料的寫法)。"""
    uniq = list(dict.fromkeys(u for u in units if u))
    return "／".join(uniq)


class Book:
    def __init__(self, doc, t):
        self.t = t
        self.year = int((t.get("dateStart") or "0")[:4] or 0)
        self.month0 = int((t.get("dateStart") or "0000-00")[5:7] or 0)
        self.venue = t.get("venue") or ""
        self.pages = []
        first = None
        for i, p in enumerate(doc):
            r = parse_page(p)
            if r is None:
                continue
            if first is None:
                first = i
            r["pno"] = i + 1
            self.pages.append(r)
        self.official = official_names(doc, first if first is not None else 0)
        self.groups = OrderedDict()
        for r in self.pages:
            self.groups.setdefault(r["group"], []).append(r)
        self.stats = Counter()
        self.red_check = Counter()

    # -- 組名 --
    def canon(self, gname):
        """籤表頁首的組名 → 賽事既有組名 > 首頁統計表的官方組名 > 頁首原文。"""
        k = group_key(gname)
        for pool in ([g.get("name") for g in self.t.get("groups") or []]
                     + [s.get("group") for s in self.t.get("standings") or []],
                     self.official):
            hit = list(dict.fromkeys(n for n in pool if n and group_key(n) == k))
            if len(hit) == 1:
                return hit[0]
        return gname

    def iso(self, md):
        m = DATE.match(md or "")
        if not m or not self.year:
            return ""
        mo, d = int(m.group(1)), int(m.group(2))
        y = self.year + (1 if self.month0 and mo < self.month0 - 6 else 0)
        return f"{y:04d}-{mo:02d}-{d:02d}"

    # -- 一組 --
    def build_group(self, gname, pages):
        kind = kind_of(gname)
        res = {"group": gname, "kind": kind, "matches": [], "entrants": [], "problems": [],
               "warnings": [], "declared": next((p["declared"] for p in pages if p["declared"]), None),
               "take": next((p["take"] for p in pages if p["take"]), None),
               "tied3": any(p["tied3"] for p in pages), "unplayed": 0, "played": 0}
        for p in pages:
            if p["problem"]:
                res["problems"].append(f"p{p['pno']} {p['problem']}")
            # 頁首的「資格賽/會內賽」字樣不可靠:會內賽 4-1 偶爾只寫「五男單」,115 年五女雙的
            # 資格賽頁整頁沒印「資格賽」。結構才可靠 —— 資格賽頁右側印晉級標記(Q25)、
            # 座位上沒有 Q;會內賽頁反過來。兩者都沒有(一頁打完的小組別)就是會內賽。
            if p["stage"] == "資格賽" or (p["outs"] and not any(s["q"] for s in p["seats"])):
                p["main"] = False
            else:
                p["main"] = True
        main_pages = [p for p in pages if p["main"] and not p["problem"]]
        n_main = sum(len(p["seats"]) for p in main_pages)
        if n_main & (n_main - 1):
            res["problems"].append(f"會內賽座位數 {n_main} 不是 2 的次方")
        q_out, q_in = {}, {}
        page_winners, finals, cross = [], {}, []
        mini = None

        def record(nd, a, b, who, mtype, pno):
            m = self.make_match(gname, kind, nd, a, b, who, mtype, res)
            res["matches"].append(m)
            res["played"] += 1

        for p in pages:
            if p["problem"]:
                continue
            sides = []
            for s in p["seats"]:
                if s["q"] and p["main"]:
                    if s["names"] or s["units"]:
                        sd = side_of(s)
                        q_in[s["q"]] = sd
                        sides.append(sd)
                    else:
                        sides.append(PENDING)        # 資格賽還沒打完,這一席空著
                    continue
                if s["bye"]:
                    sides.append(None)
                    continue
                sd = side_of(s)
                sides.append(sd)
                res["entrants"].append(s)
            prev = sides
            for c, col in enumerate(p["cols"]):
                if len(col) == 1 and len(prev) == 1 and c == len(p["cols"]) - 1 and c > 0:
                    cross.append(col[0])             # 兩頁共用的冠軍戰
                    break
                if len(prev) != 2 * len(col):
                    res["problems"].append(f"p{p['pno']} 第{c}欄 {len(col)} 個節點 vs 上一層 {len(prev)}")
                    prev = None
                    break
                rsize = n_main >> c if p["main"] else 0
                mtype = f"R{rsize}" if p["main"] and rsize >= 2 else "資格賽"
                nxt = []
                for i, nd in enumerate(col):
                    a, b = prev[2 * i], prev[2 * i + 1]
                    if a is None or b is None:
                        nxt.append(a or b)           # 輪空
                        continue
                    if a.get("pending") or b.get("pending") or not nd["winner"]:
                        if not (a.get("pending") or b.get("pending")):
                            res["unplayed"] += 1
                        nxt.append(PENDING)
                        continue
                    who = who_won(nd["winner"], a, b, kind)
                    rw = red_winner(p["vreds"], nd, a, b)
                    if who in ("A", "B") and rw:
                        self.red_check["agree" if rw == who else "disagree"] += 1
                    if who == "?" and rw:
                        who = rw
                        res["warnings"].append(f"{nd['id']} 勝方「{nd['winner']}」兩隊同姓,依紅線判定")
                    if who not in ("A", "B"):
                        res["problems" if who is None else "warnings"].append(
                            f"p{p['pno']} {nd['id']} 勝方「{nd['winner']}」對不上 "
                            f"{a['names'] or a['units']} / {b['names'] or b['units']}")
                        nxt.append(PENDING)
                        continue
                    record(nd, a, b, who, mtype, p["pno"])
                    w = Side(a if who == "A" else b)
                    w["line_y"], w["from_x"] = nd["line_y"], nd["label_x"]
                    nxt.append(w)
                prev = nxt
            if prev is None:
                continue
            if not p["main"] and p["outs"]:
                if len(p["outs"]) == len(prev):
                    q_out.update(zip(p["outs"], prev))
                else:
                    res["problems"].append(f"p{p['pno']} 晉級標記 {len(p['outs'])} 個 vs 最後一層 {len(prev)}")
            if p["main"] and len(prev) == 1:
                if p["mini"] is None:
                    page_winners.append(prev[0])
                if p["cols"]:
                    finals[p["cols"][-1][-1]["id"]] = prev[0]
            if p["mini"]:
                mini = p["mini"]

        # 資格賽產出 vs 會內賽座位
        for q, sd in q_in.items():
            src = q_out.get(q)
            if src is None:
                res["problems"].append(f"跨頁 {q}:資格賽找不到")
            elif src.get("pending"):
                res["warnings"].append(f"跨頁 {q}:資格賽尚未打完,會內賽卻已填人")
            elif side_key(src, kind) != side_key(sd, kind):
                res["problems"].append(f"跨頁 {q}:資格賽 {src['names'] or src['units']} ≠ 會內賽 {sd['names'] or sd['units']}")
            else:
                self.stats["q_link_ok"] += 1

        # 兩頁共用的冠軍戰:兩頁各畫一次,勝方只印在其中一頁
        if cross:
            nd = next((x for x in cross if x["winner"]), cross[0])
            if len(page_winners) == 2:
                a, b = page_winners
                if a.get("pending") or b.get("pending") or not nd["winner"]:
                    res["unplayed"] += 0 if (a.get("pending") or b.get("pending")) else 1
                else:
                    who = who_won(nd["winner"], a, b, kind)
                    if who in ("A", "B"):
                        record(nd, a, b, who, "R2", None)
                    else:
                        res["problems"].append(f"冠軍戰 {nd['id']} 勝方「{nd['winner']}」對不上")
            else:
                res["problems"].append(f"冠軍戰 {nd['id']}:會內賽頁冠軍 {len(page_winners)} 位(應為 2)")

        # 四強小籤表
        if mini:
            slots = [finals.get(f"#{n}") for n in mini["slots"]]
            semi_w = []
            for k, nd in enumerate(mini["semis"]):
                a, b = (slots[2 * k], slots[2 * k + 1]) if len(slots) >= 2 * k + 2 else (None, None)
                if a is None or b is None:
                    res["problems"].append(f"四強 {nd['id']}:找不到 {mini['slots']} 的分頁冠軍")
                    semi_w.append(PENDING)
                    continue
                if a.get("pending") or b.get("pending") or not nd["winner"]:
                    semi_w.append(PENDING)
                    continue
                who = who_won(nd["winner"], a, b, kind)
                if who not in ("A", "B"):
                    res["problems"].append(f"四強 {nd['id']} 勝方「{nd['winner']}」對不上")
                    semi_w.append(PENDING)
                    continue
                record(nd, a, b, who, "R4", None)
                semi_w.append(a if who == "A" else b)
            for nd in mini["final"]:
                a, b = (semi_w + [PENDING, PENDING])[:2]
                if a.get("pending") or b.get("pending") or not nd["winner"]:
                    continue
                who = who_won(nd["winner"], a, b, kind)
                if who in ("A", "B"):
                    record(nd, a, b, who, "R2", None)
                else:
                    res["problems"].append(f"冠軍戰 {nd['id']} 勝方「{nd['winner']}」對不上")

        n_ent = len(res["entrants"])
        if res["declared"] and n_ent != res["declared"]:
            res["problems"].append(f"座位 {n_ent} 席 vs 宣告 {res['declared']}")
        return res

    def make_match(self, gname, kind, nd, a, b, who, mtype, res):
        loser = "B" if who == "A" else "A"
        toks = [x for x in nd["score"] if not DUR.match(x)]
        wo = any(re.match(r"w\.?o", x, re.I) for x in toks) or "DNS" in toks
        ret = any(x.lower().startswith("ret") for x in nd["score"])
        mem = {"A": "/".join(a["names"]), "B": "/".join(b["names"])}
        m = {"groupName": gname, "match": nd["id"], "date": self.iso(nd["date"]), "time": nd["time"],
             "teamA": unit_text(a["units"]), "teamB": unit_text(b["units"]), "matchtype": mtype,
             "stadium": self.venue, "winner": who, "Asidescore": "", "Bsidescore": "", "abstain": "",
             "HeadGroup": {"team": "團體", "doubles": "雙打", "single": "單打"}[kind], "scoreinfo": []}

        def put(wv, lv):
            m[f"{who}sidescore"], m[f"{loser}sidescore"] = str(wv), str(lv)

        if wo:
            m["abstain"] = f"{loser}:棄權"
            m[f"{loser}sidescore"] = "棄"
            if kind != "team":
                m["scoreinfo"].append({"round": "1", "memberA": mem["A"], "memberB": mem["B"],
                                       "scoreA": "棄" if loser == "A" else "",
                                       "scoreB": "棄" if loser == "B" else ""})
            self.stats["wo"] += 1
            return m
        if kind == "team":
            g = GAME.match(toks[0]) if len(toks) == 1 else None
            if g and int(g.group(1)) > int(g.group(2)):
                put(g.group(1), g.group(2))
                self.stats["score_ok"] += 1
            else:
                self.stats["score_bad"] += 1
                res["warnings"].append(f"{nd['id']} 團體比分讀不出:{nd['score']}")
            return m
        games, fixed, bad = [], 0, []
        for x in toks:
            if ret and not GAME.match(x):
                continue
            g, was = fix_game(x)
            if g is None and ret:
                gm = GAME.match(x)            # 傷退那一局本來就不完整(6-6)
                g = (int(gm.group(1)), int(gm.group(2))) if gm else None
            if g is None:
                bad.append(x)
            else:
                games.append(g)
                fixed += was
        ok = games and not bad and (ret or 2 <= len(games) <= 3)
        if ok and not ret and sum(1 for x, y in games if x > y) <= len(games) / 2:
            ok = False
            bad.append("勝方局數不過半")
        if ok:
            for i, (wv, lv) in enumerate(games, 1):
                sa, sb = (wv, lv) if who == "A" else (lv, wv)
                m["scoreinfo"].append({"round": str(i), "memberA": mem["A"], "memberB": mem["B"],
                                       "scoreA": str(sa), "scoreB": str(sb)})
            put(sum(1 for x, y in games if x > y), sum(1 for x, y in games if x < y))
            if ret:
                m["abstain"] = f"{loser}:傷棄"
                self.stats["ret"] += 1
            self.stats["score_fixed" if fixed else "score_ok"] += 1
        else:
            # 勝負由籤表樹決定、照收;比分讀不出就留空,但要留一列帶姓名的 scoreinfo
            # (選手名只存在於 scoreinfo,整列略過會讓兩位選手在這場憑空消失)
            m["scoreinfo"].append({"round": "1", "memberA": mem["A"], "memberB": mem["B"],
                                   "scoreA": "", "scoreB": ""})
            self.stats["score_bad"] += 1
            res["warnings"].append(f"{nd['id']} 比分讀不出,只收勝負:{nd['score']}")
        return m

    def build(self):
        out = []
        for g, pages in self.groups.items():
            r = self.build_group(g, pages)
            r["canon"] = self.canon(g)
            for m in r["matches"]:
                m["groupName"] = r["canon"]
            out.append(r)
        return out


# ---------- 名次(依頁首規則) ----------

def derive_from_rule(r):
    """頁首寫著「取四名 (第三名並列)」→ 冠軍戰勝方 1、敗方 2、四強兩位敗方並列 3。
    規則來自官方頁首,不是猜的;只寫 derived,官方總成績(pdf)上線後由 merge_standings 蓋掉。
    取三名/取四名卻沒寫並列 = 有三四名戰,這裡不推(籤表本沒畫那一場)。"""
    rows = []
    finals = [m for m in r["matches"] if m["matchtype"] == "R2"]
    if len(finals) != 1:
        return rows

    def entry(m, side, rank):
        names = [n for n in (m["scoreinfo"][0]["member" + side] if m["scoreinfo"] else "").split("/") if n]
        unit = m["team" + side]
        e = {"group": r["canon"], "rank": rank, "unit": unit, "members": names, "source": "derived"}
        us = unit.split("／")
        if len(names) > 1 and len(us) == len(names):
            e["memberUnits"] = us
        return e

    f = finals[0]
    w, l = f["winner"], ("B" if f["winner"] == "A" else "A")
    rows += [entry(f, w, 1), entry(f, l, 2)]
    if r["take"] in ("三", "四") and r["tied3"]:
        for m in r["matches"]:
            if m["matchtype"] == "R4":
                rows.append(entry(m, "B" if m["winner"] == "A" else "A", 3))
    return rows


# ---------- 文件 ----------

def bracket_doc(t):
    """要讀的那份籤表本:最新的「成績紀錄」;還沒有成績時退回最新的「賽程表」
    (同一本、只是還沒填結果,一樣可以先收參賽名單)。"""
    docs = [d for d in t.get("documents") or [] if (d.get("url") or "").lower().endswith(".pdf")]
    res = sorted([d for d in docs if "成績" in (d.get("title") or "")],
                 key=lambda d: d.get("date") or "", reverse=True)
    sch = sorted([d for d in docs if re.search(r"賽程表|籤表", d.get("title") or "")],
                 key=lambda d: d.get("date") or "", reverse=True)
    return (res or sch or [None])[0]


def fetch_pdf(openid, url):
    CACHE.mkdir(parents=True, exist_ok=True)
    tag = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    p = CACHE / f"{openid}-{tag}.pdf"
    if p.exists() and p.stat().st_size > 1024:
        return p.read_bytes()
    req = urllib.request.Request(urllib.parse.quote(url, safe=":/%?=&"))
    req.add_header("User-Agent", "Mozilla/5.0 (badminton-db parse_bracket_pdf)")
    with urllib.request.urlopen(req, timeout=120) as res:
        data = res.read()
    p.write_bytes(data)
    return data


# ---------- 單場賽事 ----------

def process(openid, apply=False, force=False):
    path = TOURN_DIR / f"{openid}.json"
    if not path.exists():
        return {"openid": openid, "status": "查無此賽事"}
    t = json.loads(path.read_text(encoding="utf-8"))
    existing = json.loads(path.read_text(encoding="utf-8"))
    base = {"openid": openid, "name": t.get("name")}
    if t.get("matches") and not t.get("bracketSource"):
        return dict(base, status="已有 API 比分,不讀籤表")
    doc_meta = bracket_doc(t)
    if not doc_meta:
        return dict(base, status="沒有成績紀錄/賽程表 PDF")
    url = doc_meta["url"]
    if (not force and (t.get("bracketSource") or {}).get("url") == url):
        return dict(base, status="這一版已經解析過")
    try:
        doc = fitz.open(stream=fetch_pdf(openid, url), filetype="pdf")
    except Exception as exc:                                      # noqa: BLE001
        return dict(base, status=f"PDF 讀取失敗:{exc}")
    book = Book(doc, t)
    if not book.pages:
        return dict(base, status="不是籤表本", title=doc_meta.get("title"))
    groups = book.build()
    good = [r for r in groups if not r["problems"]]
    res = dict(base, status="OK" if good else "不收", title=doc_meta.get("title"),
               groups=groups, stats=dict(book.stats), red=dict(book.red_check),
               matches=sum(len(r["matches"]) for r in good),
               entrants=sum(len(r["entrants"]) for r in good))
    if not good or not apply:
        return res

    matches = [m for r in good for m in r["matches"]]
    matches.sort(key=lambda m: (m["date"], m["time"], m["groupName"],
                                int(re.sub(r"\D", "", m["match"]) or 0)))
    assert all(list(m)[:len(MATCH_KEYS)] == list(MATCH_KEYS) for m in matches)
    entries, n_seats, n_decl = [], 0, 0
    for r in good:
        if r["kind"] == "team":
            continue                      # 團體組席位只有隊名,登錄不了任何選手
        n_seats += len(r["entrants"])
        n_decl += r["declared"] or len(r["entrants"])
        for s in r["entrants"]:
            # 跨校雙打拆成每人各自的單位,否則單位頁多出「甲校／乙校」假單位
            if len(s["names"]) > 1 and len(s["units"]) == len(s["names"]) and len(set(s["units"])) > 1:
                entries += [{"group": r["canon"], "unit": u, "members": [n], "source": "draw"}
                            for u, n in zip(s["units"], s["names"])]
            elif s["names"]:
                entries.append({"group": r["canon"], "unit": unit_text(s["units"]),
                                "members": s["names"], "source": "draw"})
    old_draw = [e for e in t.get("entries") or [] if e.get("source") == "draw"]
    if old_draw and not t.get("bracketSource"):
        res["warnings"] = ["已有其他來源的籤表名單,entries 不動"]
    else:
        t["entries"] = [e for e in t.get("entries") or [] if e.get("source") != "draw"] + entries
        t["entriesCoverage"] = round(n_seats / n_decl, 4) if n_decl else None
    t["matches"] = matches

    have = {g.get("name") for g in t.get("groups") or []}
    for r in good:
        if r["canon"] not in have:
            head = {"team": "團體", "doubles": "雙打", "single": "單打"}[r["kind"]]
            t.setdefault("groups", []).append({"id": "", "name": r["canon"],
                                               "tags": parse_group_tags(r["canon"], head),
                                               "drawUrl": None})
            have.add(r["canon"])
    # 已有官方名次(pdf/official/ocr)的組不推;名字沒對齊時這道也擋得住兩套並存
    strong = {norm_group_key(s.get("group")) for s in t.get("standings") or []
              if standings_rank(s.get("source")) > standings_rank("derived")}
    derived = [row for r in good if norm_group_key(r["canon"]) not in strong
               for row in derive_from_rule(r)]
    t["standings"] = merge_standings(t.get("standings") or [], derived)
    t["bracketSource"] = {"url": url, "title": doc_meta.get("title"), "date": doc_meta.get("date")}
    res["applied"] = write_if_changed(path, t, existing)
    return res


# ---------- 目標 ----------

def candidates(backlog=False):
    """沒有 API 比分、卻掛著成績紀錄/賽程表 PDF 的賽事。

    月更(預設)只處理**還沒打完**的,以及已經開始追、結束未滿 FOLLOW_DAYS 天的
    (最後一天的成績常在賽後隔天才公告)。已結束很久的舊賽事要用 --openid 指定,
    或 --backlog 看報告:那批多半已有官方總成績名次,要不要補逐場比分是使用者的決定。
    """
    today = date.today().isoformat()
    cutoff = (date.today() - timedelta(days=FOLLOW_DAYS)).isoformat()
    out = []
    for p in sorted(TOURN_DIR.glob("*.json")):
        t = json.loads(p.read_text(encoding="utf-8"))
        if source_of(t) != SRC_MYLIVESCORE:
            continue
        if t.get("matches") and not t.get("bracketSource"):
            continue
        if not bracket_doc(t):
            continue
        end = t.get("dateEnd") or t.get("dateStart") or ""
        live = end >= today or (t.get("status") != "finished" and end in ("", "0000-00-00"))
        follow = bool(t.get("bracketSource")) and end >= cutoff
        if backlog != (live or follow):
            out.append(p.stem)
    return out


def report(r, head):
    name = (r.get("name") or "")[:26]
    if r["status"] not in ("OK", "不收"):
        print(f"{head}  {r['openid']:<10} {r['status']}  {name}")
        return
    gs = r["groups"]
    ok = [g for g in gs if not g["problems"]]
    print(f"{head}{' ' if r['status'] == 'OK' else '!'} {r['openid']:<10} {len(ok)}/{len(gs)} 組  "
          f"已打完 {r['matches']} 場  參賽 {r['entrants']} 席  {name}")
    print(f"        《{(r.get('title') or '')[-30:]}》 {r['stats']}  紅線比對 {r['red']}")
    for g in gs:
        decl = g["declared"]
        flag = "  " if not g["problems"] else "✘ "
        print(f"        {flag}{g['canon']:<10} 座位 {len(g['entrants']):>4}/{decl}  "
              f"已打完 {g['played']:>4}  未打 {g['unplayed']:>4}")
        for msg in g["problems"][:4]:
            print(f"            [不收] {msg}")
        for msg in g["warnings"][:3]:
            print(f"            [注意] {msg}")
        if len(g["warnings"]) > 3:
            print(f"            [注意] …另有 {len(g['warnings']) - 3} 筆")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--openid")
    ap.add_argument("--all", action="store_true", help="月更:進行中與追蹤中的賽事")
    ap.add_argument("--backlog", action="store_true", help="已結束的舊賽事(預設只看報告)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--force", action="store_true", help="同一版 PDF 也重新解析")
    args = ap.parse_args()
    targets = ([args.openid] if args.openid else
               candidates(backlog=True) if args.backlog else
               candidates() if args.all else None)
    if targets is None:
        ap.error("需要 --openid、--all 或 --backlog")
    wrote = 0
    for i, oid in enumerate(targets, 1):
        r = process(oid, apply=args.apply, force=args.force)
        report(r, f"[{i}/{len(targets)}]")
        wrote += 1 if r.get("applied") else 0
    if not targets:
        print("沒有符合條件的賽事")
    if args.apply:
        print(f"\n已寫入 {wrote} 場 → 接著跑 python scripts/rebuild_index.py")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
