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
import statistics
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
# 日期偶爾帶註記:「10/26(順延)」(299324 颱風順延)。不認的話整列日期都抓不到,
# 切線退回預設高度,把第 1 號座位切掉。
DATE = re.compile(r"^(\d{1,2})/(\d{1,2})(?:[(（][^)）]*[)）])?$")
SEED = re.compile(r"\[\d+(/\d+)?\]")
QOUT = re.compile(r"^Q\d+$")
INT = re.compile(r"^\d+$")
WINS = re.compile(r"(\d+)勝$")
# 小籤的名額:「121勝」= 第 121 場的勝方、「29敗」= 第 29 場的敗方(取八名的名次賽頁)
SLOT = re.compile(r"(\d+)(勝|敗)$")
# 同名選手的區別註記:「洪采璿(大墩)」(251115)。存進去就是搜不到的名字;
# 勝方欄只印「洪采璿」,不剝也對不上
# 右括號被欄寬截掉時只剩「李承祐(西」(285270),同樣是註記
NOTE = re.compile(r"[(（][一-鿿]{1,4}(?:[)）]|$)")
# 名次賽節點旁印的「第1、2名」「第3、4名」不是勝方姓名
PLACE_NOTE = re.compile(r"第[\d一二三四五六七八九十]+、[\d一二三四五六七八九十]+名")
# 罕用字後面的注音:「古子頊(ㄒㄩˋ)」「王姮(ㄏㄥˊ)又」(299324)。會內賽那頁欄寬較窄,
# 常被截成「王姮(ㄏㄥ」—— 右括號與後面的字都不見了,所以括號可以沒收尾。
BOPOMOFO = re.compile(r"[(（][\u3100-\u312F\u31A0-\u31BF\u02C7\u02CA\u02CB\u02D9]+(?:[)）]|$)")
# 比分列會出現的東西(含主辦打錯的變形),用來把它們跟勝方姓名分開
SCORE_LIKE = re.compile(
    r"^(\d{1,3}\+?-\d{1,3}|\d+'|Ret\.?\S*|DNS|w\.?o\.?|\d{3,4})$", re.I)
# 勝方旁的賽務備註(全大運區賽:資格賽最後一輪勝方旁印「還有比賽」「可參加會內賽」)
WIN_JUNK = ("還有決賽", "第一、二名", "還有比賽", "可參加會內賽")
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
    # 「個人」:全大運會內賽頁首寫「公開男生個人單打」,既有組名是「公開男生單打」
    core = re.sub(r"男子|女子|男生|女生|男|女|單打|雙打|混合|團體組|團體賽|團體|個人|組", "", s)
    return sex, ev, core


# 計分制:(一局幾分, 封頂)。115 年起部分賽事改 15 分制(299324 國高中盃:15-13、16-14),
# 只認 21 分制會讓 825 場的比分全數讀不出。一場比賽的各局要落在同一套制度裡。
SYSTEMS = ((21, 30), (15, 21))


def good_game(a, b, pts=21, cap=30):
    hi, lo = max(a, b), min(a, b)
    return (hi == pts and lo <= pts - 2) or (pts < hi <= cap and hi - lo == 2) or (hi == cap and lo == cap - 1)


def fix_game(tok, pts=21, cap=30):
    """「21-16」→(21,16)。主辦多按一個 2(212-16、221-15、19-221)時去掉重複的 2,
    還原後合法才採用。回傳 ((勝方分, 敗方分), 是否還原) 或 (None, False)。"""
    m = GAME.match(tok)
    if m and good_game(int(m.group(1)), int(m.group(2)), pts, cap):
        return (int(m.group(1)), int(m.group(2))), False
    for a, b in (("212-", "21-"), ("221-", "21-"), ("-221", "-21"), ("-212", "-21"),
                 ("115-", "15-"), ("-115", "-15"), ("151-", "15-"), ("-151", "-15")):
        if a in tok:
            m = GAME.match(tok.replace(a, b, 1))
            if m and good_game(int(m.group(1)), int(m.group(2)), pts, cap):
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
        old = not m and _OLD_GLUED.match(w[4])
        if old:
            # 舊範本(全大運區賽)的「【70】鍾嘉軒」:同樣用逐字座標切,標籤換成「#70」
            cs = sorted([bb for bb, ch in chars if ch.strip()
                         and w[0] - 1 <= (bb[0] + bb[2]) / 2 <= w[2] + 1
                         and w[1] - 1 <= (bb[1] + bb[3]) / 2 <= w[3] + 1], key=lambda bb: bb[0])
            k = len(old.group(1)) + 2
            if len(cs) == len(w[4]):
                out.append((w[0], w[1], cs[k - 1][2], w[3], f"#{old.group(1)}") + tuple(w[5:]))
                out.append((cs[k][0], w[1], w[2], w[3], old.group(2)) + tuple(w[5:]))
                continue
        if not m:
            out.append(w)
            continue
        if m.group(2) in ("勝", "敗"):
            # 「#121勝」是小籤的名額(755276 全大運),不是標籤+勝方;去掉 # 交給 SLOT 認
            out.append(tuple(w[:4]) + (w[4][1:],) + tuple(w[5:]))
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
    flat = txt.replace(" ", "")
    # 組名裡可能夾空白(599190 續頁「3、公開男生 (甲) 組個人單打賽」),在去空白的字串上認
    m = HEADER_RE.search(flat)
    if not m:
        return None
    no = re.search(r"(\d+)、", flat)
    d = DECLARED_RE.search(txt)
    take = re.search(r"取([一二三四五六七八])名", flat)
    return {"group": m.group(1), "no": int(no.group(1)) if no else None,
            "stage": "會內賽" if "會內賽" in txt else ("資格賽" if "資格賽" in txt else None),
            "declared": int(d.group(1)) if d else None,
            "take": take.group(1) if take else None,
            "tied3": "第三名並列" in flat}


# 名次賽頁的名額與單位黏成一個 word:「49勝勇源新北三和」(251115/788659 青少年盃)
_SLOT_GLUED = re.compile(r"^(\d+[勝敗])(\D.*)$")


