# -*- coding: utf-8 -*-
"""跨來源重複賽事去重:同一場真實賽事被兩個平台各收一次時,只留一份。

用法:
    python scripts/dedupe.py --dry-run   # 只看判定結果,不動檔(建議先跑)
    python scripts/dedupe.py             # 處理重複並寫入 duplicates.json
    python scripts/dedupe.py --restore   # 把暫定的 shadow 搬回賽事目錄給爬蟲更新(update_all 開頭)
    python scripts/dedupe.py --reopen lapgo-45,lapgo-60   # 把已定案的配對改回暫定,下次月更重抓重比

為什麼需要:rebuild_index 以 openid 為唯一鍵逐檔累加,重複賽事會讓列表出現兩張卡、
選手/單位的參賽場次與勝負獲獎全部翻倍。

判定規則(四項全部成立才算重複):
  1. 來源不同 —— 同來源一律不自動處理。實測同來源有 130 組近似賽名候選,
     全部是誤判(大專資格賽分區、群岳盃分站、運動 i 臺灣各鄉鎮、小樹苗兩梯…),
     真重複則一組都沒有。這條是整套規則的安全基礎。
  2. 賽名正規化後相似度 >= NAME_RATIO
  3. 實際比賽日期區間有交集 —— 區間取自 matches[].date,沒有比分才退回 dateStart。
     不能只看 dateStart:357718 的 dateStart 是錯的(標 6/14、實際 12/27),
     照著配會配錯對象並漏掉真正的 lapgo-74。任一側算不出區間 → 判定為不重複。
  4. 組別集合 Jaccard >= GROUP_JACCARD

保留**資訊多**的那份(info_score,2026-12-14 使用者決定「以資訊多的網站為主」,
取代先前的「mylivescore 為主」),依序比:查得到的人數 → 名次權威度 → 已打完場次 →
公告文件數;新配對平手才看 SOURCE_PRIORITY,已登錄的配對平手維持現狀(不來回換邊)。
實測(2026-12-14)12 組既有配對照這個順序比,mylivescore 全數勝出 —— lapgo 的比分與人數
沒有多,名次多半只有推導;lapgo 只贏在公告文件,那些照下面的規則搬過來。

資訊量會隨時間變(開打前 mylivescore 有整份對戰表、賽後 LAPGO 才出官方成績總表),
所以**賽事結束未滿 FOLLOW_DAYS 天的配對是暫定的**(provisional):shadow 不刪,搬到
scripts/shadows/;月更開頭 --restore 搬回賽事目錄讓爬蟲照常更新,這裡再比一次,
另一份變多就換邊。過了追蹤期才刪檔、封鎖(爬蟲不再抓)。換邊後舊 openid 的網址由
rebuild_index 輸出的 aliases.json 轉到新的那份。

刪除前還要通過支配性檢查(dominates):shadow 不能有 canonical 完全沒有的組別
(那些組的比分與名次無處可搬),否則只警告不動檔。
shadow 多出來的東西搬進 canonical(absorb_shadow):
  - 逐場比分/組別:只用 canonical,絕不混(混了選手勝負翻倍)
  - 單值欄位(報名日期、圖片、場地):canonical 是空值才用 shadow 的(carry_fields)
  - 事實清單(參賽名單、公告文件):聯集(carry_entries / carry_fields)
  - 名次:shadow 某組的來源比較權威(官方總表/PDF/圖片)時,整組換成 shadow 的(carry_standings)
  - shadow 的 schedule 不搬:canonical 有比分就是重複內容
補了什麼記在 canonical 的 supplementedFrom;月更不洗掉靠 sources_common.keep_existing_values。
"""
import json
import sys
from datetime import date, timedelta
from difflib import SequenceMatcher
from itertools import combinations
from pathlib import Path

from rebuild_index import base_group, split_members
from sources_common import (best_standing_source, effective_dates,
                            group_keys, load_duplicates, match_date_range, merge_standings,
                            is_blank, FILL_FIELDS, norm_group_key, norm_tourn_name,
                            save_duplicates, shadow_openids, source_of, source_priority,
                            standings_rank, year_tokens, SHADOW_DIR)

ROOT = Path(__file__).resolve().parent.parent
TOURN_DIR = ROOT / "docs" / "data" / "tournaments"

