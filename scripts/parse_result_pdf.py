# -*- coding: utf-8 -*-
"""解析官方「總成績紀錄」PDF 的成績總表 → standings(source=pdf)。

為什麼一定要用 PDF:推導名次推不出「該組取幾名」。實測 257164 新羽盃同一場裡
取 1 名／取 2 名／取 4 名(含並列第三)三種都有,籤表形狀卻一樣 —— 取幾名是
競賽規程的決定,比分資料裡沒有這個資訊。

mylivescore 產的 PDF 是可抽文字的向量表格(不是掃描檔),成績總表版面固定:

    ['項目', '第一名', '第二名', '第三名', '第三名', ...]   ← 名次表頭(並列就重複)
    [組別名,  單位1,    單位2,    單位3,    單位4  , ...]   ← 單位列
    ['',      選手1,    選手2,    選手3,    選手4  , ...]   ← 選手列(團體賽沒這列)

校驗原則:名次以 PDF 為準(官方文件),單位以比分資料為準(PDF 200dpi 小字常認錯)。
組別名完全相同就直接採信;只有「模糊配對來的組別」而且大半選手都對不上時,
才判定配錯而整組不收(寧缺勿錯)。比分沒收錄的組別/選手照 PDF 收,並在報告中標注。

用法:
    python -X utf8 scripts/parse_result_pdf.py --openid 257164            # 只看報告
    python -X utf8 scripts/parse_result_pdf.py --openid 257164 --apply    # 寫入
    python -X utf8 scripts/parse_result_pdf.py --all                      # 全庫掃描報告
    python -X utf8 scripts/parse_result_pdf.py --all --apply              # 全庫套用
"""
import argparse
import difflib
import json
import re
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parent.parent
TOURN_DIR = ROOT / "docs" / "data" / "tournaments"
sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_index import split_members  # noqa: E402
from scrape import base_group  # noqa: E402

CACHE = ROOT / "inbox" / "resultpdf"          # inbox 已 gitignore
RESULT_KEYWORDS = ("總成績", "成績紀錄", "成績記錄", "成績總表", "成績冊", "名次表")

CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
RANK_WORD = {"冠軍": 1, "亞軍": 2, "季軍": 3, "殿軍": 4}
_RANK_RE = re.compile(r"^第([一二三四五六七八九十\d]+)名$")
_NORM_RE = re.compile(r"[\s()()\[\]【】‧・、,,\-－_/]")
PLACEHOLDER = ("單位", "選手一", "選手二", "隊名", "隊伍")
# 姓名切分:官方 PDF 也用全形斜線,rebuild_index.NAME_SPLIT 沒收這個字元
_EXTRA_SPLIT = re.compile(r"[／・]")
_CJK_NAME = re.compile(r"^[㐀-鿿\U00020000-\U0002ffff]{2,4}$")


def split_names(cell, k=None):
    """k = 這組一筆名次該有幾人(event_arity)。

    雙打搭檔偶爾只用空白隔開(331891「余檜 吳秉家」,同一張表其他格都用 /),
    split_members 刻意不拆空白(外文姓名、日本選手的「光武 佑香」都帶空白),
    clean_name 再把空白刪掉就黏成一位不存在的「余檜吳秉家」。
    只在「雙打組、只切出 1 人、空白剛好分成 2 段純中文姓名」時拆 ——
    單打組的「光武 佑香」不受影響。"""
    out = []
    for part in _EXTRA_SPLIT.split(cell or ""):
        out.extend(split_members(part))
    if k == 2 and len(out) == 1:
        tokens = out[0].split()
        if len(tokens) == 2 and all(_CJK_NAME.match(x) for x in tokens):
            out = tokens
    return [n for n in (clean_name(x) for x in out) if n]


def strip_unit_prefix(name, units):
    """姓名格裡混進單位名就剝掉。回傳 (修好的姓名, 是否有修)。

    682391 日月潭盃「公開國小高年級組男單」第二名,官方 PDF 的姓名格直接寫成
    「南投縣內湖國民小學龔品丞」(同一份的縣內組寫的是正確的「龔品丞」)——
    是主辦填表填錯,不是版面問題,剝掉前綴就對了。

    **不能改用字數上限或賽制字眼判斷姓名合不合理** —— 實測會誤殺真資料:原住民姓名
    「伊斯瑪哈撒嗯拉嘎夫」9 個字,而隊名本來就常含賽制字眼
    (「可以靠553拿名次嗎」「單打手的驕傲」「臺中羽球單打團」)。
    """
    for u in sorted((x for x in units if x and x != name), key=len, reverse=True):
        if name.startswith(u) and len(name) > len(u):
            return name[len(u):], True
        if name.endswith(u) and len(name) > len(u):
            return name[:-len(u)], True
    return name, False