def split_lead(ws, chars, pattern):
    """word 開頭符合 pattern 第 1 組的部分,用逐字座標切成獨立的 word。"""
    out = []
    for w in ws:
        m = pattern.match(w[4])
        if not m:
            out.append(w)
            continue
        cs = sorted([bb for bb, ch in chars if ch.strip()
                     and w[0] - 1 <= (bb[0] + bb[2]) / 2 <= w[2] + 1
                     and w[1] - 1 <= (bb[1] + bb[3]) / 2 <= w[3] + 1], key=lambda bb: bb[0])
        k = len(m.group(1))
        if len(cs) != len(w[4].replace(" ", "")):
            out.append(w)
            continue
        out.append((w[0], w[1], cs[k - 1][2], w[3], m.group(1)) + tuple(w[5:]))
        out.append((cs[k][0], w[1], w[2], w[3], m.group(2)) + tuple(w[5:]))
    return out


def split_prefix(ws, chars, prefix):
    """「日期10/24(順延)」這種跟後面黏成一個 word 的標題字,用逐字座標拆成兩個。"""
    out = []
    for w in ws:
        if not (w[4].startswith(prefix) and len(w[4]) > len(prefix)):
            out.append(w)
            continue
        cs = sorted([bb for bb, ch in chars if ch.strip()
                     and w[0] - 1 <= (bb[0] + bb[2]) / 2 <= w[2] + 1
                     and w[1] - 1 <= (bb[1] + bb[3]) / 2 <= w[3] + 1], key=lambda bb: bb[0])
        k = len(prefix)
        if len(cs) != len(w[4].replace(" ", "")):
            out.append(w)
            continue
        out.append((w[0], w[1], cs[k - 1][2], w[3], prefix) + tuple(w[5:]))
        out.append((cs[k][0], w[1], w[2], w[3], w[4][k:]) + tuple(w[5:]))
    return out


_OLD_LABEL = re.compile(r"^【(\d+)】(勝|敗)?$")
_OLD_GLUED = re.compile(r"^【(\d+)】(?![勝敗]$)(.+)$")      # 「【70】鍾嘉軒」「【11】21-11」


def old_template(w):
    """113/114 全大運區賽的舊範本:標籤寫「【26】」、名額寫「【50】敗」。換成新範本的寫法,
    其餘流程共用。單位欄的小寫「bye」**不可**一起換成「Bye」—— 姓名欄的起點是拿「Bye」的
    位置定的,換了會把起點定到單位欄,單位與姓名黏成「中國醫藥大學劉洺均」。"""
    t = w[4]
    # 「【0】」是輪空的佔位節點,照樣當節點(小籤的樹形要靠它湊滿);漏印的那一個
    # (550678 女單第 12 頁 16 席只有 15 個)由 align_byes 依高度補上
    m = _OLD_LABEL.match(t)
    if m:
        t = f"{m.group(1)}{m.group(2)}" if m.group(2) else f"#{m.group(1)}"
    return w if t == w[4] else tuple(w[:4]) + (t,) + tuple(w[5:])