NAME_RATIO = 0.90
GROUP_JACCARD = 0.85
# 「獲獎內容」比對的門檻(見 award_overlap_candidates)。實測 336 場全庫只命中 1 組,
# 把門檻放寬到 0.15/4 仍然只有那 1 組,所以這兩個數字有很大的安全邊際。
AWARD_OVERLAP = 0.15
AWARD_MIN = 4
# 斷路器:單次刪除上限。規則若因來源改版而退化,寧可整批中止也不要無聲掃掉整站。
BREAKER_MIN = 3
BREAKER_PCT = 0.03
# 賽事結束後還要追蹤幾天(期間 shadow 暫存、每月重比):LAPGO 的官方成績總表、
# mylivescore 的總成績 PDF 都是賽後才補,同 parse_bracket_pdf / scrape_lapgo 的 60 天。
FOLLOW_DAYS = 60


def load_all():
    out = []
    for p in sorted(TOURN_DIR.glob("*.json")):
        t = json.loads(p.read_text(encoding="utf-8"))
        t["_path"] = p
        t["_src"] = source_of(t)
        t["_name"] = norm_tourn_name(t.get("name", ""))
        t["_years"] = year_tokens(t.get("name", ""))
        t["_groups"] = group_keys(t)
        t["_range"] = match_date_range(t) or _declared_range(t)
        t["_matches"] = len(t.get("matches") or [])
        t["_awards"] = award_triples(t)
        out.append(t)
    return out


def award_triples(t):
    """賽事的獲獎指紋:{(選手, 正規化組別, 名次)}。

    賽名比對抓不到主辦把同一場賽事取兩個不同名字的情形(628963「114年度菁英盃全國羽球
    錦標賽」與 630550「114年高雄市羽球社區聯誼賽第5站、第6站」相似度只有 0.40,
    卻是同場館、同日期、組別是子集、22 組獲獎完全相同)。誰在哪一組拿第幾名是賽事的
    實質內容,兩場不同的賽事不可能大量相同,所以拿它當指紋比賽名可靠得多。
    """
    out = set()
    for s in t.get("standings") or []:
        g = norm_group_key(s.get("group"))
        for nm in s.get("members") or []:
            for nm2 in split_members(nm):
                out.add((nm2, g, s.get("rank")))
    return out


def people_of(t):
    """這份資料裡查得到的人:比分(含已排點未打的場次)、參賽名單、名次的姓名聯集。"""
    out = set()
    for m in t.get("matches") or []:
        for si in m.get("scoreinfo") or []:
            for k in ("memberA", "memberB"):
                out.update(n.strip() for n in split_members(si.get(k) or "") if n.strip())
    for row in list(t.get("entries") or []) + list(t.get("standings") or []):
        for raw in row.get("members") or []:
            out.update(n.strip() for n in split_members(raw or "") if n.strip())
    return out


def info_score(t):
    """資訊量,依序比(tuple 直接比大小):查得到的人數 → 名次權威度 → 已打完場次 → 公告文件數。

    順序照專案的決策準則:先看「這份能讓多少人查得到」;名次權威度是各組最佳名次來源的
    優先度加總(覆蓋的組多、來源越權威越高);比分與文件排在後面。
    """
    played = sum(1 for m in t.get("matches") or [] if m.get("winner") or m.get("Asidescore"))
    return (len(people_of(t)), sum(best_standing_source(t).values()), played,
            len(t.get("documents") or []))


def fmt_score(sc):
    return f"人 {sc[0]}/名次 {sc[1]}/場 {sc[2]}/文件 {sc[3]}"


def in_window(*tours):
    """配對還在追蹤期(任一份沒有結束日期,或最晚的結束日期未滿 FOLLOW_DAYS 天)。"""
    ends = []
    for t in tours:
        ds, de = effective_dates(t)
        if not (de or ds):
            return True
        ends.append(de or ds)
    try:
        last = date.fromisoformat(max(ends))
    except ValueError:
        return True
    return date.today() <= last + timedelta(days=FOLLOW_DAYS)


def _declared_range(t):
    ds, de = effective_dates(t)
    return (ds, de or ds) if ds else None


def _jaccard(a, b):
    return len(a & b) / len(a | b) if (a or b) else 0.0