def parse_rank(text):
    """'第三名' / '第 3 名' / '季軍' → 3;不是名次就回 None。"""
    t = re.sub(r"\s+", "", text or "")
    if t in RANK_WORD:
        return RANK_WORD[t]
    m = _RANK_RE.match(t)
    if not m:
        return None
    v = m.group(1)
    return int(v) if v.isdigit() else CN_NUM.get(v)


_ANNOT_RE = re.compile(r"[((][ㄅ-ㄩˊˇˋ˙\s]+[))]")   # 姓名旁的注音註記


def clean(s):
    """儲存格文字正規化。空白壓成一個半形空格而不是全刪 —— 全刪會把
    'Taguchi Fuminari' 併成 'TaguchiFuminari'(262259 實例)。"""
    return re.sub(r"\s+", " ", (s or "").replace("\n", " ")).strip()


def clean_name(s):
    """選手名:去掉注音註記(289558「林彥町（ㄊㄧㄥˇ）」),中文名再去掉內部空白。"""
    s = _ANNOT_RE.sub("", s or "").strip()
    if not re.search(r"[A-Za-z]", s):
        s = s.replace(" ", "")
    return s


def fetch_pdf(openid, url):
    CACHE.mkdir(parents=True, exist_ok=True)
    p = CACHE / f"{openid}.pdf"
    if p.exists() and p.stat().st_size > 1024:
        return p.read_bytes()
    req = urllib.request.Request(urllib.parse.quote(url, safe=":/%?=&"))
    req.add_header("User-Agent", "Mozilla/5.0 (badminton-db parse_result_pdf)")
    with urllib.request.urlopen(req, timeout=90) as res:
        data = res.read()
    p.write_bytes(data)
    return data


def result_pdf_url(t):
    for d in t.get("documents") or []:
        # dedupe 從重複的另一份搬來的文件(carriedFrom)不讀:LAPGO 公告的「成績結果」是
        # Google Drive 連結、版面也不是總成績表;這場自己的成績 PDF 才是名次的依據。
        if d.get("carriedFrom"):
            continue
        if any(k in (d.get("title") or "") for k in RESULT_KEYWORDS):
            return d.get("url"), d.get("title")
    return None, None


def event_arity(group):
    """組別名 → 一筆名次該有幾個選手名。團體 0、雙打 2、單打 1、判不出來 None。

    只在「完全沒有比分可以對照」時才用(排名賽/全大運的 API 回空)。組別名確實編碼了
    賽制,這跟拿賽制字眼去驗「人名合不合理」是兩回事 —— 後者會誤殺真隊名。
    """
    g = re.sub(r"\s+", "", group or "")
    if not g:
        return None
    if "團" in g or "隊" in g:
        return 0
    if "雙" in g:
        return 2
    if "單" in g:
        return 1
    return None


def cell_lines(raw):
    return [x.strip() for x in (raw or "").replace("\r", "").split("\n") if x.strip()]


def join_wrapped(lines):
    """把儲存格內被換行斷開的一段文字接回去。中文之間不補空格
    (「臺中市北屯區四維國民小」+「學」是單位名被排版折行,不是兩個欄位),
    英文之間才補,免得 'Taguchi' + 'Fuminari' 黏成一個字。"""
    out = ""
    for x in lines:
        if out and re.search(r"[A-Za-z0-9]$", out) and re.match(r"[A-Za-z0-9]", x):
            out += " "
        out += x
    return out


def parse_summary(doc, all_units=(), all_players=()):
    """回傳 [(組別, [(rank, 單位, [選手,...]), ...]), ...];找不到成績總表回 []。

    `all_units` / `all_players` 取自該賽事的比分資料,用來分辨「一格裡有換行」的兩種
    情況 —— 兩者長得一模一樣,只能靠實際資料判斷:
      A. 單位名太長被排版折行:「臺中市北屯區四維國民小」+「學」→ 接回去就是單位名
         (團體組很常見,341170/765740/535938 共 22 組都是這種)
      B. 單位與選手擠在同一格:「合庫北市大」+「王子維」→ 最後一行是選手
         (排名賽/全大運的版面)
    分不出來的組別回 (None, 組別名),交還人工,不猜。
    """
    out = []
    for page in doc:
        # 不能只認「成績總表」四個字:334198 全國國小盃的成績表沒寫這個標題,
        # 而 253124 南投市長盃整份都是籤表、根本沒有成績表。改認表格結構:
        # 第一欄是「項目」且同列有名次字樣,才是成績總表。
        text = page.get_text()
        if "項目" not in text:
            continue
        heads = section_heads(page)
        for tab in page.find_tables().tables:
            scan_table(tab.extract(), all_units, all_players, out,
                       tab=tab, prefix=section_of(heads, tab.bbox))
    return finish_summary(out)


