# 羽球賽事資料庫(PWA + 本地留底)

台灣羽球賽事資料庫:賽事資訊、逐場比分、各組名次。核心查詢是「以學校/單位為中心」與
「以選手為中心」的跨賽事查詢。每月以 `/badminton-update` 手動更新,歷史 PDF 以
`/badminton-import` 匯入。

## 三個資料來源

賽事 JSON 與 index.json 都有頂層 `source` 欄位;`sources_common.source_of()` 對舊資料
(沒有該欄位)會由 openid 前綴回推。openid 命名空間:mylivescore 用純數字、
其餘用 `lapgo-{cid}` / `tsba-{年}-{系列}` / `manual-{年}-{slug}`。

| 來源 | openid | 賽事清單 | 逐場比分 | 名次 |
|---|---|---|---|---|
| mylivescore.tw | `250115` | API | API | 由比分推導 `derived`;PDF 匯入 `pdf` 覆蓋 |
| lapgo.com.tw | `lapgo-122` | API | API | 官方成績總表 API → `official`(可到第 5 名) |
| tsbadminton.url.tw | `tsba-2024-會長盃` | 分類頁 HTML | ❌ 無 | 成績圖片視覺解析 + 名冊校對 → `ocr` |

**第四個來源不建賽事,只補內容**:全運會/全中運的官方競賽資訊系統
(`scrape_sportgov.py`,見下文)。那兩場賽事本來就以 mylivescore 的 openid 在庫裡、
只是 API 回空,所以一律**就地補進既有賽事檔**(`source` 維持 mylivescore)。
另建一筆會變成同一場賽事兩張卡片,正是 dedupe 在處理的老問題。

**名次優先序**(`sources_common.merge_standings`,以「組別」為單位取最高者,同組不混用):
`pdf` ≧ `official` > `ocr` > `derived`。

**參賽名單 `entries[]`**:沒有逐場比分的賽事只有得名者查得到(tsba 實測 2,213 人參賽只有
221 人入庫)。`entries[]` 登錄「有出賽」這件事,讓沒得名的選手也搜尋得到:

```json
"entries": [{"group":"U11男單","unit":"北市民權","members":["王綨褘"],"source":"draw"}]
```

`source`:`draw`(賽程表籤表,tsba/sportgov;**LAPGO 抽籤結果 API**)、`signup`(官方報名結果總表,
mylivescore / LAPGO 公告的選手名單 PDF)。LAPGO 的抽籤結果另存 `draws[]`
(`{group,type,format:"pool"|"bracket",pools:[{name,seats:[{pos,unit,members}]}]}`),
`tournament.html` 在參賽名單裡把預賽畫成一格一小組(同組互為對手)。
名單動輒上千人次(267404 豐原主委盃 52 組 1105 人次、tsba-2026-清晨盃 7847 人次),
`tournament.html` 把整段做成可收合的 `details.entries-sec`,**一律預設收起**(2026-09 起;
以前超過 300 人次才收),展開後組別畫成可換行的小標籤、一次只列一組,另有名單內搜尋框,
否則底下的競賽組別與逐場比分會被推到看不見的地方。**這純粹是顯示層的收合,
不影響搜尋** —— search-index 由 `rebuild_index` 直接從賽事 JSON 建,跟前端畫不畫無關。
另有 `entriesCoverage`(對照官方文件自己宣告的人數/組數的覆蓋率)。
`rebuild_index` 只登錄出賽事實、不動勝負;該選手在該賽事既無比分也無名次時,
分片紀錄加 `"e": 1`,前端顯示「僅參賽」。

**「抽籤完就要查得到人」(2026-09 加)**:賽事在抽籤後、比分上線前,API 既沒有比分也
沒有名次,整場一位選手都查不到 —— 但官方報名結果 PDF 早就掛在 `documents[]` 裡了
(264311 羽霸盃 755 人躺了一個月)。`parse_entry_pdf.py` 補上這條,目標寫成**條件**
而不是 openid 清單:「沒比分、沒名次、卻有報名結果 PDF」,新到這個狀態的賽事每個月
會自己被接住。比分上線後該場退出目標集合,但已寫入的 entries 保留(那仍是「誰報了名」
的事實,讓報名了卻沒出賽的人繼續查得到)。

⚠️ **`scrape.py` 的 record 必須把 `entries`/`entriesCoverage` 從 existing 帶過去** ——
那兩個欄位是 PDF 解析來的、API 沒有,不帶就會每月重抓洗掉、再解析一次,無限循環
(目標賽事多半是進行中,每月都重抓)。

**跨來源去重**:同一場真實賽事會被兩個平台各收一次(實測 9 場 mylivescore × lapgo)。
`rebuild_index` 以 openid 為唯一鍵逐檔累加,不去重就會出現兩張卡、選手/單位的場次與
勝負獲獎全部翻倍(實測影響 5,944 位選手)。`scripts/dedupe.py` 自動判定,四項條件全中才算:

1. **來源不同** —— 同來源一律不自動處理。同來源的近似賽名有 130 組候選、**全部是誤判**
   (大專資格賽分區、群岳盃分站、運動 i 臺灣各鄉鎮、小樹苗兩梯…),真重複一組都沒有。
2. 賽名正規化後相似度 ≥ 0.90,且**年份 token 沒有互斥**(「114年…資格賽」與「115年…」
   相似度 0.95、組別全同、公告日期還重疊,只有年份能區分)。
3. **實際比賽日期區間有交集** —— 區間取自 `matches[].date`,沒有比分才退回 `dateStart`。
   不能只看 `dateStart`:357718 的 `dateStart` 是錯的(標 6/14、實際 12/27)。
4. 組別集合 Jaccard ≥ 0.85(組名要正規化:LAPGO 常把組名截斷少了右括號)。

保留 `SOURCE_PRIORITY` 高的那份(mylivescore > manual > lapgo > tsba),另一份(shadow)
**刪檔**並登錄進 `scripts/duplicates.json`,爬蟲之後跳過不再抓。刪除前還要通過
**支配性檢查**:shadow 不能有任何 canonical 缺少的東西(場次更多、獨有組別、名次來源更優先)
—— 任一項不過就只警告不動檔,交給人判斷。**例外是 shadow 獨有的 `entries[]`**(2026-10 改,
使用者決定「mylivescore 有就以 mylivescore 為主」):名單是「誰報了名」的事實、跟平台無關,
`carry_entries` 把組名換成 canonical 的寫法搬進去再刪。起因是福爾摩沙盃 337676 × lapgo-129:
mylivescore 開賽前就有對戰表,但**團體賽只列隊名、隊員要開打才填**,LAPGO 名單上兩個團體組
168 位隊員只有那邊查得到;以前這樣會整組交給人工,兩張卡片並存。
**2026-10-20 擴大成通則**(使用者補充:「框架以 mylivescore 為主,但這是資料庫,
LAPGO 有更多資料就保留」),`absorb_shadow` 一條規則:比分/組別只用 canonical 絕不混;
單值欄位(`FILL_FIELDS`:報名日期、比賽日期、場地、圖片)canonical 是空值才用 shadow 的;
名單與公告文件取聯集(搬來的文件帶 `source` + `carriedFrom`,fetch_docs 才不洗掉);
名次照 `merge_standings`;shadow 的 `schedule` 不搬。補了什麼記在 canonical 的
`supplementedFrom: {shadow: [欄位…]}`。起因同一場:只搬名單就刪檔,lapgo-129 的報名截止日
9/22 跟著消失(mylivescore 寫 0000-00-00),前端一路顯示「報名中」。
⚠️ **shadow 已被阻擋、不會再抓,補進來的是刪檔當下的快照**,所以爬蟲重建 record 時
不可以拿空值蓋掉它 —— `sources_common.keep_existing_values` 擋在 `write_if_changed`
(所有爬蟲的共同出口):`FILL_FIELDS` 新值空、舊值有效就沿用,`carriedFrom` 文件與
`supplementedFrom` 帶過去。entries 不在這裡,各爬蟲有自己的取代規則。
shadow 之後的更新(LAPGO 賽後的官方成績總表)收不到,刻意不做 —— 不會讓任何人變得查得到。另有**斷路器**:單次要刪超過
3% 就整批中止。**支配性檢查不可用名次逐列比對** —— canonical 有 pdf 名次時兩邊逐列本來就
不同(307030 的名次列 Jaccard 只有 0.78),那正是 canonical 較優的證據。

**以獲獎內容比對(2026-08 補)**:上面那套只看賽名,有兩個結構性盲點 —— 同來源一律跳過、
主辦把同一場賽事取兩個完全不同的名字時永遠配不上。`award_overlap_candidates()` 改看實質內容:
日期區間有交集,且 `(選手, 正規化組別, 名次)` 三元組交集 ≥ 4 筆、÷ 較小一方 ≥ 0.15。
**這條不看賽名也不看來源**,實測全庫只命中 1 組、零誤判(門檻放寬到 0.15/4 仍只有那 1 組):

> `628963`「114年度菁英盃全國羽球錦標賽」(342 場比分、名次全 derived)與
> `630550`「114年高雄市羽球社區聯誼賽第5站、第6站」(0 場比分、名次全 pdf)——
> 同場館同日期、組別是子集、22 筆獲獎完全相同,但**賽名相似度只有 0.40**。

命中**只報告不自動刪**(同來源有可能是同場館同週末的兩個賽事,要人工判斷)。shadow 帶著
更權威名次時不能直接刪,用 `dedupe.py --merge <shadow> <canonical>` 先把名次
`merge_standings` 進 canonical 再刪檔登錄。