def is_pair(a, b, cross_source_only=True):
    """回傳 (是否重複, 相似度, 組別 Jaccard)。"""
    if cross_source_only and a["_src"] == b["_src"]:
        return False, 0.0, 0.0
    ratio = 1.0 if (a["_name"] and a["_name"] == b["_name"]) else \
        SequenceMatcher(None, a["_name"], b["_name"]).ratio()
    if ratio < NAME_RATIO:
        return False, ratio, 0.0
    # 年份寫得清楚且不同 → 是不同屆,不可能是同一場
    if a["_years"] and b["_years"] and not (a["_years"] & b["_years"]):
        return False, ratio, 0.0
    ra, rb = a["_range"], b["_range"]
    if not ra or not rb or not (ra[0] <= rb[1] and rb[0] <= ra[1]):
        return False, ratio, 0.0
    gj = _jaccard(a["_groups"], b["_groups"])
    return gj >= GROUP_JACCARD, ratio, gj


def dominates(canonical, shadow):
    """shadow 能不能併進 canonical。回傳 (可以, 不行的理由)。

    只剩一條:shadow 不能有 canonical 完全沒有的組別 —— 那些組的比分無處可搬
    (比分不混用),名次也對不到 canonical 的組名。
    「shadow 場次較多」「shadow 名次較權威」以前也會擋,2026-12-14 改成資訊量決定
    誰是 canonical(info_score)、較權威的名次由 carry_standings 整組搬過來,不再擋。
    刻意不比對名次「逐列」內容:canonical 有 pdf 名次而 shadow 只有 derived 時,
    兩邊逐列本來就不同(307030 的名次列 Jaccard 只有 0.78)。
    """
    extra = shadow["_groups"] - canonical["_groups"]
    if extra:
        return False, f"shadow 獨有組別 {sorted(extra)[:3]}"
    return True, ""


def _canonical_group_names(canonical):
    names = {}
    for g in canonical.get("groups") or []:
        names.setdefault(norm_group_key(g.get("name")), base_group(g.get("name")))
    for s in canonical.get("standings") or []:
        names.setdefault(norm_group_key(s.get("group")), base_group(s.get("group")))
    return names


def carry_standings(canonical, shadow):
    """shadow 名次來源比 canonical 權威的組(官方總表/PDF/圖片 vs 推導或沒有),
    回傳那些組的名次列,組名換成 canonical 的寫法(否則同一組兩套名次並存、獲獎翻倍)。
    推導名次不搬:那是 shadow 比分算出來的,比分不混用,名次也不該混。"""
    names = _canonical_group_names(canonical)
    can_best = best_standing_source(canonical)
    better = {g for g, prio in best_standing_source(shadow).items()
              if prio > standings_rank("derived") and prio > can_best.get(g, 0) and g in names}
    return [{**s, "group": names[norm_group_key(s.get("group"))]}
            for s in shadow.get("standings") or []
            if norm_group_key(s.get("group")) in better]


def carry_entries(canonical, shadow):
    """shadow 有、canonical 沒有的參賽名單列,組名換成 canonical 的寫法後回傳。

    2026-10 福爾摩沙盃(337676 mylivescore × lapgo-129):mylivescore 開賽前就排好了
    對戰表,但**團體賽只列隊名、隊員要等那一點開打才填**,LAPGO 的選手名單卻早就列出
    兩個團體組 168 位隊員。以前「shadow 有名單」就整組交給人工,結果兩張卡片並存;
    直接刪又會讓這些人查不到,報了名卻沒被排上場的隊員更是永遠查不到。
    名單是「誰報了名」的事實,跟哪個平台收錄無關,所以搬進 canonical 再刪
    (scrape.py 會把 entries 從 existing 帶過去,月更不會洗掉)。
    組別在 dominates 已確認是 canonical 的子集,組名換成 canonical 的寫法,
    前端與索引才會把它們跟比分歸在同一組。
    """
    names = _canonical_group_names(canonical)
    have = {(norm_group_key(e.get("group")), tuple(sorted(e.get("members") or [])))
            for e in canonical.get("entries") or []}
    out = []
    for e in shadow.get("entries") or []:
        key = (norm_group_key(e.get("group")), tuple(sorted(e.get("members") or [])))
        if key in have:
            continue
        have.add(key)
        out.append({**e, "group": names.get(key[0]) or e.get("group")})
    return out