# 全形括號/冒號一律用碼位寫,避免編輯時被轉成半形而靜默失配
_SECTION_RE = re.compile(
    r"^[(（]?\s*[一二三四五六七八九十\d]+\s*[)）]?\s*"
    r"([甲乙丙丁]組)\s*[:：]?\s*$")


def section_heads(page):
    """頁面上的「(一)甲組:」段落標題 → [(y, '甲組'), ...],由上而下。

    甲組與乙組是**兩張分開的表**,而且項目欄寫的都是「男子組單打」——
    標題只存在表格外面,不撈進來兩組會撞名而互相蓋掉
    (259196 王子維的甲組冠軍和蕭順的乙組冠軍會併成同一組的兩個第一名)。
    """
    heads = []
    for b in page.get_text("blocks"):
        y0, raw = b[1], b[4]
        for ln in (raw or "").splitlines():
            m = _SECTION_RE.match(clean(ln))
            if m:
                heads.append((y0, m.group(1)))
    return sorted(heads)


def section_of(heads, bbox):
    """表格上方最近的一個段落標題。"""
    top = bbox[1]
    found = ""
    for y, name in heads:
        if y <= top + 1:
            found = name
        else:
            break
    return found


def rank_columns(rows, i, tab):
    """名次表頭列 → [(欄索引, 名次), ...]。

    **水平合併的表頭格代表並列名次**,不是漏抽:259196 乙組男單的「第三名」跨兩欄
    (廖維擇、鍾宸謙並列第三)、「第五名」跨四欄(四個並列第五)。抽文字只會拿到
    ['第三名', ''],後面那幾欄看起來沒有名次就被整欄丟掉。改以儲存格框線判斷 ——
    合併格的 bbox 橫跨數欄,凡是中心落在框內的欄都算同一個名次。
    """
    row = [clean(c) for c in rows[i]]
    plain = [(j, parse_rank(row[j])) for j in range(1, len(row))]
    plain = [(j, r) for j, r in plain if r]
    try:
        cells = tab.rows[i].cells
        ref = max((r.cells for r in tab.rows),
                  key=lambda cs: sum(1 for c in cs if c))
    except Exception:                     # noqa: BLE001 拿不到框線就只認文字
        return plain
    if not cells or not ref:
        return plain
    # 欄的 x 中心取自「格子最完整」的那一列(表頭本身可能就是合併過的)
    centers = [((c[0] + c[2]) / 2 if c else None) for c in ref]
    out = {}
    for j, cell in enumerate(cells):
        if j >= len(row) or cell is None:
            continue
        rank = parse_rank(row[j])
        if not rank:
            continue
        for k, cx in enumerate(centers):
            if k and cx is not None and cell[0] - 1 <= cx <= cell[2] + 1:
                out[k] = rank
    return sorted(out.items()) or plain


def group_cols(rows, i, row, ranks):
    """組別標籤佔了最前面幾欄。一般是 1 欄,兩欄的版面回 2。

    788659 與 285270 的「項目」是兩欄:左欄年齡組(U19 / 高中組,用 rowspan 併格)、
    右欄項目(男子單打)。只讀左欄會得到「U19」這種判不出賽制的組別名,而右欄會被
    當成第一名的資料格 —— 單位與姓名整串錯位(788659 已經這樣寫進資料庫 13 筆)。

    兩個條件同時成立才算,少一個都會誤判:
      1. 第 1 欄沒有自己的名次表頭 —— 不是空的(788659),就是和第 2 欄共用一個
         合併表頭(285270 的「第一名」橫跨項目右欄與真正的第一名欄)。
      2. 第 1 欄併進來之後**組別名才判得出賽制**。少了這條會誤殺並列第一名跨兩欄
         的正常版面,也擋得住隊名剛好含「單打/團」等字眼的情形
         (「臺中羽球單打團」是真隊名,見 strip_unit_prefix 的註解)。
    """
    rk = dict(ranks)
    if len(row) <= 2 or i + 1 >= len(rows):
        return 1
    if 1 in rk and rk.get(1) != rk.get(2):
        return 1
    nxt = rows[i + 1]
    lab0 = join_wrapped(cell_lines(nxt[0])) if len(nxt) > 0 else ""
    lab1 = join_wrapped(cell_lines(nxt[1])) if len(nxt) > 1 else ""
    if lab0 and lab1 and event_arity(lab0) is None \
            and event_arity(lab0 + lab1) is not None:
        return 2
    return 1