def parse_page(p):
    """一頁籤表 → 座位、各欄節點、晉級標記。不是籤表頁回 None。"""
    ws = [x for x in (old_template(w) for w in p.get_text("words")) if x]
    hd = page_header(ws)
    if not hd:
        return None
    chars = [(c["bbox"], c["c"]) for b in p.get_text("rawdict")["blocks"]
             for ln in b.get("lines", []) for s in ln["spans"] for c in s["chars"]]
    # 299324 國男單會內賽「日期」與第一欄的日期黏成一個 word,認不到日期列就會切掉第 1 席
    ws = split_prefix(ws, chars, "日期")
    kind = kind_of(hd["group"])
    def dates_of(dw):
        """「日期」那一列的日期。青少年盃(251115 等)是一欄一個「日期」、日期印在它**正下方**
        一列,同一列找不到時看下一列(要對齊在某個「日期」底下)。"""
        same = [v for v in ws if DATE.match(v[4]) and abs(yc(v) - yc(dw)) < 3]
        if same:
            return same
        heads = [h for h in ws if h[4] == "日期" and abs(yc(h) - yc(dw)) < 3]
        return [v for v in ws if DATE.match(v[4]) and 3 <= yc(v) - yc(dw) <= 16
                and any(abs((v[0] + v[2]) / 2 - (h[0] + h[2]) / 2) < 20 for h in heads)]

    # 「日期」列的高度每頁不同(女六團會內賽印在 y=183),取最上面、而且真的有日期的那個
    datew = sorted([w for w in ws if w[4] == "日期" and w[1] < 300 and dates_of(w)],
                   key=lambda w: w[1])[:1]
    # 日期列整串被欄寬截掉時(299324 高男單會內賽只剩「9(順延)0(順延)…」)同一列沒有
    # 任何日期 token,仍要以「日期」二字定切線 —— 退回固定高度會把第 1 個座位切掉
    datew = datew or sorted([w for w in ws if w[4] == "日期" and w[1] < 300], key=lambda w: w[1])[:1]
    dates = sorted(dates_of(datew[0]), key=lambda w: w[0]) if datew else []
    # 切線仍以「日期」二字為準:日期印在下一列時,雙打第 1 席的上一列跟它差不到幾 pt,
    # 切在日期下面會把那一列切掉(青少年盃雙打實測整組不收)
    cut = (yc(datew[0]) + 4.5) if datew else 95
    # 頁首以下另起的日期列(同一頁的第二段)
    date_rows = []
    for dw in sorted([w for w in ws if w[4] == "日期"], key=lambda w: w[1]):
        row = sorted(dates_of(dw), key=lambda v: v[0])
        if row and not any(abs(r[0] - yc(dw)) < 3 for r in date_rows):
            date_rows.append((yc(dw), row))
    if datew and not dates:
        # 截斷的日期只剩末幾位數字(緊接在「(」前面)。記成「~9」,由 Book.iso 依賽期推回;
        # 推不出唯一的日期就留空,不猜
        row = sorted([(bb, ch) for bb, ch in chars if abs((bb[1] + bb[3]) / 2 - yc(datew[0])) < 3
                      and bb[0] > datew[0][2]], key=lambda t: t[0][0])
        run = []
        for k, (bb, ch) in enumerate(row):
            if ch.isdigit():
                run.append(bb)
                nxt = row[k + 1][1] if k + 1 < len(row) else ""
                if nxt in "(（":
                    frag = "".join(c for b2, c in row[k - len(run) + 1:k + 1])
                    dates.append((run[0][0], bb[1], bb[2], bb[3], "~" + frag))
                    run = []
            else:
                run = []
    body = split_lead(split_labels([w for w in ws if yc(w) > cut], chars), chars, _SLOT_GLUED)
    vreds = []          # 紅色的豎線段(節點的連接線,勝方那半段是紅的)
    for d in p.get_drawings():
        f = d.get("fill")
        if f and tuple(round(x, 2) for x in f) == RED:
            for it in d["items"]:
                if it[0] == "re" and it[1].width < 3 <= it[1].height:
                    vreds.append(it[1])

    # 四強小籤表(會內賽第 1 頁右上角):「121勝」那一塊
    winw = [w for w in body if SLOT.search(w[4])]
    mini_box = None
    if winw:
        mini_box = (min(w[0] for w in winw) - 2, min(w[1] for w in winw) - 6,
                    max(w[3] for w in winw) + 12)

    def in_mini(w):
        return bool(mini_box) and mini_box[0] <= w[0] and mini_box[1] <= w[1] <= mini_box[2]

    labels = [w for w in body if LABEL.match(w[4]) and not in_mini(w)]
    mini_labels = [w for w in body if LABEL.match(w[4]) and in_mini(w)]
    out = dict(hd, kind=kind, seats=[], cols=[], outs=[], mini=None, problem=None, vreds=vreds)

    def date_near(x, y=None):
        # 一頁可以有兩段、各有自己的日期列(755276 一般男雙:上半預賽 5/3、5/4,下半決賽
        # 5/5、5/6)→ 取節點上方最近的那一列;只有頁首一列時就是那一列
        rows = [r for r in date_rows if y is not None and r[0] < y]
        pool = max(rows, key=lambda r: r[0])[1] if rows else dates
        if not pool:
            return ""
        return min(pool, key=lambda w: abs((w[0] + w[2]) / 2 - x))[4]

    def node_info(w, right_bound, next_dy):
        ly = yc(w)
        region = [v for v in body if w[2] - 1 <= v[0] < right_bound and v is not w
                  and not LABEL.match(v[4]) and (in_mini(w) or not in_mini(v))]

        def is_name(v):
            return not (SCORE_LIKE.match(v[4]) or TIME.match(v[4]) or QOUT.match(v[4])
                        or DATE.match(v[4]) or SLOT.search(v[4]) or v[4] in WIN_JUNK
                        or PLACE_NOTE.fullmatch(v[4]))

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
        wtxt = NOTE.sub("", BOPOMOFO.sub("", SEED.sub("", "".join(v[4] for v in sorted(win, key=lambda v: v[0])))))
        for j in WIN_JUNK:
            wtxt = wtxt.replace(j, "")
        wtxt = PLACE_NOTE.sub("", wtxt)
        toks = [v[4] for v in sorted(below, key=lambda v: v[0])]
        tm = [v for v in body if TIME.match(v[4]) and abs(v[2] - w[2]) < 8 and 0 < yc(v) - ly <= lim]
        return {"id": w[4], "label_x": w[2], "line_y": w[3], "winner": wtxt.strip(), "score": toks,
                "time": min(tm, key=yc)[4] if tm else "", "date": date_near(w[2], ly)}

    def tree_cols(lbls, tol):
        """標籤 → 由左而右的各欄節點(欄 = 標籤右緣對齊的一群)"""
        cx = [(min(c), max(c)) for c in clusters([w[2] for w in lbls], tol)]
        cols = []
        for i, (a, b) in enumerate(cx):
            col = sorted([w for w in lbls if a - 0.5 <= w[2] <= b + 0.5], key=lambda w: w[1])
            rb = cx[i + 1][1] + 3 if i + 1 < len(cx) else 9e9
            cols.append([node_info(w, rb, (yc(col[k + 1]) - yc(w)) if k + 1 < len(col) else 99)
                         for k, w in enumerate(col)])
        return cols

    def mini_of():
        """「N勝/N敗」那一塊小籤:各分頁冠軍再打的淘汰賽,或取八名的名次賽。
        - 四強是兩欄(121勝…#125/#126/#127);299324 國男單第 9 頁整頁是 16 強小籤
        - 取八名的名次賽頁(251115 青少年盃)一頁有好幾棵小樹:25勝~28勝 打冠軍、
          29敗/30敗 打第 3、4 名、25敗~28敗 打第 5~8 名。
        名額由上而下連續排列,樹與樹之間空得比較開 → 依間距切成好幾棵;每個節點落在
        自己那棵樹的名額範圍內(節點畫在兩個來源的中間)。"""
        def tree_of(bl):
            lo, hi = bl[0][1] - 6, bl[-1][3] + 6
            lbl = [w for w in mini_labels if lo <= yc(w) <= hi]
            return {"slots": [(int(SLOT.search(w[4]).group(1)), SLOT.search(w[4]).group(2)) for w in bl],
                    "slot_y": [w[3] for w in bl],
                    "cols": tree_cols(lbl, 8) if lbl else [], "vreds": vreds,
                    "_rng": (lo, hi), "_ids": {id(w) for w in lbl}}

        def under_label(nd, w):
            """勝方印在標籤**正下方**(全大運區賽的交叉名次賽),node_info 只往右找會落空。"""
            nm = [v for v in body if abs(v[0] - w[0]) < 4 and 8 < yc(v) - yc(w) <= 20
                  and not (LABEL.match(v[4]) or SCORE_LIKE.match(v[4]) or TIME.match(v[4])
                           or PLACE_NOTE.fullmatch(v[4]) or v[4] in WIN_JUNK)]
            if len(nm) != 1:
                return
            nd["winner"] = NOTE.sub("", SEED.sub("", nm[0][4])).strip()
            sc = [v for v in body if SCORE_LIKE.match(v[4]) and w[0] - 25 < v[0] < w[2] + 4
                  and 2.5 < yc(v) - yc(nm[0]) <= 20]
            if sc:
                y0 = min(yc(v) for v in sc)
                nd["score"] = [v[4] for v in sorted(sc, key=lambda v: v[0]) if yc(v) - y0 < 3]

        def shaped(tr):
            # 每欄對半即可,不必收到 1 個節點:251115 的 49勝~56勝 只打一輪(#57~#60),
            # 勝方再進同頁下一棵(57勝~60勝 → #61/#62 → #68)
            sz = [len(c) for c in tr["cols"]]
            return (bool(sz) and len(tr["slots"]) == 2 * sz[0]
                    and all(sz[k] == 2 * sz[k + 1] for k in range(len(sz) - 1)))

        sw = sorted(winw, key=lambda w: w[1])
        runs = [[sw[0]]]                      # 先依「勝/敗」分段
        for k in range(1, len(sw)):
            if SLOT.search(sw[k][4]).group(2) != SLOT.search(sw[k - 1][4]).group(2):
                runs.append([])
            runs[-1].append(sw[k])
        trees = []
        for run in runs:
            whole = tree_of(run)
            if shaped(whole) or len(run) < 4:
                trees.append(whole)
                continue
            # 整段組不成一棵樹(29敗/30敗 與 25敗~28敗 連在一起)才依間距切;
            # 名額本身的間距不可靠(599190 四強 121/122 與 123/124 之間空得比較開)
            gaps = [yc(run[k + 1]) - yc(run[k]) for k in range(len(run) - 1)]
            step = sorted(gaps)[len(gaps) // 2]
            parts = [[run[0]]]
            for k, g in enumerate(gaps):
                if g > step * 1.3:
                    parts.append([])
                parts[-1].append(run[k + 1])
            subs = [tree_of(pt) for pt in parts]
            trees += subs if all(shaped(t) for t in subs) else [whole]
        # 交叉名次賽(全大運區賽):兩棵兩席小樹(56勝/57勝 → #68、58勝/59勝 → #69)之間夾著
        # 兩個不屬於任何樹的節點 —— 勝方對勝方打第 1、2 名(#73)、敗方對敗方打第 3、4 名(#74)。
        # 沒有名額可接,哪一場是哪一場留給 build_group 用勝方姓名判斷。
        used = set().union(*(t["_ids"] for t in trees)) if trees else set()
        left = [w for w in mini_labels if id(w) not in used]
        for t1, t2 in zip(trees, trees[1:]):
            between = [w for w in left if t1["_rng"][1] < yc(w) < t2["_rng"][0]]
            if (len(between) == 2 and t1["cols"] and t2["cols"]
                    and len(t1["cols"][-1]) == 1 and len(t2["cols"][-1]) == 1
                    and t1["slots"][0][1] == t2["slots"][0][1]):
                nodes = [nd for col in tree_cols(between, 8) for nd in col]
                for nd in nodes:
                    if not nd["winner"]:
                        under_label(nd, next(w for w in between if w[4] == nd["id"]))
                t1["cross"] = {"partner": t2, "nodes": nodes}
                t2["crossed"] = True
        for t in trees:
            del t["_ids"], t["_rng"]
        return {"trees": trees}

    if not labels:
        if mini_labels:
            out["mini"] = mini_of()
            return out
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
    # 座位號一定連號。前後兩席彼此連號、夾在中間的數字卻落在兩者範圍外 → 那是混進座位欄
    # 的別的數字(299324 p62 在 147 與 148 之間多出一個「1」,整頁的樹形就對不上)。
    # 只看範圍、不看是否 +1:主辦會把座位號打重複(334198 p80 兩個「107」,其實是 106),
    # 那一席是真的,刪掉反而少一席。
    seats = [w for k, w in enumerate(seats)
             if not (0 < k < len(seats) - 1
                     and int(seats[k + 1][4]) == int(seats[k - 1][4]) + 1
                     and not int(seats[k - 1][4]) <= int(w[4]) <= int(seats[k + 1][4]))]
    seat_ids = {id(w) for w in seats}
    rows_all = [w for w in body if w[0] < first_label_x - 2 and id(w) not in seat_ids
                and not LABEL.match(w[4]) and not TIME.match(w[4]) and not in_mini(w)]

    name_x = None
    if kind != "team":
        cand = [w for w in rows_all if not QOUT.match(w[4]) and not SEED.fullmatch(w[4])
                and id(w) not in bye_nums and w[4] != "bye"]
        byes = [w for w in cand if w[4] == "Bye"]
        wcl = []
        for w in sorted(cand, key=lambda w: round(w[0])):
            if wcl and round(w[0]) - round(wcl[-1][-1][0]) <= 12:
                wcl[-1].append(w)
            else:
                wcl.append([w])
        wcl = [c for c in wcl if len(c) >= max(3, len(seats) * 0.25)]
        # 單位欄是**靠右對齊**的:起點隨校名長短散開,中間缺了某些長度就斷成兩群
        # (338839 p94 短校名從 122 起、小字長校名「亞柏高雄市前鎮區民權國小」從 94.7 起),
        # 再取「第二群」會把單位欄當成姓名欄。相鄰兩群右緣對得上 = 同一欄,併起來。
        # 姓名欄靠左對齊、右緣隨字數變,兩個姓名欄(全大運區賽)右緣也不會對得上。
        merged = []
        for c in wcl:
            if merged and abs(statistics.median(w[2] for w in c)
                              - statistics.median(w[2] for w in merged[-1])) <= 3:
                merged[-1] = merged[-1] + c
            else:
                merged.append(c)
        cl = [sorted(round(w[0]) for w in c) for c in merged]
        # 「Bye」通常印在姓名欄;但全大運區賽的舊範本把它印在**單位欄**(姓名欄在更右邊),
        # 照 Bye 定起點會把單位與姓名黏成「靜宜大學陳銘德」。Bye 落在最右一群的左邊才改用分群。
        if byes and not (len(cl) >= 2 and min(w[0] for w in byes) < min(cl[-1]) - 6):
            name_x = min(w[0] for w in byes) - 4
        elif len(cl) >= 2:
            # 第一群是單位、第二群起是姓名。不取最右一群:全大運區賽的雙打把兩位搭檔
            # 並排在同一列(兩個姓名欄),取最右會把第一位搭檔當成單位。
            name_x = min(cl[1]) - 4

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

    def line_names(ws_):
        """同一列姓名欄的字。雙打兩位搭檔並排在同一列時(全大運區賽),中間隔一段空白
        或一個「/」,要拆成兩個人;一般籤表一席兩列、一列只有一個人。"""
        if kind != "doubles":
            return ["".join(w[4] for w in ws_)]
        segs, cur, last = [], "", None
        for w in ws_:
            if w[4] in ("/", "／"):
                segs.append(cur); cur, last = "", None
                continue
            if last is not None and w[0] - last > 6:
                segs.append(cur); cur = ""
            cur += w[4]
            last = w[2]
        segs.append(cur)
        return [x for x in segs if x]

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
            if w[4] in ("Bye", "bye"):
                is_bye = True
            elif id(w) in bye_nums or SEED.fullmatch(w[4]) or DATE.match(w[4]):
                # 日期:資格賽頁在姓名旁印下一場的日期(「10/22」),收進來雙打會變三個人
                continue
            elif QOUT.match(w[4]):
                qtag = w[4]
            else:
                for v in split_word(w):
                    lines.setdefault(round(yc(w)), []).append(v)
        names, units, truncated = [], [], set()
        for ln in lines.values():
            if name_x is None:
                u = SEED.sub("", "".join(w[4] for w in ln)).strip()
                if u:
                    units.append(u)
            else:
                for nm in line_names(sorted([w for w in ln if w[0] >= name_x], key=lambda w: w[0])):
                    nm = SEED.sub("", nm).strip()
                    trunc = bool(BOPOMOFO.search(nm)) and not re.search(r"[)）]", nm)
                    nm = NOTE.sub("", BOPOMOFO.sub("", nm))
                    if nm:
                        names.append(nm)
                        if trunc:
                            truncated.add(nm)
                u = "".join(w[4] for w in ln if w[0] < name_x).strip()
                if u:
                    units.append(u)
        out["seats"].append({"no": int(s[4]), "line_y": s[3], "bye": is_bye or not (names or units),
                             "names": names, "units": units, "q": qtag, "truncated": truncated})

    colx = [(min(c), max(c)) for c in clusters([w[2] for w in labels], 12)]

    def col_of(w):
        for i, (a, b) in enumerate(colx):
            if a - 3 <= w[2] <= b + 3:
                return i

    by_col = defaultdict(list)
    for w in labels:
        by_col[col_of(w)].append(w)
    for c in sorted(by_col):
        rb = colx[c + 1][1] + 3 if c + 1 < len(colx) else 9e9
        col = sorted(by_col[c], key=lambda w: w[1])
        out["cols"].append([node_info(w, rb, (yc(col[i + 1]) - yc(w)) if i + 1 < len(col) else 99)
                            for i, w in enumerate(col)])
    if dates and all(d[4].startswith("~") for d in dates) and len(dates) >= len(out["cols"]):
        # 截斷的日期只剩末位數字,文字的位置跟欄位對不齊(右邊被切掉),改依欄序對應
        for c, col in enumerate(out["cols"]):
            for nd in col:
                nd["date"] = dates[c][4]
    out["outs"] = [w[4] for w in sorted([w for w in body if QOUT.match(w[4]) and w[0] > colx[-1][1]
                                         and not in_mini(w)], key=lambda w: w[1])]
    if mini_labels:
        out["mini"] = mini_of()
    else:
        # 小籤沒印「N勝」(299324 高男單會內賽 4-1):直接畫在主樹右邊,看起來像多出來的
        # 兩欄(16,8,4,2,1 之後又是 2,1)。主樹收到 1 個節點之後、再從 2 開始對半的就是小籤,
        # 名額依分頁冠軍的場次編號順序排(勝方對不上兩側時守門會擋下)。
        sizes = [len(c) for c in out["cols"]]
        for c in range(len(sizes) - 1):
            rest = sizes[c + 1:]
            if sizes[c] == 1 and rest[0] >= 2 and rest[-1] == 1 and all(
                    rest[k] == 2 * rest[k + 1] for k in range(len(rest) - 1)):
                out["mini"] = {"trees": [{"cols": out["cols"][c + 1:], "slots": None, "vreds": vreds}]}
                out["cols"] = out["cols"][:c + 1]
                break
    return out


def align_byes(col, prev, prev_y):
    """舊範本(全大運區賽)的輪空**不畫節點**,只把名字往右推:第一欄的節點比席位的一半少。
    依高度把每個節點對到它的兩個來源(節點畫在兩者中間);沒有節點的那一對,其中一方
    必須是輪空,補一個空節點讓它直接晉級。對不起來回 None(交給守門擋下)。"""
    if len(prev) % 2 or len(col) > len(prev) // 2:
        return None
    out, used = [], set()
    for i in range(len(prev) // 2):
        ya, yb = prev_y[2 * i], prev_y[2 * i + 1]
        lo, hi = min(ya, yb) - 2, max(ya, yb) + 2
        hit = [k for k, nd in enumerate(col) if k not in used and lo <= nd["line_y"] <= hi]
        if len(hit) == 1:
            used.add(hit[0])
            out.append(col[hit[0]])
        elif not hit and (prev[2 * i] is None or prev[2 * i + 1] is None):
            out.append({"id": None, "winner": "", "line_y": None})
        else:
            return None
    return out if len(used) == len(col) else None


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


def surname_hits(wtxt, side):
    """雙打勝方的姓氏縮寫「王/張簡」逐位比對:每一段要是對應選手姓名的開頭
    (複姓「張簡」印兩個字,只比第一個字會對不上)。回傳對上的段數。
    主辦偶爾漏打或多打斜線(「徐吳」「賴//陳」,251115/679091):沒有斜線時試每個切點。"""
    names = side.get("names") or []
    wtxt = re.sub(r"/+", "/", wtxt)
    cands = [wtxt.split("/")] if "/" in wtxt else [[wtxt[:i], wtxt[i:]] for i in range(1, len(wtxt))]
    best = 0
    for parts in cands:
        if len(parts) == len(names):
            # 全大運區賽的勝方縮寫偶爾跟席位的上下順序相反(「鄭/黃」對〔黃萱儀、鄭又瑄〕)
            for order in (names, names[::-1]):
                best = max(best, sum(1 for pt, n in zip(parts, order) if pt and n.startswith(pt)))
    return best


def who_won(wtxt, a, b, kind):
    def ok(side):
        if kind == "team":
            u = "".join(side["units"])
            return bool(wtxt) and (wtxt == u or (len(wtxt) >= 3 and (wtxt in u or u in wtxt)))
        if kind == "doubles":
            return len(side["names"]) == 2 and surname_hits(wtxt, side) == 2
        return wtxt in side["names"]
    oa, ob = ok(a), ok(b)
    return "A" if oa and not ob else "B" if ob and not oa else "?" if oa and ob else None


def same_person(src, sd):
    """會內賽席位的姓名是資格賽勝方姓名的一段(截斷或黏字切錯),逐位對應、至少 2 個字。"""
    a, b = src.get("names") or [], sd.get("names") or []
    if len(a) != len(b):
        return False
    return all(x == y or (len(y) >= 2 and (x.startswith(y) or x.endswith(y))) for x, y in zip(a, b))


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
        # 以頁首編號歸組:主辦在續頁把組名寫成另一個樣子(599190「3、公開男生個人單打賽」的
        # 續頁寫「3、公開男生(甲)組個人單打賽」,宣告數一樣是 81 人 80 場),只認組名會拆成
        # 兩組、各自都湊不齊。編號之外再比性別與賽制,免得不同段落各自從 1 編起時撞號。
        self.groups = OrderedDict()
        names = {}
        for r in self.pages:
            key = (r["no"],) + group_key(r["group"])[:2] if r.get("no") else r["group"]
            names.setdefault(key, r["group"])
            self.groups.setdefault(names[key], []).append(r)
        self.stats = Counter()
        self.red_check = Counter()

    # -- 組名 --
    def canon(self, gname):
        """籤表頁首的組名 → 賽事既有組名 > 首頁統計表的官方組名 > 頁首原文。"""
        k = group_key(gname)
        pools = ([g.get("name") for g in self.t.get("groups") or []]
                 + [s.get("group") for s in self.t.get("standings") or []],
                 self.official)
        for pool in pools:
            hit = list(dict.fromkeys(n for n in pool if n and group_key(n) == k))
            if len(hit) == 1:
                return hit[0]
        # 只看性別×項目:全大運區賽頁首寫「中區一般男生組團體賽」「一般男生組單打」,既有組名
        # (官方總成績)只寫「男子團體」「男子單打」—— 前綴對不上。只在**兩邊都只有一組**是這個
        # 性別×項目時才採用(有公開/一般兩個組別的賽事不會走到這裡)。
        mine = [pg[0]["group"] for pg in self.groups.values()]
        if sum(1 for n in mine if group_key(n)[:2] == k[:2]) == 1:
            for pool in pools:
                hit = list(dict.fromkeys(n for n in pool if n and group_key(n)[:2] == k[:2]))
                if len(hit) == 1:
                    return hit[0]
        return gname

    def iso(self, md, floor=""):
        if (md or "").startswith("~") and floor and self.t.get("dateEnd"):
            # 截斷的日期只剩末位:在「資格賽最後一天 ~ 賽事結束 +7 天」裡找唯一吻合的那天
            d0 = date.fromisoformat(floor)
            d1 = date.fromisoformat(self.t["dateEnd"]) + timedelta(days=7)
            hits = [d0 + timedelta(days=k) for k in range((d1 - d0).days + 1)
                    if f"{(d0 + timedelta(days=k)).month}/{(d0 + timedelta(days=k)).day}".endswith(md[1:])]
            return hits[0].isoformat() if len(hits) == 1 else ""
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
        trees = []
        # 每個節點的結果:{win, lose, k, q}。小籤的名額「29敗」要拿得到敗方;
        # k = 這一輪共有幾場、q = 這棵樹最好能拿第幾名 → 敗方爭的是第 q+k 名起
        reg = {}

        def record(nd, a, b, who, mtype, pno, k=None, q=1):
            m = self.make_match(gname, kind, nd, a, b, who, mtype, res)
            res["matches"].append(m)
            res["played"] += 1
            if mtype == "資格賽" and m["date"] > res.get("q_last", ""):
                res["q_last"] = m["date"]
            reg[nd["id"]] = {"win": a if who == "A" else b, "lose": b if who == "A" else a, "k": k, "q": q}

        for p in pages:
            if p["problem"]:
                continue
            sides = []
            for s in p["seats"]:
                if s["q"] and p["main"]:
                    if s["names"] or s["units"]:
                        sd = side_of(s)
                        src = q_out.get(s["q"])
                        if (src and not src.get("pending") and src["names"] != sd["names"]
                                and same_person(src, sd)):
                            # 會內賽那一席是資格賽的勝方,資格賽頁印得比較完整:「王姮(ㄏㄥ」截掉了
                            # 「又」、「嘉義市北興國盧紫妍」黏字切錯讓「盧」落進單位(285270)
                            sd["names"], sd["units"] = list(src["names"]), list(src["units"])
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
            prev_y = [s["line_y"] for s in p["seats"]]
            for c, col in enumerate(p["cols"]):
                if len(col) == 1 and len(prev) == 1 and c == len(p["cols"]) - 1 and c > 0:
                    cross.append(col[0])             # 兩頁共用的冠軍戰
                    break
                if len(prev) != 2 * len(col):
                    col = align_byes(col, prev, prev_y)
                if col is None:
                    res["problems"].append(f"p{p['pno']} 第{c}欄 {len(p['cols'][c])} 個節點 vs 上一層 {len(prev)}")
                    prev = None
                    break
                rsize = n_main >> c if p["main"] else 0
                mtype = f"R{rsize}" if p["main"] and rsize >= 2 else "資格賽"
                kc = rsize // 2 if p["main"] else None
                nxt = []
                nxt_y = [nd.get("line_y") or (prev_y[2 * i] + prev_y[2 * i + 1]) / 2
                         for i, nd in enumerate(col)]
                prev_y = nxt_y
                for i, nd in enumerate(col):
                    a, b = prev[2 * i], prev[2 * i + 1]
                    if a is None or b is None:
                        nxt.append(a or b)           # 輪空
                        # 舊範本的輪空節點會重複印同一個號碼(550678 女單第 13 頁八個「#2」,
                        # 其中只有一個是真的比賽),不可蓋掉真的那一場
                        if nd.get("id") and nd["id"] not in reg:
                            reg[nd["id"]] = {"win": a or b, "lose": None, "k": kc, "q": 1}
                        continue
                    if a.get("pending") or b.get("pending") or not nd["winner"]:
                        if not (a.get("pending") or b.get("pending")):
                            res["unplayed"] += 1
                        nxt.append(PENDING)
                        reg[nd["id"]] = {"win": PENDING, "lose": PENDING, "k": kc, "q": 1}
                        continue
                    if nd["winner"] == "Bye":
                        # 兩方都沒出賽:勝方欄印 Bye,下一輪對手直接輪空(299324 國女單 Q#110)
                        res["warnings"].append(f"{nd['id']} 雙方未出賽(勝方 Bye)")
                        nxt.append(None)
                        reg[nd["id"]] = {"win": None, "lose": None, "k": kc, "q": 1}
                        continue
                    who = self.decide(nd, a, b, kind, p["vreds"], res)
                    if who not in ("A", "B"):
                        res["problems" if who is None else "warnings"].append(
                            f"p{p['pno']} {nd['id']} 勝方「{nd['winner']}」對不上 "
                            f"{a['names'] or a['units']} / {b['names'] or b['units']}")
                        nxt.append(PENDING)
                        continue
                    record(nd, a, b, who, mtype, p["pno"], kc)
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
            elif p["main"] and p["cols"] and len(prev) == len(p["cols"][-1]):
                # 一頁收到 2 位(299324 國男單會內賽 32 席 × 8 頁 → 16 位進第 9 頁的小籤)
                for nd, sd in zip(p["cols"][-1], prev):
                    finals[nd["id"]] = sd
            if p["mini"]:
                trees += p["mini"]["trees"]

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

        # 小籤:各分頁冠軍再打的淘汰賽(四強/八強/16 強),以及取八名的名次賽。
        # 名次賽的名額是別棵樹的敗方(三四名戰要等四強打完)→ 依參照關係排順序。
        owner = {nd["id"]: ti for ti, tr in enumerate(trees) for col in tr["cols"] for nd in col}
        order, todo = [], list(range(len(trees)))
        while todo:
            ready = [ti for ti in todo
                     if {owner.get(f"#{n}") for n, _t in (trees[ti]["slots"] or [])} - {None, ti}
                     <= set(order)]
            if not ready:
                res["problems"].append("小籤:名額互相參照,排不出順序")
                break
            order += ready
            todo = [ti for ti in todo if ti not in ready]
        for ti in order:
            tr = trees[ti]
            slots = tr["slots"] or [(int(k[1:]), "勝") for k in sorted(finals, key=lambda k: int(k[1:]))]
            prev, qs = [], set()
            for n, t in slots:
                key = f"#{n}"
                if t == "勝":
                    prev.append(reg[key]["win"] if key in reg else finals.get(key, "missing"))
                    qs.add(1)
                else:
                    e = reg.get(key)
                    prev.append(e["lose"] if e else "missing")
                    qs.add(e["q"] + e["k"] if e and e.get("k") else None)
            # 進線的高度 = 名額那一格(紅線裁決要用);名額是別頁的勝方,原本的高度不能用
            for k2, y in enumerate(tr.get("slot_y") or []):
                if isinstance(prev[k2], dict) and not prev[k2].get("pending"):
                    prev[k2] = Side(prev[k2], line_y=y)
            q = qs.pop() if len(qs) == 1 else None
            m_sib = 2 if (tr.get("cross") or tr.get("crossed")) else 1   # 交叉的兩棵樹合起來算
            if (not tr["cols"] or "missing" in prev or q is None
                    or len(prev) != 2 * len(tr["cols"][0])):
                res["problems"].append(f"小籤:名額 {slots[:4]}… 對不上(節點 {[len(c) for c in tr['cols']]})")
                continue
            for col in tr["cols"]:
                if len(prev) != 2 * len(col):
                    res["problems"].append(f"小籤 {len(col)} 個節點 vs 上一層 {len(prev)}")
                    break
                j = len(col) * m_sib
                # 冠軍那棵樹沿用 R2/R4/R8;名次賽 = 這一輪決定的名次範圍(R34、R56、R58、R78)
                mtype = f"R{2 * j}" if q == 1 else (f"R{q}{q + 1}" if j == 1 else f"R{q}{q + 2 * j - 1}")
                nxt = []
                for k, nd in enumerate(col):
                    a, b = prev[2 * k], prev[2 * k + 1]
                    if a is None or b is None:
                        nxt.append(a or b)
                        reg[nd["id"]] = {"win": a or b, "lose": None, "k": j, "q": q}
                        continue
                    if a.get("pending") or b.get("pending") or not nd["winner"]:
                        nxt.append(PENDING)
                        reg[nd["id"]] = {"win": PENDING, "lose": PENDING, "k": j, "q": q}
                        continue
                    who = self.decide(nd, a, b, kind, tr.get("vreds") or [], res)
                    if who not in ("A", "B"):
                        res["problems"].append(f"小籤 {nd['id']} 勝方「{nd['winner']}」對不上")
                        nxt.append(PENDING)
                        reg[nd["id"]] = {"win": PENDING, "lose": PENDING, "k": j, "q": q}
                        continue
                    record(nd, a, b, who, mtype, None, j, q)
                    w = Side(a if who == "A" else b)
                    w["line_y"] = nd["line_y"]
                    nxt.append(w)
                prev = nxt
            tr["_q"] = q

        for tr in trees:
            if tr.get("cross"):
                self.cross_matches(tr, reg, record, kind, res)

        n_ent = len(res["entrants"])
        if res["declared"] and n_ent != res["declared"]:
            res["problems"].append(f"座位 {n_ent} 席 vs 宣告 {res['declared']}")
        return res

    @staticmethod
    def cross_matches(tr, reg, record, kind, res):
        """兩棵交叉小樹各自的決賽打完後:勝方對勝方(第 q、q+1 名)、敗方對敗方(第 q+2、q+3 名)。
        兩個節點各是哪一場,看勝方姓名落在勝方那一對還是敗方那一對;對不上就整組不收。"""
        t2 = tr["cross"]["partner"]
        q = tr.get("_q")
        if q is None or q != t2.get("_q"):
            res["problems"].append("交叉名次賽:兩棵小樹的名次範圍不同")
            return
        e1, e2 = reg.get(tr["cols"][-1][0]["id"]), reg.get(t2["cols"][-1][0]["id"])
        if not e1 or not e2:
            res["problems"].append("交叉名次賽:小樹的決賽沒有結果")
            return
        pairs = {"win": (e1["win"], e2["win"], f"R2" if q == 1 else f"R{q}{q + 1}"),
                 "lose": (e1["lose"], e2["lose"], f"R{q + 2}{q + 3}")}
        seen = set()
        for nd in tr["cross"]["nodes"]:
            hit = []
            for kk, (a, b, _m) in pairs.items():
                if a is None or b is None or a is PENDING or b is PENDING \
                        or a.get("pending") or b.get("pending"):
                    continue
                who = who_won(nd["winner"], a, b, kind)
                if who in ("A", "B"):
                    hit.append((kk, who))
            if not nd["winner"]:
                res["unplayed"] += 1
                continue
            if len(hit) != 1 or hit[0][0] in seen:
                res["problems"].append(f"交叉名次賽 {nd['id']} 勝方「{nd['winner']}」對不上")
                continue
            kk, who = hit[0]
            seen.add(kk)
            a, b, mtype = pairs[kk]
            record(nd, a, b, who, mtype, None, 1, q if kk == "win" else q + 2)

    def decide(self, nd, a, b, kind, vreds, res):
        """勝方文字對兩側 → A/B;對不上時看紅線。回傳 A / B / ?(兩側都像) / None。"""
        who = who_won(nd["winner"], a, b, kind)
        rw = red_winner(vreds, nd, a, b)
        if who in ("A", "B") and rw:
            self.red_check["agree" if rw == who else "disagree"] += 1
        if who == "?" and rw:
            who = rw
            res["warnings"].append(f"{nd['id']} 勝方「{nd['winner']}」兩隊同姓,依紅線判定")
        if who is None and rw and kind == "doubles":
            # 主辦把姓氏打錯(「顏/賴」實為「嚴子涵/賴子涵」、「蔡/劉」實為「蔡程瀚/游巧恩」):
            # 文字只對上一半時由紅線裁決 —— 紅線指向的那一方至少要對上一段、
            # 而且不比另一方少(兩方都對上一段時,同兩隊同姓的作法)
            hit = {"A": surname_hits(nd["winner"], a), "B": surname_hits(nd["winner"], b)}
            if hit[rw] >= 1 and hit[rw] >= hit["B" if rw == "A" else "A"]:
                who = rw
                res["warnings"].append(f"{nd['id']} 勝方「{nd['winner']}」只對上一半,依紅線判定")
        return who

    def make_match(self, gname, kind, nd, a, b, who, mtype, res):
        loser = "B" if who == "A" else "A"
        toks = [x for x in nd["score"] if not DUR.match(x)]
        wo = any(re.match(r"w\.?o", x, re.I) for x in toks) or "DNS" in toks
        ret = any(x.lower().startswith("ret") for x in nd["score"])
        mem = {"A": "/".join(a["names"]), "B": "/".join(b["names"])}
        m = {"groupName": gname, "match": nd["id"], "date": self.iso(nd["date"], res.get("q_last", "")),
             "time": nd["time"],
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
        best = None
        for pts, cap in SYSTEMS:
            games, fixed, bad = [], 0, []
            for x in toks:
                if ret and not GAME.match(x):
                    continue
                g, was = fix_game(x, pts, cap)
                if g is None and ret:
                    gm = GAME.match(x)        # 傷退那一局本來就不完整(6-6)
                    g = (int(gm.group(1)), int(gm.group(2))) if gm else None
                if g is None:
                    bad.append(x)
                else:
                    games.append(g)
                    fixed += was
            if best is None or len(bad) < len(best[2]):
                best = (games, fixed, bad)
            if not bad:
                break
        games, fixed, bad = best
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

def off_dates(t, dates):
    """日期守門:有日期的場次過半落在「賽期前 3 天 ~ 結束後 14 天」以外就回報原因。
    籤表本是主辦每天重新上傳的整本 PDF,檔案掛錯(去年那一屆、同名的另一場)時樹形、座位數
    全都對得上,只有日期露餡。"""
    dated = [d for d in dates if d]
    try:
        lo = date.fromisoformat(t["dateStart"]) - timedelta(days=3)
        hi = date.fromisoformat(t.get("dateEnd") or t["dateStart"]) + timedelta(days=14)
    except (KeyError, TypeError, ValueError):
        return None
    bad = sum(1 for d in dated if not lo <= date.fromisoformat(d) <= hi)
    if dated and bad * 2 > len(dated):
        return f"比賽日期 {bad}/{len(dated)} 場不在賽期({t['dateStart']}~{t.get('dateEnd')})附近,疑似掛錯檔案"
    return None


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
    off = off_dates(t, [m["date"] for r in good for m in r["matches"]])
    if off:
        # 整本不收:籤表的比賽日期不在賽期附近,多半是別屆/別場的檔案掛在這場底下
        for r in good:
            r["problems"].append(off)
        good = []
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