def carry_fields(canonical, shadow):
    """shadow 有、canonical 沒有的單值欄位與文件 → (fields dict, documents list)。

    337676 × lapgo-129:mylivescore 的報名日期是 0000-00-00,只搬名單就刪檔,報名截止日
    跟著消失,前端一路顯示「報名中」;LAPGO 公告裡的選手名單/抽籤結果連結也一起不見。
    搬過來的文件帶 source(fetch_docs 重抓 links.php 時才不會整包洗掉)與 carriedFrom。
    """
    fields = {k: shadow[k] for k in FILL_FIELDS
              if is_blank(canonical.get(k)) and not is_blank(shadow.get(k))}
    have = {d.get("url") for d in canonical.get("documents") or []}
    docs = []
    for d in shadow.get("documents") or []:
        if not d.get("url") or d["url"] in have:
            continue
        have.add(d["url"])
        docs.append({**d, "source": d.get("source") or source_of(shadow),
                     "carriedFrom": shadow["openid"]})
    return fields, docs


def absorb_shadow(shadow, canonical_path):
    """把 shadow 多出來的名單、單值欄位、文件寫進 canonical 檔。回傳搬了什麼(list[str])。"""
    can = json.loads(canonical_path.read_text(encoding="utf-8"))
    entries = carry_entries(can, shadow)
    fields, docs = carry_fields(can, shadow)
    stands = carry_standings(can, shadow)
    if not (entries or fields or docs or stands):
        return []
    what = []
    if stands:
        can["standings"] = merge_standings(can.get("standings") or [], stands)
        what.append(f"名次 {len({s['group'] for s in stands})} 組")
    if entries:
        can["entries"] = (can.get("entries") or []) + entries
        if can.get("entriesCoverage") is None and shadow.get("entriesCoverage") is not None:
            can["entriesCoverage"] = shadow["entriesCoverage"]
        what.append(f"參賽名單 {len(entries)} 筆")
    if fields:
        can.update(fields)
        what.append("/".join(fields))
    if docs:
        can["documents"] = (can.get("documents") or []) + docs
        what.append(f"文件 {len(docs)} 份")
    sup = can.setdefault("supplementedFrom", {})
    sup[shadow["openid"]] = sorted(set(sup.get(shadow["openid"], []))
                                   | ({"entries"} if entries else set())
                                   | ({"standings"} if stands else set())
                                   | set(fields) | ({"documents"} if docs else set()))
    canonical_path.write_text(json.dumps(can, ensure_ascii=False, separators=(",", ":")),
                              encoding="utf-8")
    return what


def pick(a, b):
    """新配對:資訊多的當 canonical,平手看來源優先序。回傳 (canonical, shadow)。"""
    ka = (info_score(a), source_priority(a))
    kb = (info_score(b), source_priority(b))
    return (a, b) if ka >= kb else (b, a)


def detect(tours):
    """回傳 (可處理的新 pair, 需人工確認的 pair)。已登錄的配對由 settle() 處理,這裡跳過。"""
    registered = {frozenset((str(p.get("canonical")), str(p.get("shadow"))))
                  for p in load_duplicates()}
    shadows = shadow_openids()
    deletable, review = [], []
    for a, b in combinations(tours, 2):
        if (a["openid"] in shadows or b["openid"] in shadows
                or frozenset((a["openid"], b["openid"])) in registered):
            continue
        ok, ratio, gj = is_pair(a, b)
        if not ok:
            continue
        canonical, shadow = pick(a, b)
        safe, why = dominates(canonical, shadow)
        (deletable if safe else review).append((canonical, shadow, ratio, gj, why))
    return deletable, review


def retire(openid, provisional):
    """把輸掉的那份移出賽事目錄:暫定的搬到 SHADOW_DIR(下次月更再搬回來重比),定案的刪掉。"""
    src = TOURN_DIR / f"{openid}.json"
    keep = SHADOW_DIR / f"{openid}.json"
    if provisional:
        SHADOW_DIR.mkdir(parents=True, exist_ok=True)
        if src.exists():
            src.replace(keep)
    else:
        src.unlink(missing_ok=True)
        keep.unlink(missing_ok=True)