def scan_table(rows, all_units, all_players, out, tab=None, prefix=""):
    """掃一張表格,把找到的成績總表區塊追加進 out。

    兩種版面都要吃:
      (a)「項目列 → 單位列 →(選手列)」三列一組,同一張表裡可以出現很多組;
      (b)**一個名次表頭底下接連好幾個組別**,每組各佔一列(259196 排名賽,甲組五個
         項目共用一個「第一名…第八名」表頭)。舊寫法讀完一組就跳兩三列,(b) 版面
         只會收到第一組 —— 甲組男雙/女單/女雙/混雙整批靜默消失,不會報錯。
    """
    i = 0
    while i < len(rows):
        row = [clean(c) for c in rows[i]]
        if not row or row[0].replace(" ", "") != "項目":
            i += 1
            continue
        ranks = rank_columns(rows, i, tab)
        if not ranks:
            i += 1
            continue
        gcols = group_cols(rows, i, row, ranks)
        ranks = [(j, r) for j, r in ranks if j >= gcols]
        if not ranks:
            i += 1
            continue
        carry = {}
        i += 1
        while i < len(rows):                       # 一路吃到下一個名次表頭為止
            head = [clean(c) for c in rows[i]]
            if head and head[0].replace(" ", "") == "項目":
                break
            labels = []
            for c in range(gcols):
                v = join_wrapped(cell_lines(rows[i][c])) if c < len(rows[i]) else ""
                if v:
                    carry[c] = v
                labels.append(v or carry.get(c, ""))
            group = "".join(labels)
            # 選手列:組別欄整個空著(用 rowspan 併格)才算
            name_row = None
            if i + 1 < len(rows):
                nxt = [clean(c) for c in rows[i + 1]]
                if (not any(nxt[:gcols]) and any(nxt[gcols:])
                        and not full_row(rows[i + 1], ranks, group)):
                    name_row = nxt
            entries, unresolved = read_row(
                rows[i], name_row, ranks, group, all_players)
            step = 2 if name_row else 1
            # 續列:一組人數多過名次欄數時(334198「第九名」一組 8 人、一列只有 4 格),
            # 同組接著排第二列,組別欄空著 —— 跟「上列單位、下列選手」的選手列長得一樣。
            # 分辨法是兩列的每一格都已經是完整的「單位⏎選手」。當成選手列會把上下兩位
            # 選手黏成「立仁國小林雍浩」+「北市民權黃稚翔」(334198 線上曾有 29 筆)。
            # 續列要併進同一筆:拆成兩筆,finish_summary 會當成兩個區塊撞名而整組交還人工。
            if not name_row and full_row(rows[i], ranks, group):
                while (i + step < len(rows)
                       and not any(clean(c) for c in rows[i + step][:gcols])
                       and full_row(rows[i + step], ranks, group)):
                    more, unres = read_row(rows[i + step], None, ranks, group, all_players)
                    entries += more
                    unresolved = unresolved or unres
                    step += 1
            if prefix and not group.startswith(prefix):
                group = prefix + group
            if group and entries:
                out.append((None if unresolved else group, entries, group))
            i += step


def full_row(row, ranks, group):
    """這一列的每個名次格都已經是完整的「單位⏎選手」(單打至少 2 行、雙打至少 3 行)。
    選手列只有選手(單打 1 行、雙打 1~2 行),所以兩者不會混淆;團體組判不出來,不認。"""
    k = event_arity(group)
    if not k:
        return False
    cells = [cell_lines(row[j]) for j, _r in ranks if j < len(row) and clean(row[j])]
    return bool(cells) and all(len(c) >= k + 1 for c in cells)