**正規化契約(最重要)**:`rebuild_index.py` 與 `docs/tournament.html` 都直接讀 mylivescore
原始 match 形狀。新來源必須輸出同樣 14 個 key(全為字串):`groupName / match / date /
time / teamA / teamB / matchtype / stadium / winner / Asidescore / Bsidescore / abstain /
HeadGroup / scoreinfo[]`。沒對上不會報錯,而是**靜默產生空的選手/單位統計**——
改動抓取程式後,務必抽一位該賽事的選手確認勝負統計不是空的。
**連來源自己改版都會踩到**:2026-09 mylivescore 把逐局明細從頂層 `scoreinfo[]` 換成巢狀的
`ScoreList: [{game, scoreinfo[]}]`,而**選手姓名只存在於那一層**;原樣存檔的結果是
11 場、7,823 場次只剩兩個學校名、一位選手都查不到(267404 豐原主委盃 1,240 場全中),
而且沒有任何錯誤訊息。正規化在 `scrape.normalize_match`,守門在
`verify_data.check_match_shape`(欄位不合契約、或「有比分卻零個姓名」→ **錯誤級**)。

## 架構

- `docs/` — PWA(GitHub Pages 站台根目錄;vanilla JS、無 build step、繁中)
  - 頁面:index(賽事列表)、search(選手+單位搜尋)、unit、player、tournament、about
  - `data/index.json` 賽事摘要|`data/search-index-players.json` +
    `data/search-index-units.json` 輕量搜尋索引(搜尋頁載兩檔、單位頁只載 units 那檔)
  - `data/players/{0-15}.json`、`data/units/{0-15}.json` 選手/單位分片(名稱雜湊分 16 片;
    Python `rebuild_index.shard_of` 與 JS `common.js shardOf` 演算法必須一致)
  - `data/tournaments/{openid}.json` 單場賽事完整資料(含逐場比分與官方文件連結)
  - 官方 PDF **不留底**(使用者決定):documents/regulation.pdf/resultPdf 都是外部 URL
- `scripts/update_all.py` — **三來源總入口**,依序跑各 scraper、`fetch_docs`、
  **`parse_bracket_pdf --all --apply`**(2026-12 加入,要排在 parse_result_pdf 之前:
  總成績的組名對齊靠比分裡的組名)、
  **`parse_result_pdf --all --apply`**(2026-08 加入:以前不在月更裡,新到的官方成績 PDF
  要等人想到才手動解)、**`parse_entry_pdf --all --apply`**(2026-09 加入,同一個道理:
  名單掛在 documents 裡沒人讀。**這一步不歸在 mylivescore 底下** —— 名單有兩個來源
  (mylivescore 的「報名結果」、LAPGO 公告的「選手名單」),而且它本來就掃全庫,
  `--only lapgo` 時同樣要跑)、`dedupe`,最後只重建一次索引;
  任一來源失敗不中斷其他來源(`--only`、`--full`、`--stage-results`)
- `scripts/sources_common.py` — 跨來源共用:`source_of` / `merge_standings` /
  `write_if_changed` / `city_from_text` / `NON_BADMINTON` 排除規則 / 帶 cookie 的 `Http` /
  **`normalize_cjk`**(見「注意」段的異體字那條)
- `scripts/fix_cjk_variants.py` — 一次性修既有賽事檔裡的康熙部首/CJK 筆畫(`--apply` 才寫)
- `scripts/scrape.py` — mylivescore:API 抓取+組別標籤+名次推導(`--full`、`--no-index`)
- `scripts/scrape_lapgo.py` — lapgo:比分正規化 + 官方成績總表 → standings
  + **賽事公告(最新消息)→ documents**(2026-09 加,選手名單就在那裡)
  + **抽籤結果 → entries(source=draw)+ draws[]**(2026-09-16 加,開打前的分組籤表)
  + **賽程 → schedule[]**(2026-09-23 加,開打前的日期/時間/對戰;沒有場地)
- `scripts/scrape_tsba.py` — tsba:文件清單 +(`--stage-results`)備妥成績圖與名冊
- `scripts/scrape_sportgov.py` — 全運會/全中運官方競賽資訊系統 → 逐場比分 + 官方頒獎名單
  (`official`);資格賽只有籤表 PDF,收 `entries[]`。**不在 update_all 裡**,新一屆才手動跑
- `scripts/tsba_xlsx.py` — 由籤表 xlsx 抽參賽名冊與比賽日期
- `scripts/tsba_reconcile.py` — 成績圖解析結果 × 名冊校對 → `source:"ocr"` 的 standings
- `scripts/dedupe.py` — 跨來源重複賽事偵測與刪檔(重建索引前跑);
  登錄檔 `scripts/duplicates.json` 同時是爬蟲的阻擋清單
- `scripts/parse_result_pdf.py` — **官方總成績紀錄 PDF → standings(source=pdf)**,
  自動解析成績總表(mylivescore 的 PDF 是可抽文字的向量表格,不必視覺判讀);
  成績總表不在 mylivescore、只能人工取得的少數賽事登錄在 `LOCAL_SUMMARY` → 讀 `Ref/`
  的本地檔(pdf 或 xlsx 版面完全一樣,共用同一支 `scan_table`)