def restore_shadows():
    """月更開頭:暫定的 shadow 搬回賽事目錄,讓爬蟲/PDF 解析照常更新它,dedupe 再比一次。"""
    n = 0
    for pr in load_duplicates():
        if not pr.get("provisional"):
            continue
        keep = SHADOW_DIR / f"{pr['shadow']}.json"
        dst = TOURN_DIR / f"{pr['shadow']}.json"
        if not keep.exists():
            continue                    # 剛 --reopen、還沒抓過:爬蟲會當新賽事抓回來
        if dst.exists():
            # 單獨跑爬蟲已經抓回一份新的 → 以新的為準
            keep.unlink()
            continue
        keep.replace(dst)
        n += 1
    print(f"搬回暫定的重複賽事 {n} 場(爬蟲照常更新,dedupe 會重新比較)")
    return 0


def settle(pairs, dry=False):
    """已登錄的配對:兩份都在賽事目錄時重新比較,資訊多的留下(平手維持現狀),
    輸的那份照追蹤期搬走或刪掉。回傳有變動的配對數。"""
    changed = 0
    for pr in pairs:
        can_id, sh_id = str(pr.get("canonical")), str(pr.get("shadow"))
        cp, sp = TOURN_DIR / f"{can_id}.json", TOURN_DIR / f"{sh_id}.json"
        if not sp.exists():
            continue                    # 定案的(已刪)或暫定但這次沒搬回來的
        if not cp.exists():
            print(f"  [警告] {can_id} 找不到,{sh_id} 留在賽事目錄等人工處理")
            continue
        can = json.loads(cp.read_text(encoding="utf-8"))
        sh = json.loads(sp.read_text(encoding="utf-8"))
        sc_can, sc_sh = info_score(can), info_score(sh)
        swap = sc_sh > sc_can
        win, lose = (sh, can) if swap else (can, sh)
        provisional = in_window(can, sh)
        verdict = "換邊" if swap else "維持"
        state = "暫定" if provisional else "定案(刪檔、封鎖)"
        print(f"  [{verdict}] {win['openid']} ← {lose['openid']}  {state}  "
              f"{fmt_score(info_score(win))} vs {fmt_score(info_score(lose))}  {can.get('name', '')[:28]}")
        if dry:
            continue
        what = absorb_shadow(lose, TOURN_DIR / f"{win['openid']}.json")
        if what:
            print(f"      併入 {lose['openid']} 的{'、'.join(what)}")
        if swap:
            pr.setdefault("swaps", []).append({"date": date.today().isoformat(),
                                               "from": can_id, "to": sh_id})
            pr["canonical"], pr["shadow"] = sh_id, can_id
            pr["shadowUrl"] = lose.get("sourceUrl") or ""
        pr["provisional"] = provisional
        pr["evaluated"] = date.today().isoformat()
        retire(lose["openid"], provisional)
        changed += 1
    return changed


def award_overlap_candidates(tours):
    """以獲獎內容(而非賽名)找重複賽事,**同來源也看**。回傳 [(a, b, 交集數, 重疊率)]。

    賽名比對有兩個結構性盲點:同來源一律跳過,而且主辦把同一場賽事取兩個完全不同的名字時
    永遠配不上。這條線兩個都繞過去,只要求「實際比賽日期有交集」+「獲獎指紋大量重疊」。

    只報告不自動刪:同來源的兩筆有可能是「同場館同週末辦的兩個賽事」,也可能是
    shadow 帶著更權威的名次(630550 是 pdf、628963 是 derived),都需要人工判斷怎麼併。
    """
    out = []
    known = shadow_openids()
    for a, b in combinations(tours, 2):
        if a["openid"] in known or b["openid"] in known:
            continue
        ra, rb = a["_range"], b["_range"]
        if not ra or not rb or not (ra[0] <= rb[1] and rb[0] <= ra[1]):
            continue
        if not a["_awards"] or not b["_awards"]:
            continue
        inter = len(a["_awards"] & b["_awards"])
        if inter < AWARD_MIN:
            continue
        ratio = inter / min(len(a["_awards"]), len(b["_awards"]))
        if ratio >= AWARD_OVERLAP:
            out.append((a, b, inter, ratio))
    return sorted(out, key=lambda r: -r[3])