def read_row(cells_row, name_row, ranks, group, all_players):
    """一個組別列 → ([(rank, 單位, [選手,...]), ...], 是否判不出賽制)。"""
    k = event_arity(group)
    # 這一列有沒有「單位在上、選手在下」的成對格(k 人就佔 2k 行)
    paired = any(len(cell_lines(cells_row[j])) == 2 * k
                 for j, _r in ranks if k and j < len(cells_row))
    entries, unresolved = [], False
    for j, rank in ranks:
        unit, names = "", []
        if name_row and j < len(name_row) and name_row[j]:
            unit = join_wrapped(cell_lines(cells_row[j])) \
                if j < len(cells_row) else ""
            names = split_names(name_row[j], k)
        elif j < len(cells_row):
            lines = cell_lines(cells_row[j])
            if len(lines) == 1 and paired:
                # 成對格的列裡出現單行 → 官方漏填單位,留下來的是選手
                # (259196 乙組男單並列第五的黃子耀,PDF 上單位格真的是空的)
                names = split_names(lines[0], k)
            elif len(lines) <= 1:
                unit = join_wrapped(lines)
            else:
                joined = join_wrapped(lines)
                # 首選判準:最後一行是不是「這場比賽出現過的選手」。
                # 是 → 版面 B(單位+選手同格);不是 → 單位名被折行。
                # 不能反過來用「接起來是不是已知單位」判斷 —— 官方 PDF 寫
                # 全稱「臺中市北屯區四維國民小學」,比分只寫「四維國小」,
                # 對不上,團體組會全數落空(341170/765740/535938 共 22 組)。
                if lines[-1] in all_players:
                    # 雙打搭檔各佔一行(「單位/甲/乙」)時,只取最後一行會把甲接進單位名,
                    # 單位修正再把它剝掉 → 搭檔憑空消失。334198 全國國小盃以前沒有比分、
                    # 走不到這條;籤表本補上比分後重解,雙打 1~5 名 32 位搭檔全掉。
                    # 往回收「也是已知選手」的行,最多收到該組人數(k)行。
                    n = 1
                    while (n < (k or 1) and n < len(lines) - 1
                           and lines[-n - 1] in all_players):
                        n += 1
                    unit = join_wrapped(lines[:-n])
                    if n == 1:
                        names = split_names(lines[-1], k)
                    else:
                        for ln in lines[-n:]:
                            names.extend(split_names(ln))
                elif joined in all_players:
                    names = split_names(joined, k)
                elif all_players:
                    unit = joined      # 有名單可查卻查無 → 折行的單位名
                else:
                    # 這場完全沒有比分可對照(排名賽/全大運 API 回空)。
                    # 退而用組別名判斷賽制:單打拿 1 個名字、雙打 2 個、
                    # 團體 0 個。不硬猜 —— 判不出賽制就交還人工。
                    if k is None or len(lines) <= k:
                        # 組別名看不出賽制(「女校長組」「教育行政人員組」)。
                        # 先當成折行的單位名記著,等整份表看完再決定 ——
                        # 若整份表沒有任何一組出現選手名,那就是純團體賽事,
                        # 這些多行儲存格必然是隊名折行(282076 教育盃)。
                        unresolved = True
                        unit = joined
                    elif k == 0:
                        unit = joined
                    elif len(lines) == 2 * k:
                        # 每位選手各帶一個單位(雙打搭檔常分屬兩校):
                        # 上半是單位、下半是選手。整段接起來會黏成「國體大彰師大」
                        # 這種不存在的單位。這裡回傳「每位選手各自的單位」序列,
                        # 由 process() 依 import_pdf_standings.build_entry 的既有寫法
                        # 轉成 unit(全形斜線,顯示用)+ memberUnits(逐位歸屬,供索引)。
                        unit = tuple(lines[:k])
                        for ln in lines[k:]:
                            names.extend(split_names(ln))
                    else:
                        unit = join_wrapped(lines[:-k])
                        for ln in lines[-k:]:
                            names.extend(split_names(ln))
        if unit in PLACEHOLDER or any(n in PLACEHOLDER for n in names):
            continue                      # 官方沒填,只留樣板字
        if not unit and not names:
            continue                      # 空格/畫斜線 = 從缺
        entries.append((rank, unit, names))
    return entries, unresolved


def finish_summary(out):
    # 純團體賽事的補救:整份成績表都沒有選手名 → 判不出賽制的那幾組就是隊名折行
    if not any(ns for g, es, _n in out if g is not None for _r, _u, ns in es):
        out = [(g if g is not None else name, es, name) for g, es, name in out]
    # 同一個組別名出現在兩個表格區塊、名次還撞在一起 → 版面裡有本程式沒讀到的分組標籤
    # (599190/755276 全大運的「公開組/一般組」寫在表格外面,兩張表的項目欄都寫「男生團體」)。
    # 真正的並列名次來自**一個**合併表頭格,不會由兩個區塊湊出來,所以名次相交必是漏掉分組。
    # 硬合併會冒出兩個第一名 —— 交還人工,不猜(寧可留空號讓 verify 報出來)。
    blocks = defaultdict(list)
    for g, es, _n in out:
        if g is not None:
            blocks[g].append({r for r, _u, _ns in es})
    collided = {g for g, bs in blocks.items()
                if any(a & b for i, a in enumerate(bs) for b in bs[i + 1:])}
    return [(g, es) if g is not None and g not in collided else (None, name)
            for g, es, name in out]


def parse_summary_xlsx(path, all_units=(), all_players=()):
    """xlsx 版的成績總表。版面與 PDF 完全一樣(主辦是同一套表格另存成 xlsx),
    所以只把儲存格讀成 rows 再交給同一支 scan_table。"""
    import openpyxl
    out = []
    wb = openpyxl.load_workbook(path, data_only=True)
    for ws in wb.worksheets:
        rows = [["" if c is None else str(c) for c in r]
                for r in ws.iter_rows(values_only=True)]
        scan_table(rows, all_units, all_players, out)
    return finish_summary(out)