- `scripts/parse_entry_pdf.py` — **官方名單 PDF → entries(source=signup)**,吃五種版面。
  第五種是 **LAPGO 團體名冊**(2026-10 加,`parse_lapgo_roster`,lapgo-145 EMBA 首見):
  表頭同樣是「編號｜隊名｜選手」,但「選手」是橫跨 5 欄的合併格、一隊 20 人疊成 4 列,
  走座標會把第一位選手讀成隊名、四個姓名黏成一串(上線前攔下 153 筆亂碼)。它**有格線**,
  改走 `find_tables()`;判準是表頭三欄之後只剩空格,所以要排在 `is_lapgo` 之前。
  **每頁都重印組別標題**,同名標題是續頁 → 宣告數不可累加(累加會變 61 vs 107)。
  另:寫回 `groups[]` 前組名要先 `normalize_cjk` —— PDF 組名帶 CJK 筆畫(lapgo-32
  「㇐般社會組」)時,不轉會每跑一次就多加一筆同名組別(實測累積到 5 筆)。
  第四種是 **LAPGO 的「抽籤結果」籤表 PDF**(2026-09-23 加,`parse_lapgo_draw`)——
  主辦偶爾只貼籤表不貼名單(lapgo-32 花蓮市長盃 24 頁 23 組,整場零選手可查)。
  空間排版、**無格線**:標題「N.組別：M 隊」自帶宣告數,席位號列**整列都是純數字**
  (標題也有數字但混著中文),席位下方那幾列是單位與姓名,每個 token 歸到
  **x 最近的席位號**(不設絕對距離 —— 長單位名的起點會偏左 40pt 以上)。四個坑:
  (a) **一個席位列的資料會被 ROW_TOL 切成好幾列**(同排籤位垂直差最多 3.3pt,
  剛好超過容差),只取第一列會漏席位;(b) **隊數是奇數時最後一席單獨佔一列**,
  要求「一列至少兩個席位」會讓 3/5/9/11 隊的組各少一隊;(c) 團體組只有隊名沒有隊員,
  整組跳過,**宣告數也要從分母排除**否則覆蓋率憑空少一截;(d) **雙打的兩個姓名黏成
  一個 token**(「鄭柏中張耀文」),姓名 2~3 字不固定、切點無從推定(「張瑋賴業誠」是 2+3)
  → **拿全庫已知選手名當字典**,只採唯一解(實測 24 組樣本 22 唯一解、**0 個多解**、
  2 個無解),切不開就整隊跳過 —— 造出查得到的假選手比漏收嚴重得多。
  **籤表的比分不碰**:勝負要靠座標把勝方節點接回兩個來源席位,錯一個就是假戰績
  (同 `scrape_sportgov` 對資格賽籤表的既有判斷)。實測 21 組 219 隊全部「抽到 = 宣告」。
  另外三種:
  **LAPGO 2024 舊版面(2026-09-23 加,`parse_lapgo_2024`)** 與下面兩種最大的差別是
  **完全沒有欄名表頭那一列**(第一列就是資料),靠欄名判角色的邏輯整份跳過 ——
  lapgo-27 捷豹盃 3 份名單、869 人次因此一直讀不到,那場是「零選手可查」的常客。
  這版**不可用座標切欄**:長隊名的 word 會延伸進姓名欄的 x 範圍(實測某群跨度 152pt),
  以 x 分群會把單位和姓名黏成一群。但它**有格線**(報名結果 PDF 沒有,那才要走座標),
  改用 `find_tables()`:實測 16 頁每頁都是乾淨的 1 張表 × 6 欄(`編號|隊名|姓名` × 2)。
  三個坑:(a) **一頁可以有好幾個組別**,第二個之後的標題在**表格內部**獨佔一列
  (`['40-49歲女雙【共6組】', None, ...]`),只認頁首標題會把後面幾組全算進第一組
  (實測「40-49歲男雙」抽到 26 vs 宣告 7);(b) 續頁不重印標題,組別沿用前頁,
  但要拿編號的組序交叉驗證,對不上就不沿用;(c) 守門分母是**隊數**不是人數,
  got 算不重複的編號數。實測 21 組 497 隊全部「抽到 = 宣告」。
  另外兩種:
  mylivescore 的「報名結果」與 **LAPGO 公告裡的「選手名單」**(2026-09 加)。
  LAPGO 版面是兩欄並排的 `編號｜隊名｜姓名`,組別在表格外的標題列自帶「【共N組】」,
  三個坑:(a) **編號的組序整場跨檔連號**,社會組那份從 27 起跳,所以組序要依出現順序
  綁標題、不能當索引;(b) **雙打/團體的編號格垂直置中、自己獨佔一列**,隊名與姓名都在
  它的上下列 —— 只讀編號那列的隊名會讓團體組隊名全空(lapgo-101 14 隊全中);
  (c) 續頁不重印表頭也不重印標題,表頭要跨頁沿用,但有表頭那頁的表頭以上是頁首大標,
  落進姓名欄會冒出假選手。欄名照 `_LAPGO_ROLES` 判角色、不寫死順序(實測三種寫法:
  `編號｜隊名｜姓名`、`編號｜隊名｜選手`、2024 舊版的 `參加編號｜項目｜隊名(單位)｜姓名`)。
  **單字的姓名格一律丟掉** —— 罕用字遇字型 fallback 會被排到上一列自成一格
  (lapgo-128「施珵𧙗」的𧙗)、隊名溢出也會留一個字,收進去就是查得到的假選手。
  報名結果 PDF **沒有格線**,`find_tables()` 回 0 張表(成績總表才有格線)→ 改用
  `get_text("words")` 的座標:依 y 併列(容差 3pt,不能用固定格線,組別標頭與「共N組」
  常差 0.5pt)、依**相鄰表頭起點的中點**切欄(不能用「表頭起點以右」:儲存格置中排版,
  文字比表頭寬時起點會跑到表頭左邊,704036 團體分頁 66 隊因此整批消失)。
  **例外:2026-10 出現一版沒有「單號」、改以「繳費狀況」開頭的報名結果**(307031 臺中市長盃,
  `is_left_aligned`)—— 它是**靠左**排版,格的起點就是表頭起點,中點界線反而切錯:
  教練欄常塞三、四個姓名,最後一位越過中點落進選手1,解出「陳俐諠柯寶豔」(實測 51 筆)。
  這版改以下一欄起點為界。另外三個坑:團體頁的「繳費狀況組別」「已付款團體」黏成一個 word
  (表頭用 startswith 認);繳費狀況除了「已付款」還有「溢繳」;相鄰兩位隊員偶爾被印成
  同一個 word(「歐陽羽彤吳裔茿」),五字以上能用全庫選手名唯一切開才拆。
  **有「單號」的舊版也會「表頭置中、內容靠左」**(2026-11 修,`anchor_edges`):隊名起點落在中點界線
  左邊 0.5~2pt,整欄併進選手格,而且**列數照樣對得上宣告、覆蓋率顯示 100%**(255140 1,713 筆裡
  1,326 筆黏成「林靖庭臺體大極限」;329591 已上線 143 筆假選手)。判準是**同一個 x 起點底下有
  ≥3 種字數**(置中排版做不到),界線只往左移。改這支後要對全部名單 PDF 做新舊比對,
  以「解出的姓名命中該場比分姓名的數量」當裁判,不能只看覆蓋率。
  資料列判準 `is_data_row`:有單號**或**繳費狀況,且**這兩欄以外還有內容** ——
  279956 的單號比同列低 3.3pt 自成一列,不排掉會一筆算兩列;只認繳費狀況也不行,
  734564 同一張訂單的多隊只在第一隊印繳費狀況。
  表頭有 44 種寫法但欄名自我描述,一律照欄名判角色、不寫死順序;**同一份 PDF 可以有
  兩種表頭**(704036 前 7 頁個人、第 8 頁團體),表頭要逐列跟著換。
  **表頭還可以疊成好幾列**(2026-09 修,全庫 10 份中招):「衣服尺寸1」「參照成績1
  (2025成大盃)」這種欄,欄名被拆到主表頭的上一行與下一行,主表頭那列裡根本沒有它們
  → 少一道 x 界線,置中的尺寸值(XL/2L)落進選手格,解出「陳士智XL」「2L侯靖思」。
  失敗方式是**靜默的**:734564 成大盃 2,234 個姓名只有 53 個對得上比分,程式不會報錯。
  判準是 y —— 堆疊欄名離主表頭不到一般行距的 0.7 倍(3.6pt vs 行距 6.9pt),
  而最近的資料列/組別標頭至少隔一整個行距。268439 更極端:主表頭自己就被拆成兩列。
  **同一格裡「已經出現過的尾巴」要跳過** —— 有些 PDF 把文字疊印兩次做假粗體,
  words 回兩份,接起來變成「張祐榮祐榮」這種不存在的人(285271/301516/808316 共 13 筆
  已寫進庫裡)。只比對「是不是已接內容的尾巴」,不可以用「整串是不是重複兩次」判斷 ——
  「叮咚叮咚」「哈哈哈哈」「菠蘿菠蘿」都是真的隊名。
  **`領隊`/`管理`/`管理員`/`教練N` 欄裡是真人名但不是選手**,收進去會讓幹部多出參賽紀錄。
  守門:以 PDF 自己宣告的「共N組」為分母,抽到/宣告 不在 `[0.9, 1.1]` 就只報告不寫檔。
  **一場可以有好幾份名單**(LAPGO 常拆成個人組/團體組),`signup_docs()` 對 lapgo 全收、
  對 mylivescore 只取最新一份(舊版還留在 documents 裡,全解會把退掉的人收回來),
  **而且要先在「報名結果」裡挑**(2026-10-23 修):主辦抽完籤會貼「抽籤結果」籤表樹,
  日期最新、讀不到表頭,直接取第一份會把之後換版的報名結果擋掉(307031 新版一直沒讀到;
  `--all --force` 實測 21 場因此「讀不到表頭」)。另外**組別標頭可能印在該組前幾列之後**
  (309251 男單標頭排在第 3 列,前兩位被算進女單),`parse_pdf` 讀完整份後以每列自己的
  「項目」欄為準(該值是本份宣告過的組名時);
  
  下載快取的檔名帶 URL 雜湊,主辦換新版時才不會一直讀到過期的那份