def same_source_candidates(tours):
    """同來源內符合全部條件的近似賽事,只報告不處理(verify_data 用)。

    同來源的重複幾乎都是誤判(分區賽、分站賽、同名不同梯),所以絕不自動刪;
    但真的出現同來源重複時仍該讓人看見,故保留這條報告線。
    """
    out = []
    for a, b in combinations(tours, 2):
        if a["_src"] != b["_src"]:
            continue
        ok, ratio, gj = is_pair(a, b, cross_source_only=False)
        if ok:
            out.append((a, b, ratio, gj))
    return out


def merge_and_drop(shadow_id, canonical_id, dry=False):
    """把 shadow 的名次併進 canonical,再登錄+刪除 shadow。

    給 award_overlap_candidates 找出來、但 shadow 帶著更權威名次的情形用
    (628963 有 342 場比分但名次全是 derived,630550 沒有比分卻有 pdf 名次)。
    直接刪 shadow 會掉資料,dominates() 也會擋下來,所以要先併再刪。
    """
    sp, cp = TOURN_DIR / f"{shadow_id}.json", TOURN_DIR / f"{canonical_id}.json"
    if not sp.exists() or not cp.exists():
        print(f"[錯誤] 找不到 {sp.name} 或 {cp.name}")
        return 1
    sh = json.loads(sp.read_text(encoding="utf-8"))
    can = json.loads(cp.read_text(encoding="utf-8"))
    merged = merge_standings(can.get("standings") or [], sh.get("standings") or [])
    before = {s.get("source") for s in (can.get("standings") or [])}
    after = {s.get("source") for s in merged}
    print(f"{canonical_id} 名次 {len(can.get('standings') or [])} → {len(merged)} 筆"
          f"(來源 {sorted(before)} → {sorted(after)}),併入 {shadow_id} 的 "
          f"{len(sh.get('standings') or [])} 筆")
    if dry:
        print("(dry-run)未寫檔。")
        return 0
    can["standings"] = merged
    cp.write_text(json.dumps(can, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    what = absorb_shadow(sh, cp)
    if what:
        print(f"{canonical_id} 併入 {shadow_id} 的{'、'.join(what)}")
    pairs = load_duplicates()
    provisional = in_window(can, sh)
    if shadow_id not in shadow_openids():
        pairs.append({"canonical": canonical_id, "shadow": shadow_id,
                      "name": can.get("name", ""), "shadowUrl": sh.get("sourceUrl") or "",
                      "detected": date.today().isoformat(), "provisional": provisional,
                      "note": "人工確認後 --merge;shadow 的名次已併入 canonical"})
    save_duplicates(pairs)
    retire(shadow_id, provisional)
    print(f"已{'暫存' if provisional else '刪除'} {sp.name} 並登錄至 duplicates.json。"
          "接著跑 rebuild_index.py。")
    return 0


def reopen(ids):
    """已定案的配對改回暫定:爬蟲不再封鎖,下次月更把 shadow 重抓回來、重新比較一次,
    過了追蹤期的會在比完、搬完東西後再度定案。改了判定規則、想讓舊配對照新規則重比時用。"""
    pairs = load_duplicates()
    want = None if ids == "all" else {x.strip() for x in ids.split(",") if x.strip()}
    hit = [p for p in pairs if want is None or str(p.get("shadow")) in want]
    for p in hit:
        p["provisional"] = True
    save_duplicates(pairs)
    print(f"改回暫定 {len(hit)} 組:{', '.join(str(p['shadow']) for p in hit)}")
    print("接著讓爬蟲把 shadow 抓回來(update_all,或 scrape_lapgo.py --only ... --no-index),"
          "再跑 dedupe.py。")
    return 0


def main():
    dry = "--dry-run" in sys.argv
    if "--merge" in sys.argv:
        i = sys.argv.index("--merge")
        if len(sys.argv) < i + 3:
            print("用法:python scripts/dedupe.py --merge <shadow openid> <canonical openid>")
            return 1
        return merge_and_drop(sys.argv[i + 1], sys.argv[i + 2], dry)
    if "--restore" in sys.argv:
        return restore_shadows()
    if "--reopen" in sys.argv:
        i = sys.argv.index("--reopen")
        if len(sys.argv) < i + 2:
            print("用法:python scripts/dedupe.py --reopen <shadow openid,…|all>")
            return 1
        return reopen(sys.argv[i + 1])

    pairs = load_duplicates()
    print(f"已登錄重複 {len(pairs)} 組(暫定 {sum(1 for p in pairs if p.get('provisional'))} 組)")
    if any((TOURN_DIR / f"{p.get('shadow')}.json").exists() for p in pairs):
        print("\n== 已登錄的配對重新比較 ==")
        if settle(pairs, dry) and not dry:
            save_duplicates(pairs)

    tours = load_all()
    deletable, review = detect(tours)

    print(f"\n掃描 {len(tours)} 場賽事")

    aw = award_overlap_candidates(tours)
    if aw:
        print(f"\n== 獲獎內容高度重疊({len(aw)} 組,不會自動處理)==")
        for a, b, inter, ratio in aw:
            print(f"  {a['openid']}({a['_src']}) × {b['openid']}({b['_src']})  "
                  f"相同獲獎 {inter} 筆/重疊 {ratio:.2f}")
            print(f"      {a['name'][:38]}  {a['_range']}  比分 {a['_matches']}")
            print(f"      {b['name'][:38]}  {b['_range']}  比分 {b['_matches']}")
            # 建議留資訊多的那份當 canonical(同 pick)
            can, sh = pick(a, b)
            print(f"      → 確認是同一場後:python scripts/dedupe.py --merge "
                  f"{sh['openid']} {can['openid']}")

    if review:
        print(f"\n== 需人工確認({len(review)} 組,不會自動刪除)==")
        for can, sh, ratio, gj, why in review:
            print(f"  {can['openid']} ← {sh['openid']}  相似度 {ratio:.2f}/組別 {gj:.2f}"
                  f"\n      不刪的理由:{why}  ({can['name'][:34]})")

    if not deletable:
        print("\n沒有新的重複賽事。")
        return 0

    print(f"\n== 判定為重複({len(deletable)} 組,資訊多的留下)==")
    print("  保留 openid  來源        ←  移除 openid  來源         相似度 組別  賽名")
    for can, sh, ratio, gj, _ in sorted(deletable, key=lambda d: d[0]["openid"]):
        print(f"  {can['openid']:<12} {can['_src']:<11} ←  {sh['openid']:<12} {sh['_src']:<11}  "
              f"{ratio:.2f}  {gj:.2f}  {can['name'][:34]}")
        print(f"      資訊量 {fmt_score(info_score(can))} vs {fmt_score(info_score(sh))}"
              f"  → {'暫定(shadow 暫存、每月重比)' if in_window(can, sh) else '定案(刪檔、封鎖)'}")
        n = len(carry_entries(can, sh))
        fields, docs = carry_fields(can, sh)
        ns = len({x["group"] for x in carry_standings(can, sh)})
        what = ([f"參賽名單 {n} 筆"] if n else []) + ([f"名次 {ns} 組"] if ns else []) \
            + (["/".join(fields)] if fields else []) + ([f"文件 {len(docs)} 份"] if docs else [])
        if what:
            print(f"      併入 shadow 的{'、'.join(what)}")

    cap = max(BREAKER_MIN, int(len(tours) * BREAKER_PCT))
    if len(deletable) > cap:
        print(f"\n[錯誤] 單次要刪 {len(deletable)} 場,超過上限 {cap} 場 → 全部中止,未刪任何檔案。"
              "\n       請先確認判定規則是否因來源改版而失準(scripts/dedupe.py)。")
        return 1

    if dry:
        print(f"\n(dry-run)未刪檔。確認無誤後跑 python scripts/dedupe.py")
        return 0

    pairs = load_duplicates()
    today = date.today().isoformat()
    for can, sh, _, _, _ in deletable:
        what = absorb_shadow(sh, can["_path"])
        provisional = in_window(can, sh)
        pair = {
            "canonical": can["openid"],
            "shadow": sh["openid"],
            "name": can.get("name", ""),
            "shadowUrl": sh.get("sourceUrl") or "",
            "detected": today,
            "provisional": provisional,
        }
        if what:
            pair["note"] = f"shadow 的{'、'.join(what)}已併入 canonical"
        pairs.append(pair)
        retire(sh["openid"], provisional)
    save_duplicates(pairs)
    print(f"\n已處理 {len(deletable)} 組重複賽事(暫定的 shadow 移到 scripts/shadows/、其餘刪檔),"
          "並登錄至 scripts/duplicates.json。")
    print("接著跑 python scripts/rebuild_index.py 重建索引。")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