def resolve_group(pdf_group, known, roster, pdf_names):
    """PDF 組別名 → (賽事組別名, 對照結果)。

    純比字串會出事:277843 彰化縣長盃的比分只有國小 12 組,PDF 卻有 25 組(含國中、
    高中)。「國中女生組單打」跟「國小中年級女生組單打」字面相似度夠高,硬配就會把
    國中組的獎掛到國小組。所以模糊比對必須**再用選手名驗證**:候選組的比分名單要真的
    出現 PDF 上的人,才算對上;都對不上就當成「比分沒收錄的新組別」照 PDF 收錄。
    """
    if pdf_group in known:
        return pdf_group, "exact"
    target = _NORM_RE.sub("", pdf_group)
    for k in known:
        if _NORM_RE.sub("", k) == target:
            return k, "exact"
    cands = sorted(
        ((difflib.SequenceMatcher(None, target, _NORM_RE.sub("", k)).ratio(), k)
         for k in known), reverse=True)
    for score, k in cands:
        if score < 0.75:
            break
        names = roster.get(k) or {}
        if not pdf_names or not names:
            continue
        if pdf_names & set(names):          # 名字對得上才承認這個配對
            return k, "fuzzy"
    return tidy_group(pdf_group), "new"     # 比分沒有這組 → 由 PDF 原名自己命名


# 「男子組單打」的「組」是版面用字,不是組別的一部分;官方排名賽 PDF 一律這樣寫,
# 而前三屆人工匯入時都整理成「男子單打」。只在 resolve_group 判定 "new" 時套用 ——
# 那表示比分裡根本沒有這組、名字是我們自己取的,改成跟同系列前幾屆一致才查得起來。
# 有比分可對照的組別一律照比分的寫法,不動(實測全庫 226 份 PDF 只有排名賽三場中招)。
_GROUP_TIDY = ((re.compile(r"(男子|女子)組(單打|雙打)$"), r"\1\2"),
               (re.compile(r"男女混合雙打$"), "混合雙打"))


def tidy_group(name):
    for rx, rep in _GROUP_TIDY:
        fixed = rx.sub(rep, name)
        if fixed != name:
            return fixed
    return name


def match_roster(t):
    """賽事比分資料 → {組別: {選手: {單位,...}}},用來校驗 PDF 判讀。"""
    roster = defaultdict(lambda: defaultdict(set))
    for m in t.get("matches") or []:
        g = base_group(m.get("groupName", ""))
        for side, team in (("A", m.get("teamA")), ("B", m.get("teamB"))):
            for si in m.get("scoreinfo") or []:
                for n in split_members(si.get("member" + side) or ""):
                    roster[g][n].add(team or "")
    return roster


def manual_openids():
    """逐列人工判讀過的賽事(import_pdf_standings + import_observation_standings)。

    那些 PDF 常用本程式不支援的版面,而且多半沒有比分可以交叉驗證(全大運/排名賽的
    API 回空),硬解析只會把已經正確的資料洗爛 —— **整場跳過,不是只跳過同名組別**
    (實測漏掉「同一場多出來的組別」就足以寫進亂資料)。
    """
    out = set()
    for mod in ("import_pdf_standings", "import_observation_standings"):
        try:
            out |= set(__import__(mod).DATA)
        except Exception:             # noqa: BLE001 匯入失敗就當作沒有人工資料
            pass
    # 全運會/全中運同理:掛在 mylivescore 的「成績紀錄」PDF 其實是完成後的籤表,
    # 名次已由主辦競賽資訊系統的官方頒獎名單補上(scrape_sportgov),不必再解 PDF。
    try:
        import scrape_sportgov as _sg
        out |= set(_sg.SITES) | set(_sg.QUALIFIERS)
    except Exception:                 # noqa: BLE001
        pass
    return out


# 官方成績總表不在 mylivescore 的賽事:mylivescore 掛的「總成績紀錄」其實是完成後的
# 籤表(有「取 N 名」但沒有成績總表),真正的成績總表由主辦另外公告,只能人工取得。
# 專案不留底官方 PDF,但這兩份是「唯一取得管道」——外站沒有穩定連結,所以收進 Ref/。
LOCAL_SUMMARY = {
    "537403": "Ref/114年臺中久樘盃國小羽球錦標賽_總成績表.pdf",
    "751804": "Ref/2026金門縣浯洲盃全國羽球邀請賽_成績總表.xlsx",
}

MANUAL = manual_openids()

# 名次列的欄位定義只留一份 —— 自動匯入(本程式)與人工匯入(import_pdf_standings)
# 各寫一份的下場:2026-08 自動這邊漏了 memberUnits 與 promoted,生出 43 個不存在的
# 單位、晉甲標籤畫不出來,而所有檢查都說沒問題。這裡故意不包 try/except:
# build_entry 匯入失敗就讓程式直接掛掉,不要靜默地少寫欄位。
from import_pdf_standings import build_entry         # noqa: E402