- `scripts/parse_bracket_pdf.py` — **官方「成績紀錄」籤表本 PDF → 逐場比分 `matches[]`
  + 參賽名單 `entries[]`(source=draw)**(2026-12-06 加)。對象是 API 回空、主辦每天把結果
  填回整本籤表重新公告的賽事(全國國小盃 334198/338839;檔名「成績紀錄_MMDD」每天換,
  fetch_docs 會跟上最新那份)。賽事層級記 `bracketSource {url,title,date}`(14 key 契約
  不准在 match 上加欄位),同一份 URL 解過就跳過(`--force` 重解);**有 API 比分、
  又沒有 bracketSource 的賽事一律不碰**。scrape.py 在 API 回空時沿用既有 matches,
  所以月更不會把籤表比分洗掉。
  版面:頁首「N、組別 X隊/人/組,Y場,取四名(第三名並列)」;左側座位號,節點標籤
  `Q#n`(資格賽)/`#n`;勝方印在標籤右邊、靠右對齊到下一欄的垂直線,時間在標籤下、
  比分在勝方下(勝方在前)。完全二元樹:第 c 欄第 i 個節點 = 上一欄的 2i、2i+1。坑:
  (a) **座位欄與姓名欄的 x 每頁不同** —— 座位號取「靠右對齊的整數最大的那一群」、
  姓名欄取 Bye 的 x 或最右的 x0 群;單位+姓名黏成一個 word 時用 rawdict 的**字元座標**切
  (假設等寬會差一個字)。
  (b) **標籤與勝方也會黏成一個 span**(「#2市新化國小」,338839 男五 p20 只抓到 13 個節點)
  → `split_labels` 照字元座標拆。
  (c) **雙打勝方只印姓氏縮寫**(「葉/蔡」),兩隊同姓時看**紅線**。紅色的意思是
  「贏了上一場」,兩條進線可能都是紅的;能判勝負的是**勝方那一半的垂直連接線**
  (fill (1,0,0)、寬 <3 的 rect)。只看水平的座位底線,後段輪次會錯 161 場;
  改看垂直線後 1589/1589 與文字判讀一致。
  (d) **資格賽頁不一定印「資格賽」三個字**(338839 女五雙)→ 以結構判:頁面右側有
  `Q25` 這類出口、座位卻沒有 Q 標記,就是資格賽。會內賽座位帶 `Q25` 標記,跨頁對回
  資格賽的勝方(對不上整組不收)。
  (e) 會內賽 4 頁時第 4 頁有迷你籤(121勝…#125/#126/#127);2 頁時跨頁決賽 #63 是
  共用的最後一欄,勝方只印在其中一頁、位置不固定。
  (f) 日期列不在固定高度(338839 在 y=183)→ 取 y<300、最上面那個「同列有日期 token」的「日期」。
  (g) 比分打錯字(212-16 / 221-15 / 19-221)去掉重複的 2 修回;讀不出的比分保留勝負,
  scoreinfo 留姓名不留分數。`X:棄權` = W.O.(輸方記「棄」)、`X:傷棄` = Ret.。
  **團體賽只有隊名與點數**(3:1)、沒有隊員 → scoreinfo 是 [],也不產生 entries
  (同 LAPGO 籤表團體組);`verify_data.check_match_shape` 對有 bracketSource 的賽事
  排除團體賽場次。跨校雙打 teamA 寫「甲／乙」,entries 逐人拆開、各帶自己的單位。
  matchtype:資格賽一律 `資格賽`(**不可寫 R2/R4**,derive_standings 會當成決賽);
  會內賽 `R{N>>c}`,迷你籤準決賽 R4、決賽 R2。名次照頁首規則推(`取四名(第三名並列)`
  → R2 勝方第 1、負方第 2、R4 兩位敗者並列第 3),source=derived 經 merge_standings,
  所以已有 pdf/official/ocr 的組別不動(334198 的 142 筆 pdf 名次原樣保留)。
  組名對齊的優先序:既有 groups/standings 的寫法 > 第一頁統計表的官方組名 > 頁首文字。
  每組都有守門:座位數 = 頁首宣告數、節點數對得上上一層、跨頁 Q 標記對得上、
  勝方對得上兩側;任一項不過就**整組不收**(`[不收]`),比分讀不出之類只是 `[注意]`。
  範圍:`--all` 只處理進行中的,以及有 bracketSource 且結束未滿 60 天的(`FOLLOW_DAYS`);
  其他已結束的舊賽事用 `--backlog` 只看報告,要使用者決定。2026-12-06 實測 backlog 39 場:
  22 場不是籤表本;285270(114 國高中盃個人)10 組過 7 組;其餘 15 場是同一家族的版面
  (青少年 U19/U17、全大運、國高中盃、太平洋盃),因 15 分制、一頁 32 籤等差異目前整組不收。
  這 16 場都只有得名者查得到,299324 更是一位選手都沒有。
- `scripts/rederive_standings.py` — 用現有比分重跑 derive_standings(改過推導規則後跑)。
  **跳過有 bracketSource 的賽事** —— derive_standings 只認 R2/R34,重推會把籤表本依規程給的
  並列第三洗掉(338839 實測 8 → 4 筆),要重算就重跑 `parse_bracket_pdf --force`
- `scripts/pdf_backfill_list.py` — 列出「有官方 PDF 但名次仍非 pdf」的待補清單
- `scripts/rebuild_index.py` — 由 tournaments/*.json 重建索引與分片(匯入後必跑)
- `scripts/verify_data.py` — 資料健檢(連結一致性/索引新鮮度/分片落點/亂碼/缺口),只讀不寫。
  **`check_pdf_standings` 專查我們自己解析 PDF 的結果**(同組別出現兩個第一名 = 多半把兩個
  分組讀成同一組),因為 `check_standings` 對 pdf/official 是整組跳過的。
  **`check_match_shape` 專查逐場比分的形狀**(2026-09-25 加):欄位不合 14 key 契約、
  或「有比分卻一個選手姓名都沒有」→ 錯誤級。來源改版時這是唯一會出聲的地方。
  **只拿打完的場次(有 winner 或 Asidescore)判斷**(2026-10-30 修):開打前的對戰表本來就
  沒有姓名(團體賽隊員要開打才填),333044 縣長盃 141 場未打的團體賽曾被誤報成錯誤級擋部署。
  有 `bracketSource` 的賽事另外排除團體賽場次(籤表本只印隊名與點數,是來源的限制);
  個人賽照樣要帶得到姓名,所以不是整場放行。
  **`check_entry_gaps` 專查「名冊掛在 documents 裡卻沒解析」**(2026-09 加)——
  以前這種漏法是靜默的:官方掛上名單 PDF、沒人去讀,那場就一直零位選手可查。
  它同時是「還沒支援的名單版面」的清單。
  warn 級不擋部署(tsba 早年只有成績圖,那些是真的拿不到)
- `inbox/` — 待匯入 PDF 與 tsba 待解析素材暫放(整個目錄 gitignore)
- `Ref/` — **進版控**的少數官方文件:網路上沒有穩定連結、只能人工取得,而程式又要靠它
  重跑(`parse_result_pdf.LOCAL_SUMMARY`)。這是「官方 PDF 不留底」的唯一例外

## mylivescore.tw API(2026-06 偵察,細節勿憑記憶,以 scrape.py 為準)

- 所有請求都要帶 `Origin` header,否則回 `Forbidden origin`。
- token:`POST https://mylivescore.tw/proxytoc.php` body `{"Account":"officialc","api":"gtoken"}`。
- 賽事清單 `api:mlist`:M_Type=1(羽球)、M_Status 1報名中/2進行中/3已結束;CityName 縣市代碼
  1-22(對照表在 scrape.py)。回應含未跳脫換行,需 `replace(\n→\\n)` 後再 JSON parse。
- 選手賽事 API host 是 IP(`http://172.105.210.232/liveresult/`),由
  `https://livescore.efsoft.net/golivequery.php?openid=X` redirect 動態解析。
  `api:items` 組別、`api:matches` 逐場比分。
- ⚠️ **`api:matches` 的逐局明細是巢狀的 `ScoreList`(2026-09 改版)**,不是舊的頂層
  `scoreinfo[]`,**選手姓名只在這一層**。兩層語意不同,攤平方式也不同
  (`scrape.normalize_match`):個人賽的 ScoreList 只有一項、底下才是逐局 → **逐局各一列**
  (比改版前多了各局比分,改版前那一列放的是整場總分);團體賽**一項 = 一點**、
  底下是該點的逐局 → **一點一列**,不可逐局展開(`rebuild_index` 以 scoreinfo 的列數計
  團體賽的點勝負,展開會讓選手勝負翻三倍),一點打滿兩局以上時該列改記局數(2:1)。
  順帶兩件事:未排點的空位官方填 `"0"` / `"0﹐(5)"`,收進去就是查得到的假選手
  (`_clean_member` 丟掉沒有任何文字的格);雙打的姓名分隔符從 `-` 改成 `/`,
  `split_members` / `splitMembers` 兩種都吃,舊資料不必回頭改。
  ⚠️ **羅馬拼音名字的連字號不是分隔符**(2026-10):「HUANG BO-LUN」「Chang Yi-Jui」以前被拆成
  兩位假選手。但**不能用「英文字母之間不拆」**—— 全庫 93 筆「英文-英文」大多是真的雙打
  (Raymond-Walter、Chan Julia-Lin Austin)。判準是形狀:整串只有一個連字號、沒有其他分隔符、
  而且**只有一側帶空白**(「姓 名-名」)才是一個人;兩側對等就是雙打。實測 8 筆全對,
  混了全形逗號的亂格式(「蘇志展 Jimmy，Su-Lafayette…」)照舊拆。`split_members` ↔
  `splitMembers` 這條規則兩邊要一致。
- ⚠️ **API 會對已經打完的場次回空的 `ScoreList`**:實測 785111 有 21 場、250114 整場
  159 場全空,全庫 233 場裡有 33 場的姓名量比庫裡少一成以上。照抄就是把查得到的選手
  洗成查不到 → `keep_known_names()` 在「新的沒姓名、舊的有」時沿用舊的那一列,
  整場都沒姓名時整場不覆蓋。所以**不要為了統一形狀去跑 `--full`**:
  逐場沿用救得回大部分,但那是把賭注押在 API 當下的心情上。**IsSystem 旗標不可靠**:許多 IsSystem=0
  的地方賽/休閒賽 API 仍回傳完整逐場比分,故 scrape.py 對已結束/進行中賽事一律試抓
  (2026-06 起);少數賽事(全中運會內賽、全運資格賽、部分選拔賽)才真的回空,需 PDF 補。
- 籤表:`http://livescore.mylivescore.tw/draws/{openid}/{groupid}.html`(直接外連)。
- **賽事文件 PDF**(規程/總成績紀錄/賽程表):`POST https://go.mylivescore.link/links.php`
  body `{"OpenID":openid,"api":"news","token":...}`(token 用 `{"Account":"linktree","api":"gtoken"}`,
  Origin 帶 `https://go.mylivescore.link`)。回傳 info[] 含 Cont 標題與 Link PDF 直接下載連結。
  `scripts/fetch_docs.py` 把連結寫進 documents 欄位(只記連結不下載)。
  注意回應 JSON 含原始換行,要用 `json.JSONDecoder(strict=False)`。
- 網站改版時:抓 `matches.html` 找 `matchesmain.js`,看 fetch 端點與 payload。

## lapgo.com.tw API(2026-08 偵察,以 scrape_lapgo.py 為準)

- 免登入。從任一頁面抓 `<meta name="csrf-token">`,之後 POST 都帶 `X-CSRF-TOKEN` + cookie。
- 賽事清單:`POST /getCompetitionByStatus` body `status=all`
  → `{now, sign_up, coming_soon, finish, notyet}`;`type=='羽球比賽'` 才收,
  但**主辦常把籃球/排球/樂樂棒球標成羽球比賽**,要再用賽名過濾(`NON_BADMINTON`)。
- 逐場比分:`POST /web/getSessionScoreGrouped` body `cid={id}` → `{table:[...]}`。
- 官方成績總表:`POST /eventinfo/getResultsSummary` body `cid={id}`(名次到第 5 名)。
- **`show_livescore` 旗標不可靠**(同 mylivescore 的 IsSystem):實測 20 場
  `show_livescore=0` 的已結束賽事有 17 場仍回傳完整比分 → 一律試抓,不看旗標。
- **一列 = 一局(單雙打)或一點(團體)**,依 `(session_group_id, session_num)` 併成一場;
  `point_sum` 是全場局/點數(→ Asidescore/Bsidescore),`score` 是該局分數(→ scoreinfo)。
  `point_count>=10` 是團體賽彙總列,只取第一列並改用 `score` 判勝負。
- **`name` 是「組別+場次代號」不是組別**,代號寫法各主辦不同(`(一)`、`A1-A3`、`[9]`);
  真正的組別是 `session_group_id`,組別名取同 sgid 底下所有 name 的共同前綴。
- 比分與成績總表的**組別名寫法不一致**(`U10女單` vs `U10歲組女單`),
  `align_groups()` 做一對一貪婪配對;不強制一對一會把多組併成一組。
- **報名資料**在 `searchOrder`/`makeOrder` 那條訂單流程後面,不對外。
- ⚠️ **但抽籤結果是公開 API**(2026-09-16 更正:上一版寫「沒有公開的名單端點」是只查了
  `getSessionGroup` 就下結論,漏了下面這支)。賽事頁 `/web/{slug}/score` 的「預賽籤表/決賽籤表」
  下拉選單是 JS 即時畫的,HTML 裡沒有人名:`POST /web/getSessionGroup` body `cid=` 取組別
  (`id` 就是 sid)→ `POST /web/getSessionMapData` body `sid=`。有預賽的組在 `teamData`
  (`numA1` = A 組第 1 位),純淘汰的組 `teamData` 是空的、籤位在 `final_schedule_map`
  (`num12`);有預賽的組的 `final_schedule_map` 是預賽後才排的決賽籤,**不可當名單**。
  籤位值是「單位,姓名 姓名」(沒填單位就只有姓名;搭檔分屬兩校時單位是「甲校/乙校」要拆;
  外文姓名本身含空白,連續非中文 token 併回一人);團體組(`type=group`)只有隊名、沒有隊員。
  主辦公告「抽籤結果出爐」時**不附檔**、只給 /score 連結,所以 `news_documents` 永遠收不到,
  要靠 `scrape_lapgo.draw_data()`:只在**沒有比分**的賽事問(開打後選手已由比分登錄;不限公告期,
  已結束卻始終沒比分的舊賽事也靠它補名單),
  拿到完整籤表(籤位 ÷ `total_team_count` ≥ 0.9)就**整份取代** PDF 選手名單 —— 它是名單確認期
  更正後的版本、組名也和之後的比分一致;`parse_entry_pdf.has_lapgo_draw()` 讓 PDF 名單不再
  加回去(組名不同,加回去同一批人會登錄兩次)。實測 2024 年已結束的 lapgo-34 也照樣回傳。
  ⚠️ **籤位覆蓋率只數籤位、不數人**(2026-10-13):團體組籤位只有隊名,填滿也登錄不到隊員。
  lapgo-145 EMBA 校際盃整份取代後 669 → 30 人次(PDF 團體名冊的 609 位隊員消失)。
  所以籤表登錄得到的**人數**不到既有名單的 90% 時,只存 `draws[]`、名單保留 PDF 那份。
- **但名單有公布,只是藏在「最新消息」裡**(2026-09 補,這是上一條漏掉的半邊):
  `POST /web/getWebContent` body `id={cid}` 回賽事自訂頁面,`type=='news'` 那筆帶
  `news[]`(id/title/updated_at);**清單只有標題,連結要再打
  `POST /getNewsContent` body `id={newsId}`**(回傳整份是 URL-encode 過的 HTML)。
  主辦把**選手名單／抽籤結果／賽程**貼在這裡,檔案掛 Google Drive。實測 62 場有 30 場
  貼了選手名單,而我們一直沒讀 —— 那些賽事在開打前一位選手都查得不到,答案卻早就公開了
  (lapgo-128 大佛盃 39 組 1,413 人躺了 6 天)。`scrape_lapgo.news_documents()` 把這些
  連結寫進 `documents[]`(帶 `source:"lapgo-news"`),`parse_entry_pdf` 再解析成 entries。
- ⚠️ **賽前公告正好落在舊增量條件會跳過的那一段**:選手名單是在「報名截止、還沒開打」時
  貼出來的,那段期間 status 不變、比分也還沒有,舊的 `need` 一路判 False,月更根本不會
  碰到那場。`news_window()`(未結束、或結束未滿 60 天)另外把這些賽事拉回來。
- Drive 的分享連結要正規化成 `/file/d/{id}/view` 再存(各公告寫法不同的 `?usp=` 尾巴會讓
  同一份名單在 documents 裡重複),下載時換成 `uc?export=download&id=`(直接抓 `/view`
  只會拿到一頁 HTML)。
- 網站改版時:抓賽事頁的 `js/web.js`,搜 `url:` 看端點;成績總表在 `js/resultsSummary.js`。

## tsbadminton.url.tw(2026-08 偵察,以 scrape_tsba.py 為準)

中華民國全民羽球發展協會,主辦全民會長盃 / 世界清晨盃 / 羽您有約,歷屆紀錄留在站上。

- **必須帶瀏覽器 User-Agent,否則整站回 HTTP 500。**
- **附件有防盜連**:`/upload_attach/` 只認同站 Referer,外站(含本 PWA)一律 403。
  → `documents[].url` 一律指向明細頁 `hot_{id}.html`,絕不可直接放附件網址。
- 分類頁:`hot_cg105163`(會長盃)、`hot_cg100948`(清晨盃)、`hot_cg118656`(羽您有約);
  歷屆成績:`custom_cg45241`(會長盃)、`custom_cg45240`(清晨盃)。
  解析可見的 `<a href="(hot|custom)_\d+.html">標題</a>` 即可,不必靠 schema.org 區塊。
- **`/upload_attach/{epoch}.{xlsx|pdf}` 的檔名是 unix epoch**,用來當文件日期,
  也用來替標題沒寫年份的文件推年份。
- **成績只有 JPG 圖片**(`/editor_images/`);賽程 xlsx 是空間排版的籤表樹,無法轉逐場比分。
  但籤表裡「單位｜姓名」是真文字,`tsba_xlsx.extract_roster` 抽成名冊,一份資料兩個用途:
  OCR 校對字典 + 賽事的 `entries[]` 參賽名單。
- **籤表有四種排版都要處理**(`extract_roster` 的 A/B/C/D):
  A `序號｜單位｜姓名`(2023 雙打是同列並排、2024 是搭檔在上一列且該列沒有序號)、
  B `序號｜(空)｜姓名`(沒填單位的個人參賽者)、
  C `隊名：｜X隊` + `隊員：｜甲｜乙…`(團體隊伍名單)、
  D **直式**:單位／姓名1／姓名2 疊在同一欄的連續列(2022 的雙打分頁)。
  單位詞彙要**整本活頁簿一起建**,因為直式分頁自己建不出來。
- 組別標題兩種寫法都要認:會長盃短寫法「U9男單」、清晨盃長寫法「30歲男子甲組單打」;
  說明常和標題擠在同一格(「…男單 ：108 人,107 場」),長度門檻要在剝掉說明之後才判斷。
- 宣告人數(`declared_counts`)用來驗證抽取完整度,但**統計表分頁要跳過** ——
  同名標題旁邊的數字是場數之類的別的東西,會蓋掉籤表標題裡的正確答案。
- 賽事日期只有賽程表 xlsx 的日賽程分頁才有(列表頁的日期是公告有效期,不是賽期)。
- 早年附件是 `.xls` 舊二進位格式,openpyxl 讀不了,只收 `.xlsx`。

## 全運會 / 全中運官方競賽資訊系統(2026-08 偵察,以 scrape_sportgov.py 為準)

主辦縣市自架的「運動賽會競賽資訊系統」,兩屆用**同一套 CMS**(路徑、參數、欄位全同),
只有 host 不同:114 全運會 `sport114.yunlin.gov.tw`、115 全中運 `sport115.cyc.edu.tw`。
新一屆就在 `SITES` 加一筆(host + openid + 項目標題對照)再跑一次。

- 端點(`LID` 是運動種類,羽球固定 202):`Score/Instant_List.php?LID=202` 場次清單 →
  `Score/InstantScore.php?FID=&PID=` 逐場成績 → `Score/Instant_ListDetail.php?SSID=`
  團體賽逐點明細 → `Score/Finals_Score.php?FID=` 頒獎名單(名次+單位+選手)。
- **PID 才是「項目」的穩定鍵**,FID 是「項目 × 比賽日」;同 PID 的場次要合成一組。
  只有最後一天的 FID 有頒獎名單連結。
- 項目標題用**整串對照表**換成組別名(對不上就報錯停下,不用拆字規則猜)。全中運沿用
  570139(114 年會內賽)的簡寫「高男團 / 國女單」,兩屆的組別名才對得起來。
- **輪次不可以自己往前推**:全運團體是兩組循環賽再交叉、全運個人是 16 籤全程排名賽
  (輸的人繼續打到定出 1~8 名)、全中運是乾淨的 8 籤淘汰 —— 同樣是「決賽的前一場」,
  前者是循環賽、後者是八強。只認兩件事:雲林站備註欄寫的「第1.2名/第3.4名/第5.6名/
  第7.8名」,以及嘉義站(備註欄全空)由**官方頒獎名單**認出的第 1/2 名與第 3/4 名交手場
  (還要是雙方各自的最後一場)。再往前只補一層「決賽雙方的上一場 = R4」。
- **個人賽同一縣市可以派兩組人**(114 全運男單澎湖縣的王柏崴與劉韋奇同時打準決賽),
  比對「哪一方」時只認單位會撞在一起,要連姓名一起認。
- 局分格是「上行甲方各局、下行乙方各局」,但實測 3/252 列被主辦填成**轉置**的
  「一行 = 一局」(會讀出 21:21 這種平局)。兩種讀法都算一次,拿官方「成績」欄裁決。
- 單位格偶爾接上出賽狀態(「臺南市 請假」)要剝掉;而且狀態字**有時掛在贏的那一方**
  (114 全運男雙第 5 場高雄市標傷退卻 2:0 勝),`abstain` 只登錄輸的那一方。
- W/O 一分未打也**要留一列 scoreinfo** —— 選手名只存在於 scoreinfo,整列略過會讓
  那兩位選手在這場憑空消失;棄權方的分數沿用庫裡既有寫法「棄」。
- **資格賽不進這套系統**:成績只有掛在賽事消息頁附件的籤表 PDF,而且官方「成績總表」
  列的是**晉級名單、不是 1~N 名** → 只收 `entries[]`,不產生 standings。籤表的
  「序號 縣市」+ 下一行姓名可以穩定抽出席位,雙打的搭檔寫在席位行**之前**、中間常插
  進賽程節點文字,所以往回找「同頁、同名的裸縣市行」而不是固定往回數幾行。抽到的
  席位數要對得上籤表標題宣告的人數/組數才收(實測 5 個項目 41/35/40/33/38 全中)。
- 補進來的官方頁面連結在 `documents[]` 帶 `source: "sportgov"`,`fetch_docs` 看到這個
  標記就不會在重抓 links.php 時把它整包洗掉。

## 資料模型重點

- `matches[]` 為 API schedule 原樣:teamA/B=單位名(自由填寫,同校多種寫法,**不做正規化**,
  前端用子字串模糊比對 + 變體合併);**同校寫法由 `common.js unitKey()` 認**(2026-09):
  剝縣市前綴/行政區/分隊字母/學制尾巴後比 core,「四維國小」「中市四維」「臺中市北屯區四維國民小學」
  都是 core「四維」。搜尋頁據此多收(兩者不互相包含,子字串比對會漏);單位頁**預設合併**
  core 相同且縣市、學制不衝突者,但名稱本身既無縣市也無學制(「中正」)時不自動合併;scoreinfo[].memberA/B=選手名(雙打以 - 或 / 連接)。
- `matchtype` 代號:`預賽`、`R{n}` 淘汰賽(R2=決賽、R34=三四名戰)、`F2/F3/F4` 循環決賽。
  **非賽制場次不收錄**(`scrape_lapgo.MATCHTYPE_DROP`:友誼賽/表演賽/熱身賽/交流賽)——
  表演性質的勝負不該計進選手戰績(lapgo-153 律師盃邀請賽 9 場團體友誼賽)。整場略過,
  組別與名次不受影響(名次來自官方成績總表)。略過時會印 `[略過] … 非賽制場次 N 場`,
  這樣「整場都是友誼賽 → 0 場比賽」才不會被誤判成 API 抓取失敗。
- 名次推導(scrape.py derive_standings):R2 勝負=1/2 名、R34=3/4 名、F3/F4 依勝場數。
  **一組同時有 R2 與 F2/F3/F4 = 主籤 + 5~8 名安慰賽,不是循環決賽**(2026-08 修,實測 52 組
  中招):舊寫法把 R2 和 F2 混成 finals 而落進循環賽分支,結果 1~4 名全發給安慰賽選手、
  真正的冠軍一個名次都沒有(277843 國小中年級女生組單打:決賽高紫芸勝,derived 卻給了
  安慰賽冠軍賴品喬)。有 R2 就以 R2 為決賽,F 系列整組忽略。
  官方規則是「依報名組數取 N 名」,決賽敗者不一定有名次 → **PDF 匯入的名次(source=pdf)
  永遠優先**,同組別覆蓋 derived。
- **一組一隊只能有一個名次**(2026-08 修,原本會讓選手的獲獎數翻倍):
  - 循環決賽的 `_entry_key` **團體賽只能以單位為鍵** —— `side_entry` 的 members 取自
    「那一輪」的 scoreinfo,團體賽每輪先發不同,把 members 放進鍵裡會讓同一隊裂成好幾筆、
    各拿一個名次(672515 的田中高中B 同時有第 2 與第 4 名)。個人賽反過來不能只用單位,
    LAPGO 的 unit 常是空字串。
  - **決賽兩隊之一又出現在三四名戰 → 整場 R34 略過**:來源籤表自相矛盾(619483、494323
    的 R4 敗者跑去打決賽),硬給名次會讓同一隊同時是冠軍和季軍。寧可留空號讓 verify 報出來。
  - `rebuild_index` 還有一道保險:同賽事、同正規化組別、同選手只留**最佳名次**。爬蟲修好
    只對重抓後的資料生效,LAPGO 主辦成績總表自己填錯的(lapgo-100 一般男雙同時有第 1、
    第 2 名)只有這層擋得住。同一列 `members[]` 內同名出現兩次(團體賽列出多組配對)也在
    這裡去重。**單位名次不可以 `(單位, 組別)` 去重** —— 同校在同組拿第 1 和第 2 是正常的。
- **名次列除了 group/rank/unit/members/source,還有四個欄位容易漏**(定義在
  `import_pdf_standings.build_entry`,任何寫 standings 的程式都要照做):
  - `memberUnits[]` —— 雙打搭檔分屬兩校時,`unit` 只是**顯示用**的「國體大／彰師大」,
    `memberUnits` 與 `members` 對齊才是逐位歸屬。`rebuild_index` 靠它把每位選手算給
    自己的學校;漏掉會把整串當成一個單位建進單位頁(2026-08 實測生出 43 個假單位)。
    兩人同單位時不寫這個欄位,`unit` 直接放單位名。
  - `promoted: true` —— 排名賽的晉升甲組標記,`tournament.html` 靠它畫「晉甲」標籤。
    規則只有一份:`import_pdf_standings.is_promoted`(乙組單打前 4、雙打前 3)。
  - 賽事層級的 `category`(排名賽/錦標賽/團體賽/全大運/全中運/全運)與 `promotion`
    (晉升規則說明文字):`index.html` 用 category 畫分類標籤,`tournament.html` 在
    `category==="排名賽" && promotion` 時顯示晉升規則說明框。
- 組別命名:官方排名賽 PDF 一律寫「男子組單打」,人工匯入時都整理成「男子單打」。
  `parse_result_pdf.tidy_group` 只在 `resolve_group` 判定 `"new"`(比分裡沒這組、
  名字是我們自己取的)時套用,**有比分可對照的組別一律照比分的寫法**。
- 手動匯入的歷史賽事 openid 格式:`manual-{YYYY}-{slug}`。
- **「取 N 名」只存在於官方文件,推導永遠猜不到**(2026-08 實測):同一場賽事裡各組取的
  名次數不一樣 —— 257164 新羽盃 11 組中,取 1 名 2 組、取 2 名 4 組、取 4 名(1/2/並列 3)
  5 組,而籤表形狀完全一樣。全庫對照官方名次也證實:同樣有八強籤的組別,官方取到第 3 名
  的 85 組、取到第 5 名的 59 組,五五波。→ **有總成績 PDF 就一律以 PDF 為準**,
  沒有的才退回推導,清單用 `pdf_backfill_list.py` 追蹤。
- **並列名次是主流**:官方資料裡 191 組 official + 62 組 pdf 是 `[1,2,3,3]`(兩個並列
  第三、沒有殿軍),`[1,2,3,3,5,5,5,5]` 也很常見。同組同名次出現多筆是正常的。
- **成績總表的儲存格有換行時,有兩種完全不同的意思**,只能靠比分資料分辨:
  (A) 單位名太長被排版折行 ——「臺中市北屯區四維國民小」+「學」,接回去才是單位名;
  (B) 單位與選手擠在同一格 ——「合庫北市大」+「王子維」,最後一行是選手。
  判準是「最後一行是不是這場出現過的選手」。**不能反過來拿「接起來是不是已知單位」判斷**:
  官方 PDF 寫全稱、比分寫簡稱(「四維國小」),對不上會讓團體組全數落空。完全沒有比分可
  對照時(排名賽/全大運 API 回空)才退而用組別名判斷賽制(單打取 1 名、雙打 2 名、團體 0 名)。
- **防線不可以用「字數上限」或「賽制字眼」判斷人名是否合理** —— 實測會誤殺真資料:
  原住民姓名「伊斯瑪哈撒嗯拉嘎夫」9 個字,而本庫隊名極自由、本來就常含賽制字眼
  (「可以靠553拿名次嗎」「單打手的驕傲」「臺中羽球單打團」)。可用的判準是
  「姓名裡包住了單位名」。人工逐列判讀過的賽事(兩支 import_*_standings.py)一律整場跳過。
- **成績總表的表格結構有四個陷阱**(2026-08 修,全庫 226 份 PDF 中 19 場中招,
  失敗方式全是**靜默少收**、不會報錯 —— 改動這支程式後務必比對「組數 × 每組名次數」):
  1. **一個名次表頭底下可以接連好幾個組別**,每組各佔一列(排名賽甲組五個項目共用一個
     「第一名…第八名」表頭)。舊寫法讀完第一組就跳兩三列,其餘整批消失
     (259196 只收到甲組男單與乙組男雙,17 筆;實際是 9 組 72 筆)。
  2. **水平合併的名次表頭格 = 並列名次**,抽文字只會拿到 `['第三名','']`,後面那欄
     看起來沒名次就被丟掉。要看儲存格框線的 bbox 橫跨幾欄(乙組男單 `[1,2,3,3,5,5,5,5]`)。
  3. **分組標籤在表格外面**:「(一)甲組:」「(二)乙組:」是段落標題不是表格內容,
     不撈進來兩張表的項目欄都寫「男子組單打」而撞名互相蓋掉。全大運的「公開組/一般組」
     同理但寫法不同,目前不認 → 靠「同名組別在兩個區塊名次相交就交還人工」擋住。
  4. **「項目」可能佔兩欄**:左欄年齡組(U19/高中組,用 rowspan 併格)、右欄項目
     (男子單打)。只讀左欄會讓單位與姓名整串錯位(788659 曾寫進 13 筆亂碼)。
     判準要兩個條件同時成立:第 1 欄沒有自己的名次表頭,且併進來之後組別名才判得出賽制。
  另:**雙打搭檔分屬兩校時,儲存格上半是兩個單位、下半是兩個姓名**,接起來會黏成
  「國體大彰師大」這種不存在的單位;既有寫法是用全形斜線並列「國體大／彰師大」。
  重跑時**舊的 pdf 名次要整批清掉再寫**(不能只換這次解析到的組別)—— 規則修好後組別名
  常跟著變,舊名的錯誤名次會留著變成兩套並存、選手獲獎翻倍。
  另:**雙打搭檔偶爾只用空白隔開**(331891「余檜 吳秉家」,同表其他格都用 /),
  `clean_name` 刪掉空白就黏成一位假選手(2026-11 修,全庫 4 場 8 筆)。`split_names(cell, k)`
  只在雙打組、只切出 1 人、空白剛好分成 2 段純中文時拆 —— 單打組的「光武 佑香」不能拆。
  另:**有比分可對照時,雙打的「單位⏎甲⏎乙」三行格以前只收最後一行**(2026-12 修):
  甲被接進單位名、再被單位修正剝掉,搭檔就憑空消失。以前這類賽事沒有比分、走不到這條;
  籤表本補上比分後重解 334198,1~5 名掉了 32 位搭檔。改成往回收「也是已知選手」的行,
  最多收 k 行。
  另:**一組人數多過名次欄數時會排成「續列」**(2026-12 修,`full_row`):334198 的「第九名」
  一組 8 人、一列只有 4 格,第二列組別欄空著,跟「上列單位、下列選手」的選手列長得一樣,
  被當成選手列後上下兩位黏成一筆(「立仁國小林雍浩」+「北市民權黃稚翔」,線上曾有 29 筆
  假選手、28 個假單位)。判準是兩列的每一格都已經是完整的「單位⏎選手」(單打 ≥2 行、
  雙打 ≥3 行;選手列只有選手所以不會混淆)。續列要**併進同一筆**,拆成兩筆會被
  finish_summary 當成兩個區塊撞名、整組交還人工。修好後 8 組第 9 名 84 人與籤表本的
  16 強敗方逐人一致;276 份快取的成績 PDF 新舊比對只有 334198 有差異。
  掃全庫「姓名格 = 已知單位 + 1~2 位已知選手」也只有這一場(掃描器對修正前的備份召回 29/29)。
  ⚠️ **`--all --force --apply` 不可在月更裡直接套**(2026-11 實測):除了想修的那幾筆,
  還會改寫 ~10 場的單位名、讓 537403/628963 掉名次列(舊解析結果與現行規則的累積漂移)。
  改規則後要先快照 pdf 名次、`--force` 重跑、逐檔比對,只留預期的差異,其餘 `git checkout`。

## 常用指令

```
python scripts/update_all.py             # 每月增量更新(三來源 + fetch_docs + 成績PDF + 去重 + 重建索引)
python scripts/update_all.py --full      # 全量重抓(對 mylivescore/lapgo 生效)
python scripts/update_all.py --only lapgo        # 只跑單一來源
python scripts/scrape.py          # 只跑 mylivescore(--full / --no-index)
python scripts/scrape.py --only 267404,264311 --no-index   # 只重抓指定賽事(修資料用)
python scripts/scrape_lapgo.py    # 只跑 lapgo(--full / --only {cid} / --dry-run)
python scripts/scrape_tsba.py     # 只跑 tsba(--dry-run / --no-detail)
python scripts/scrape_tsba.py --build-entries   # 由賽程表 xlsx 建參賽名單(缺才抓)
python scripts/scrape_tsba.py --stage-results    # 備妥 tsba 成績圖與名冊供視覺解析
python scripts/tsba_reconcile.py --openid X --input raw.json [--apply]  # 名冊校對
python scripts/scrape_sportgov.py --dry-run   # 全運會/全中運官方系統(--apply 才寫檔)
python scripts/fetch_docs.py      # 更新官方文件連結(增量,不下載;只對 mylivescore)
python scripts/fetch_docs.py --relink   # 不打 API,只重新同步 regulation.pdf/resultPdf
python scripts/dedupe.py --dry-run  # 看重複判定(含獲獎內容比對),不動檔
python scripts/dedupe.py          # 刪除重複賽事檔並登錄(update_all 已內含)
python scripts/dedupe.py --merge 630550 628963   # 先併名次再刪 shadow(人工確認後才跑)
python scripts/parse_result_pdf.py --openid X          # 解析官方總成績 PDF(只看報告)
python scripts/parse_result_pdf.py --openid X --file Ref/成績總表.xlsx --apply  # 讀本地檔
python scripts/parse_result_pdf.py --all --apply       # 全庫套用(--force 連已是 pdf 的也重跑)
python scripts/parse_entry_pdf.py --all                # 官方名單 PDF → 參賽名單(只看報告)
python scripts/parse_entry_pdf.py --all --apply        # 套用(--force 連已有比分的也解析)
python scripts/parse_entry_pdf.py --openid 264311 --apply       # 單場補參賽名單
python scripts/parse_entry_pdf.py --openid lapgo-128 --apply    # lapgo 的名單同一支處理
python scripts/parse_bracket_pdf.py --all              # 籤表本 → 逐場比分(只看報告;--apply 寫入)
python scripts/parse_bracket_pdf.py --openid 338839 --apply    # 賽期間每天:fetch_docs 後跑這行再 rebuild
python scripts/parse_bracket_pdf.py --backlog          # 已結束的舊賽事,只出報告(要不要套由使用者決定)
python scripts/pdf_backfill_list.py                    # 待補 PDF 清單
python scripts/rederive_standings.py --apply           # 改過推導規則後重推(不連網)
python scripts/rebuild_index.py   # 重建索引(匯入後)
python scripts/verify_data.py --summary  # 健檢+新增賽事摘要(部署前跑,exit 1 表示要修)
python -m http.server 8765 -d docs   # 本地預覽
```

部署:GitHub Pages(main branch /docs)。更新資料後 `git add -A && git commit && git push` 即上線。

## 注意

- **「看起來是中文、其實不是中文」的字(2026-09-23)**:主辦打字時輸入法會選到
  康熙部首(`⾧⾺⽟⽻⼩`,U+2E80–U+2FDF)或 CJK 筆畫(`㇐㇠`,U+31C0–U+31EF),
  使用者用正常字就**搜不到那個人** —— 實測全庫累積 331 處、14 場,其中 29 處落在
  選手姓名(「魏建㇐」「黃正㇐」「林⾧謙」「⾺慶璇」,最後一個還在 matches 的 scoreinfo 裡)。
  `sources_common.normalize_cjk` 還原:康熙部首有相容分解、NFKC 轉得回去,**CJK 筆畫沒有**
  (NFKC 原樣不動),只能查表(目前 ㇐→一、㇠→乙)。**刻意逐字元替換而不是整串 NFKC** ——
  整串會把全形英數也轉半形,而隊名本來就很自由(「JH金鴻」「丹尼爾羽球A」),不該一起動。
  治本點在 **`write_if_changed`**(所有來源寫賽事檔的共同出口,擋在這裡才不會每支爬蟲
  各漏一處),正規化放在內容比較**之前**,所以不會每月因為「檔裡是正字、抓回來是異體字」
  而反覆重寫。既有資料用 `fix_cjk_variants.py --apply` 修過一次。
- Windows console 編碼:python 一律 `-X utf8`,stdout 需 reconfigure(腳本已內建)。
- **跨語言契約有三個,改一邊就要改另一邊**:`rebuild_index.shard_of` ↔ `common.js shardOf`、
  mylivescore 的 14 個 match key、`sources_common.effective_dates` ↔ `common.js effectiveDates`
  (含 `DATE_OVERRIDES` 那張表)。
- **賽事狀態由前端即時判定(2026-09 改)**:`common.js effectiveStatus()`,不直接用資料裡的
  `status`。兩個來源對「進行中」的定義本來就不同 —— mylivescore 的 `M_Status=2` 實際語意是
  **「報名截止、賽務進行中」**(抽籤/編排),不是「正在打球」:實測 13 場標 ongoing 的賽事
  全都還沒開賽,而報名截止日全部已過(726019 報名 8/31 截止、12/20 才開打)。LAPGO 沒有可用
  的 status(全是 `normal`),`scrape_lapgo.derive_status()` 只看比賽日期、**不看 registerEnd**,
  於是報名截止後仍留在「報名中」,卡片同時出現「報名中」徽章與「報名已截止」提示而自相矛盾
  (實測 4 場)。統一採 mylivescore 的語意:`今天>dateEnd`→已結束、`今天>=dateStart`→進行中、
  `今天>registerEnd`→進行中、否則報名中;**`registerEnd` 是空值/`0000-00-00` 時改信來源**
(來源不是 registering 就算進行中 —— 337676 福爾摩沙盃報名日期全空、來源標 ongoing、
對戰表都排好了,舊寫法卻一路退回「報名中」);**沒有日期可判的照抄原值**(tsba 早年 10 場缺
  `dateStart`,亂猜會被丟進「報名中」)。另一個好處是 `status` 本來是抓取當下的快照、月更之間
  會過期,改成當場算就永遠是對的。**賽事 JSON 與爬蟲寫入的 `status` 不動**(同 `effective_dates`
  的原則:保持來源忠實,只在顯示時套規則)。
  「報名截止但尚未開賽」的賽事會多一行 `⏳ 報名截止,尚未開賽`,不然使用者會以為球正在打;
  `tournament.html` 的「未使用線上計分系統」那句也要用 `notStarted()` 擋掉,否則會對著一場
  下週才開打的賽事說它沒有比分。
- 賽事日期(2026-08):少數賽事的 `dateStart` 是錯的(整串複製到別場、日期反轉、
  `0000-00-00`),會讓列表排序與年份篩選錯位。`effective_dates` 只在**與實際比分日期完全
  沒有交集時**才改用 `matches[].date` 推得的區間(目前 5 場),「公告 2/28 起、實際 3/1
  開打」這種正常落差一律保留原值。**賽事 JSON 本體不改寫**(保持來源忠實,也避免爬蟲每月
  覆寫→rebuild 再補寫的 git 噪音),所以直接讀賽事檔的 tournament.html 必須自己套同一條規則。
  沒有比分可以回推的錯誤日期只能明列在 `DATE_OVERRIDES`(目前 1 場:531555「114年全中運
  資格賽」標成 2026 年,害它排在「115年…資格賽」前 6 天、看起來像同一場收了兩次)。
  **不可用「賽名年份 vs dateStart 年份」的通則** —— 4 筆不一致裡有 3 筆(342339、507058、
  648140)是「賽事叫 2026 年但前一年 12 月就開打」的正常情形。
- **一場賽事在多個組別得名不是重複**:單打+雙打、個人+團體本來就是不同獎項(廖宥睿在
  746611 拿男雙冠軍、單打團體亞軍、雙打團體亞軍,官方規程確認是三個獨立報名的項目)。
  但 player.html 的 🏆 成績總覽每列都印賽名,同一個賽名連著出現好幾次很容易被當成資料重複,
  所以賽事欄用 `rowspan` 併成一格,標題也寫成「N 個獎項・M 場賽事」。
- **tournament.html 的分段收納(2026-09)**:賽程 → 參賽名單 → 競賽組別 → 逐場比分,
  前三段一律 `details.entries-sec` **預設收起**(賽程 1409 場、名單上千人次、組別 52 個,
  任一段攤開都會把逐場比分推到看不見)。賽程排在名單之前:抽籤後開打前,「幾點打、跟誰打」
  比「有誰報名」即時。純顯示層,不影響搜尋。
- **已排點但還沒打的場次**(抽籤後、開打前):mylivescore 的 `matches[]` 本來就會先給
  對戰雙方與選手姓名,分數是空的。這是好事(**抽籤完就查得到人**),但
  `tournament.html` / `player.html` 印分數前要濾掉空值,否則會印出一排 `:`。
  比分總分也一樣:`Asidescore` 是空的就顯示 `—`,不要顯示 `:`。
  (LAPGO 的 `schedule[]` 是另一回事 —— 那些**未打的場次不可放進 `matches[]`**,
  因為那邊連勝負欄位都沒有,會被 rebuild_index 算進出賽統計。)
- **`groups[].drawUrl` 不再外連(2026-09-23 使用者決定)**,但**欄位保留在資料裡**。
  那是 mylivescore 的 `livescore.mylivescore.tw/draws/{openid}/{groupid}.html`,通的時候是
  真的籤表頁(絕對定位的籤表樹,有選手、單位,**還印著「取4名」**),但抽樣 75 組:
  已結束 40% 通 / 48% 404,進行中 4% 通 / 72% 404,**未開打 0% 通 / 84% 404**
  (籤表頁要等主辦產生才存在)→ 從未開打的賽事點進去必然全死。
  使用者的原則是「有建好的資料庫就不需要外連」。已結束的賽事我們有逐場比分,
  **籤表能給的比分全給了還多給比分**,所以移除外連不損失資訊。
  欄位留著是因為那些頁面印著「取N名」—— 推導永遠猜不到、目前只能靠官方 PDF 的那個資訊,
  這裡有 4,257 組的量(見「取 N 名只存在於官方文件」那條)。
- **從 `matches[]` 重建晉級樹是可行的,但目前刻意不做(2026-09-23 實測)**:
  以「上一輪贏家 = 下一輪某一方」串接,個人賽 194 組**串上+輪空可解釋中位數 96%**
  (83 組 100%),團體賽 7 組中位數 100% —— 但**團體賽只能以單位名串**,
  連 members 一起串會掉到 0%(每輪先發不同,同 `_entry_key` 的老坑)。
  仍有「上一輪輸了卻又出現」的矛盾案例(排名賽/敗部/來源自相矛盾)。
  不做的理由:逐場比分已含籤表的全部資訊且更多,晉級樹只是換個畫法,投入產出比低。
- **unit.html 的長度控制(2026-09)**:單位得獎動輒上百筆(四維國小 113 個獎項・36 場),
  得獎紀錄**依賽事分塊**(`details.award-t`,最近 `AWARD_OPEN`=3 場展開,收起時標題列仍有
  🥇🥈🥉 數量);「得獎紀錄」「參賽履歷」兩段再各自**整段可收合**(`details.sec-fold`),
  收合狀態存 localStorage(`unit-fold-awards` / `unit-fold-history`,讀寫都包 try/catch);
  參賽履歷先畫 `HIST_PAGE`=10 場。同校寫法由 `unitKey()` **預設合併**(見資料模型重點)。
- **LAPGO 賽程已接(2026-09-23)**,寫進 `schedule[]`,見 `scrape_lapgo.schedule_data`。
  `POST /web/searchSession` body `cid=`(`date/group/keyword` 可省)。抽籤後、比分前
  唯一拿得到比賽時間的地方 —— 籤表 API 只給分組不給時間(大佛盃 9/22 18:55 排定、10/09 開打)。
  **只有時間,沒有場地** —— `place_name` 是**日期**不是場地(大佛盃三個值 1009/1010/1011
  對應 10/09~10/11)。`place_num` 是**球場編號**,但**開打當天才排**(大佛盃第一天打完的
  513 場全有 1~10、明後天的全是 null),有值就收成 `court`。舊版這條寫「時間/場地」是錯的。
  ⚠️ **`type` 的語意與比分 API 不同,絕不可套 `MATCHTYPE_MAP`**:比分裡「決賽」= 冠軍賽,
  賽程裡冠軍賽寫 `R2`(每組正好 1 筆),而「決賽」指預賽之後的**決賽階段**、每組數筆
  (大佛盃 98 筆,數量 = 該組小組數)。套下去會把 98 場全標成冠軍賽。原樣保留只當顯示標籤,
  `tournament.html` 的 `SCHED_TYPE` 只翻譯有把握的(R2→冠軍賽、決賽→決賽階段),
  沒把握的代號(lapgo-154 的 `R3`)原樣顯示。
  ⚠️ **只有預賽排得出對戰雙方**(大佛盃 1074/1409),R2/R4/R8/R16 與「決賽」的
  `team_players` 是空的、要等預賽結束,照收但不寫 `sides`,前端顯示「對戰組合待預賽結束後確定」。
  **未打的場次不可放進 `matches[]`** —— 沒有勝負會被 rebuild_index 算進出賽統計。
  `schedule` 是獨立欄位,索引與分片一概不讀。
  **`schedule` 刻意不從 existing 帶過去**(與 `draws` 相反):打完的場次 `matches` 自己就帶
  日期與結果,讓它隨重抓自然消失;讀取失敗(回 None)且還沒有比分時才保留既有的。
  ⚠️ **多天賽事開打後還要繼續問**(2026-10-09 大佛盃第一天打完才發現):舊寫法「有比分
  就不問」讓第 2、3 天的 902 場賽程在第一天晚上整份消失。現在是「沒比分、或賽事還沒結束」
  就問,每列的 `status=="finish"` 濾掉(已在 matches 裡),只留還沒打的。
  同一個坑也在 `groups[]`:有比分時組別只取自 matches,只剩已開打的組(39→13 組),
  所以要從開打前的 `draws[]` 把還沒打的組別補回來。
  實測 62 場 lapgo 裡只有開打前 1~2 週的賽事排得出來(2026-09-23 只有 lapgo-128、lapgo-154),
  其餘未開打的 8 場回 `[]`。
- **檔案大小一律看 gzip,不要看磁碟上的 raw** —— GitHub Pages 對 .json 有 gzip,
  實際傳輸約是 raw 的 1/3(search-index-players 2043KB→669KB、players 分片 1198KB→196KB)。
  `rebuild_index` 印的是 raw,拿它評估使用者流量會高估三倍。
- 選手/單位索引已分片(2026-07):選手/單位頁依名稱雜湊載對應分片(16 片,gzip 最大
  players 196KB / units 85KB)。選手勝負統計(w/l)由 rebuild_index 預算進分片。
- **搜尋索引拆成 players / units 兩檔(2026-08)**:`unit.html` 的 `variantsOf()` 要掃過
  全部單位名找變體(「崑山國小」vs「南市崑山國小」),所以整份 units 索引都要,但
  **players 那半用不到** —— 合成一檔時單位頁得白載 669KB。拆檔後單位頁首載
  960KB→274KB(gzip);搜尋頁兩檔並行載入,總量不變。
  各頁面實際載入(gzip):index 18KB、選手頁 ~215KB、搜尋頁 ~840KB、單位頁 ~274KB。
- 成長速度(2026-08 量測):例行更新讓 search-index 每月增約 40KB raw;
  2026-08-16 從 1734→2415KB 那一跳是加 tsba 來源與 `entries[]` 的一次性結構增量,不是失控。
  下一個要動的門檻是分片數 16→32(選手頁 196→100KB),但那要同步改
  `rebuild_index.shard_of` 與 `common.js shardOf`,選手數再翻倍時再說。
- sw.js shell 快取為 stale-while-revalidate,改前端後不需手動升 VERSION —— **例外是
  「刪掉或改名資料檔」**(如 2026-08 拆 search-index):舊 HTML 還在 shell 快取裡,會去要
  一個已 404 的檔,要升 VERSION 強制換掉 shell+data 快取(代價是全體重載一次)。data 為
  network-first + 3.5s timeout 退回快取。**兩種策略的 fetch 都必須帶
  `{ cache: "no-cache" }`**(2026-08 修):GitHub Pages 對所有檔案都回
  `Cache-Control: max-age=600`,不指定的話 fetch 會直接吃瀏覽器的 HTTP 快取而不碰網路,
  network-first 會退化成「更新後 10 分鐘內都還是舊資料」。實測帶 ETag 驗證回 304、
  下載 0 bytes(完整下載是 199KB),所以幾乎不花流量。
- 名次與比分為自動推導/抓取,about 頁已標注「以官方公告為準」。
- 增量規則(2026-08 調整):scrape 抓回的內容若與現有檔案相同(除 lastUpdated)就不寫檔,
  故「更新 N」是真實變動數;「已結束但無比分」的賽事每月重試,但**名次已由 PDF 補齊者
  不再重試**,需要時用 `--full`。fetch_docs 對結束 60 天內的賽事仍重查,以追上官方換版的
  總成績紀錄;`sync_links()` 讓 `resultPdf` **一律跟 documents 中最新的成績文件**
  (主辦常在賽後隔天補完整版,舊的「成績紀錄MMDD」還留著,不跟就一直指著不完整的舊版),
  `regulation.pdf` 則是既有值仍在 documents 裡就保留(同賽事可能有學生組/成人組多份)。