def process(openid, apply=False, local=None):
    if openid in MANUAL:
        return {"openid": openid, "status": "名次已由其他來源匯入,跳過"}
    path = TOURN_DIR / f"{openid}.json"
    t = json.loads(path.read_text(encoding="utf-8"))
    local = local or LOCAL_SUMMARY.get(openid)
    if not local:
        url, _title = result_pdf_url(t)
        if not url:
            return {"openid": openid, "status": "無總成績PDF"}

    roster = match_roster(t)
    all_units = {u for u in
                 ((m.get(k) or "").strip() for m in t.get("matches") or []
                  for k in ("teamA", "teamB")) if len(u) >= 2}
    all_players = {n for g in roster.values() for n in g}
    try:
        if local:
            src = local if Path(local).is_absolute() else ROOT / local
            if not src.exists():
                return {"openid": openid, "status": f"找不到本地成績總表:{local}"}
            if src.suffix.lower() in (".xlsx", ".xlsm"):
                parsed = parse_summary_xlsx(src, all_units, all_players)
            else:
                parsed = parse_summary(fitz.open(src), all_units, all_players)
        else:
            parsed = parse_summary(
                fitz.open(stream=fetch_pdf(openid, url), filetype="pdf"),
                all_units, all_players)
    except Exception as e:            # noqa: BLE001 下載/解析失敗只記錄,不中斷整批
        return {"openid": openid, "status": f"PDF失敗:{type(e).__name__}"}
    # 版面不支援是「以組別為單位」的問題:同一份 PDF 常常絕大多數組別都是支援的版面,
    # 只有少數幾組(或別的附表)把單位與選手擠在同一格。整場放棄會白白丟掉大量正確資料
    # —— 341170 臺中市長盃 2,692 場比分就是這樣整場被誤判掉的。
    unsupported = [g2 for g1, g2 in parsed if g1 is None]
    parsed = [(g, e) for g, e in parsed if g is not None]
    if not parsed:
        return {"openid": openid,
                "status": ("版面不支援(單位與選手同格),需人工" if unsupported
                           else "找不到成績總表")}


    known = [k for k in
             sorted({base_group(m.get("groupName", "")) for m in t.get("matches") or []}
                    | {g.get("name") for g in t.get("groups") or [] if g.get("name")})
             if k]
    accepted, rejected, warned, fixes = [], [], [], 0
    new_groups = 0
    for pdf_group, entries in parsed:
        pdf_names = {n for _r, _u, ns in entries for n in ns}
        g, how = resolve_group(pdf_group, known, roster, pdf_names)
        in_group = roster.get(g, {})
        if how == "new":
            new_groups += 1
        # 姓名格裡混進單位名 → 剝掉前綴修好(官方填表失誤,見 strip_unit_prefix)
        cleaned_entries, stripped = [], []
        for rank, unit, names in entries:
            fixed_names = []
            for n in names:
                fixed, did = strip_unit_prefix(n, all_units)
                if did:
                    stripped.append(f"{n}→{fixed}")
                fixed_names.append(fixed)
            cleaned_entries.append((rank, unit, fixed_names))
        entries = cleaned_entries
        pdf_names = {n for _r, _u, ns in entries for n in ns}
        if stripped:
            warned.append((pdf_group, "姓名格混進單位名,已剝除:" + "; ".join(stripped[:3])))
        rows, unmatched = [], []
        for rank, unit, names in entries:
            for n in names:
                if in_group and n not in in_group:
                    unmatched.append(f"第{rank}名「{n}」")
            fixed = unit
            if names and in_group:      # 單位以比分為準(PDF 小字常認錯)
                units = set()
                for n in names:
                    units |= {u for u in in_group.get(n, set()) if u}
                if len(units) == 1:
                    fixed = next(iter(units))
            if fixed != unit:
                fixes += 1
            # unit 可能是字串,也可能是「每位選手各自單位」的序列(雙打搭檔分屬兩校);
            # build_entry 負責轉成 unit(顯示用)+ memberUnits(逐位歸屬)並蓋上晉甲旗標。
            rows.append(build_entry(t.get("category"), g, rank, fixed, names))
        # 名字大半對不上,只有在「組別是模糊配對來的」時才代表配錯 → 整組不收。
        # 組名完全相同就是同一組,名字對不上只表示該組比分收得不全(官方 PDF 才是全的),
        # 這時照收 PDF,否則會白白丟掉正確的名次。
        named = [n for _r, _u, ns in entries for n in ns]
        if how == "fuzzy" and named and in_group and len(unmatched) / len(named) > 0.5:
            rejected.append((pdf_group, f"→{g}:{len(unmatched)}/{len(named)} 名對不上,"
                                        f"疑似組別配錯"))
            continue
        if unmatched:
            warned.append((g, "; ".join(unmatched[:4])))
        accepted.extend(rows)

    res = {"openid": openid, "name": t.get("name"), "status": "OK",
           "groups": len({r["group"] for r in accepted}), "rows": len(accepted),
           "unitFixes": fixes, "newGroups": new_groups,
           "unsupported": unsupported,
           "rejected": rejected, "warned": warned,
           "before": sorted({s.get("source") for s in t.get("standings") or []})}

    if apply and accepted:
        pdf_groups = {r["group"] for r in accepted}
        # 舊的 pdf 名次一律清掉再寫,不能只換「這次也解析到的組別」:解析規則修好之後
        # 組別名常常跟著變(259196 的「男子組單打」→「甲組男子組單打」、788659 的
        # 「U19」→「U19男子單打」),舊名的錯誤名次會原封不動留著,同一場賽事變成
        # 兩套並存、選手獲獎翻倍。同一場的 pdf 名次全部來自這支程式解析同一份 PDF,
        # 所以整批換掉是安全的 —— 人工逐列匯入的賽事在 MANUAL 裡,process() 開頭就
        # 回掉了,走不到這裡。
        kept = [s for s in t.get("standings") or []
                if s.get("source") != "pdf" and s.get("group") not in pdf_groups]
        t["standings"] = sorted(kept + accepted, key=lambda s: (s["group"], s["rank"]))
        # 上一輪用舊組別名補進來的空殼組別要清掉,否則前端會多出幾個什麼都沒有的組
        # (259196 的「男子組單打」、788659 的「U19」)。只清本程式自己補的那種
        # ——id 空、沒有 tags 也沒有籤表連結,而且比分/名次/參賽名單都查無;
        # API 帶回來的組別即使這份 PDF 沒收錄也一律保留。
        alive = ({base_group(m.get("groupName", "")) for m in t.get("matches") or []}
                 | {m.get("groupName") for m in t.get("matches") or []}
                 | {s.get("group") for s in t["standings"]}
                 | {e.get("group") for e in t.get("entries") or []})
        t["groups"] = [g for g in t.get("groups") or []
                       if g.get("name") in alive or g.get("id")
                       or g.get("tags") or g.get("drawUrl")]
        existing = {g.get("name") for g in t["groups"]}
        for g in sorted(pdf_groups - existing):
            t["groups"].append(
                {"id": "", "name": g, "tags": [], "drawUrl": None})
        path.write_text(json.dumps(t, ensure_ascii=False, separators=(",", ":")),
                        encoding="utf-8")
        res["applied"] = True
    return res


def targets_all(force=False):
    """有官方總成績 PDF 的賽事。預設跳過「名次已全是 pdf」的(省下重跑),
    但解析規則改過之後要用 --force 全部重跑,否則舊結果不會更新。"""
    out = []
    for p in sorted(TOURN_DIR.glob("*.json")):
        t = json.loads(p.read_text(encoding="utf-8"))
        srcs = {s.get("source") for s in t.get("standings") or []}
        if srcs == {"pdf"} and not force:
            continue
        if result_pdf_url(t)[0] or p.stem in LOCAL_SUMMARY:
            out.append(p.stem)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--openid")
    ap.add_argument("--file", help="改讀本地成績總表(pdf/xlsx),不下載官方連結")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--force", action="store_true",
                    help="連已經全是 pdf 名次的賽事也重跑(改過解析規則後要用)")
    ap.add_argument("--json")
    args = ap.parse_args()

    targets = ([args.openid] if args.openid
               else (targets_all(args.force) if args.all else None))
    if not targets:
        ap.error("需要 --openid 或 --all")
    if args.file and len(targets) != 1:
        ap.error("--file 只能配 --openid 用")

    results, ok, fail, rows, rej, warn, newg = [], 0, 0, 0, 0, 0, 0
    for i, oid in enumerate(targets, 1):
        r = process(oid, apply=args.apply, local=args.file)
        results.append(r)
        if r["status"] == "OK":
            ok += 1
            rows += r["rows"]
            rej += len(r["rejected"])
            warn += len(r["warned"])
            newg += r["newGroups"]
            flag = "!" if r["rejected"] else ("+" if r["newGroups"] else " ")
            print(f"[{i}/{len(targets)}]{flag} {oid:<12} {r['groups']:>3} 組 "
                  f"{r['rows']:>4} 筆  {(r.get('name') or '')[:26]}")
            for g, why in r["rejected"][:3]:
                print(f"        [不收] {g}:{why}")
            if r.get("unsupported"):
                print(f"        [版面不支援] {len(r['unsupported'])} 組需人工:"
                      f"{r['unsupported'][:3]}")
            for g, why in r["warned"][:2]:
                print(f"        [注意] {g}:{why}(比分未收錄該選手,照 PDF 收)")
        else:
            fail += 1
            print(f"[{i}/{len(targets)}]  {oid:<12} {r['status']}")
    print(f"\n完成:成功 {ok} 場、共 {rows} 筆名次;比分沒有的新組別 {newg} 組;"
          f"零星選手對不上 {warn} 組;不收 {rej} 組;無法處理 {fail} 場")
    if args.apply:
        print("已寫入賽事檔 → 接著跑 python scripts/rebuild_index.py")
    if args.json:
        Path(args.json).write_text(
            json.dumps(results, ensure_ascii=False, indent=2, default=list),
            encoding="utf-8")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
