* Pearnly cdx_reindex_runner —— Express FoxPro/DBF 账套的后台 CDX 重建 + 索引回查 + 共享增量写。
*
* 为什么存在:companion 用 python dbf 库写 DBF 记录后,Express 仍看不到该单,因为它靠
* 结构化复合索引 CDX 导航,而 python 侧 reindex 对 CDX 无效。本工具用 Harbour DBFCDX
* 打开 Express 现存 CDX(tag 名/key 全保留)→ REINDEX 重建同名标签 → DbSeek 回查命中,
* 等价于 Express 自带 PACK/Reindex 的索引效果,但无需打开 Express、无需用户值守。
*
* 12-03 起(NLT #1 / #4)收款改为「共享增量写」:APPLY 照 Express 原生的写法共享打开表与 CDX、按 FoxPro / VFP 锁规则加锁
* 逐条执行操作清单,索引由 DBFCDX 随写随更;失败按撤销日志倒序撤回。写法来自 11-12 共享写入实验的 sw_write.prg
* (分支 pearnly/shared-write-exp-f03e6a,docs/work/2026-11-12-shared-write-experiment.md;实验分支本身不合入)。
*
* ★ 必须 GTNUL 编译(hbmk2 ... -gtnul -static -comp=mingw):默认 GTWIN console 驱动在
*   companion 后台无窗口子进程里启动即 hang 死(抓不到控制台)。
*
* 调用:cdx_reindex_runner.exe <ACTION> <DIR> <TABLE> [<TAG> <KEY> <LOG>]
*   REINDEX —— 重建该表全部 CDX 标签;输出 reindex_done=.T. 或 error=...
*   SEEK    —— 切到 <TAG> 索引,DbSeek(<KEY>);输出 seek_found=.T./.F.(+命中字段)
*   SSEEK   —— 同 SEEK,但共享只读打开(共享增量写之后回查用:Express 这时可能开着这张表)
*   TAGS    —— 枚举标签(诊断用)
*   DUMP    —— 共享只读打开,按每个标签的索引顺序列出「标签|行号|键值十六进制」(诊断 / 回归用:增量维护的索引与整表重建逐行比)
*   ROWS    —— cdx_reindex_runner.exe ROWS <DIR> <查询文件> x x <LOG>:共享只读,按索引找行号(写前检查只读要的几行,12-03 NLT)。
*              用的是 FOR .NOT.DELETED() 的标签时多回 live|<序号>(这个查询的结果不含软删行)。
*              查询一行一个:K|编号|表|字段|键值十六进制(已按字段宽度补空格);挑一个键表达式就是这个字段、或以「字段+」开头、
*              没有筛选条件的标签,SEEK 到第一条、往后取到键前缀不再相同;输出 hit|编号|行号(含软删行),找不到合适标签输出
*              F|编号|表|字段|键值十六进制|筛选条件十六进制(去掉空格和括号):只用筛选条件与它相同的标签(例:库存卡只含进货类行的那条),
*              输出 hit|编号|行号|键十六进制(键里就有仓、日期、单号,调用方据此只读要的几行);
*              notag|编号;最后 rows_done=.T.。
* 传 <LOG> 时把结果写到指定文件(companion 走本地临时文件,不在共享账套留垃圾);
* 缺省写 <DIR>\cdx_reindex_runner.log。可选参数可省略(NIL 防御兜底)。
*
* 共享增量写:cdx_reindex_runner.exe APPLY|UNDO <DIR> <清单文件> <撤销日志> <等锁秒数> <LOG>
*   清单(companion shared_write.plan_text,一行一个操作,值都是十六进制):
*     A|表|字段=值;…            追加一行
*     S|表|行号|字段=旧>新;…     比对后改:锁行、锁内重读,每个字段都等于旧值才写新值,否则整批停(conflict=)
*     X|表|行号                  打删除标记(撤销 = 原来没删的取消删除标记)
*     D|表|行号|字段=增量[@旧>新];…  按增量加:锁行、锁内重读、加上去。带「@旧>新」(CC 按读到的值算好的)时锁内当前值仍等于旧值
*                                  就照写那个新值(无并发时与比对后改逐字节相同),不等(别人刚加过)才当前值 + 增量(12-04 照写)
*     M|表|行号|字段=日期;…      取较晚(日期栏):锁行、锁内重读,当前为空或早于给定日期才写(12-04 照写)
*     U|表|取号时行数|字段=号     本单号唯一(12-04 撞号):⓪与②持锁段里核取号之后别人新追加的行(不含本批的),同号(含软删)或
*                                  这一栏空白(别人正在存)就 conflict=,不写任何东西。多栏键「字段=值;字段=值…」(首建 STLOC / GLBAL
*                                  行):未删行每一栏都相同才算撞上(conflict=表:行号:栏1+栏2 taken),不认空白行
*   成功时逐栏回报 D / M 锁内写下(或留下)的值:set=表:行号:字段:值十六进制(数字 / YYYYMMDD,空日期是 8 个空格),CC 读回按它核
*   撤销日志(每一步动手前先写一行):H|表|写前表头32字节 / A|表|行号|第几个操作 / S|表|行号|第几个操作 / D|表|行号|字段=旧>新;… / X|表|行号|第几个操作|原来已删 1/0
*                / M|表|行号|字段=旧>新;…(只记真写了的栏;撤销 = 当前仍是我们写的才写回旧值,被人又改过留对方的,undo_kept=)
*   APPLY 输出:appended=表:行号(每个追加一行)、applied=.T.;失败输出 conflict= 或 error=,并在同一进程里按日志倒序撤回,
*   输出 undone=.T./.F.。UNDO(进程被杀之后由 companion 调)只按日志撤回,输出 undone=.T./.F.。
*   撤回:追加的行把值写回(被打断的空白行也补上,使它进索引)再打删除标记;比对后改的写回旧值;按增量加的减回。
*   追加之后在表头锁内把 Harbour 改掉的年份字节(第 2 字节)与第 29 字节写回写前的值(实验 a0)。

#include "fileio.ch"
#include "dbinfo.ch"

// 拿锁前先探（12-04 主会话定：绝不长时间持着 Express 也要的锁）：Harbour 拿表头 / 索引锁是阻塞等待、不限时（源码 LOCKHANDLER 是
// TODO），被 Express 占着就一直等——等表头时可能还持着别的锁。所以每次要拿这两把锁之前，先用独立句柄「立即失败」探一下
// （LockFree：拿到马上放），最多探 s_nLockSecs 秒；一直被占就回「撞上」，按撤销日志撤回、稍后重写，不进 Harbour 的无限等待。
// 不结束进程（结束可能落在写页面的半中间）。一次 APPLY 里所有等锁（探表头 / 索引、等行锁、整批试锁、表头写回）累计最多
// s_nBudgetSecs 秒（12-04 主会话：保证 runner 自己会结束）；额度用完时剩下的每次只试一次，拿不到就回「撞上」撤回、稍后重写。
// 额度按真正花在等锁上的时间累加（每次等锁前后计时，code review 1204 第 8 条）：以前是从 APPLY 开始算的墙钟期限，大单在慢网络上
// 光追加就超过 30 秒，之后每把锁只试一次、一碰就撤回。撤回另给一份同样的额度（撤回必须走完）。companion 到时限不结束 runner，只记「结果待定」，等它自己结束后按输出与读回定结果

REQUEST DBFCDX

STATIC s_nLog := -1
STATIC s_nLockSecs := 10
STATIC s_nBudgetSecs := 30                       // 一次 APPLY（或一次撤回）累计等锁上限（秒）
STATIC s_nBudgetMs := 0                          // 这份等锁额度（毫秒）；0 = 不限（ROWS 等只读动作）
STATIC s_nUsedMs := 0                            // 这份额度里已经花在等锁上的时间（毫秒，Spent 累加）
STATIC s_hLocked := { => }                      // PreLockAll 锁住、整批写完才放的行（表:行号）
STATIC s_nHeld := 0                              // 整批锁全的时刻（微秒，QpcUs），写完输出持锁时长 held_us=
STATIC s_nHalf := 0                             // 第一行新行写下的时刻（微秒）：到②写完 = Express 可能看到半张单的时长 half_us=
STATIC s_hHdr := { => }                         // 每张追加表：{行数, 追加最长 us, 追加合计 us, 提交最长 us, 提交合计 us}（表头锁在追加里）
STATIC s_cDir := ""                              // 共享增量写的账套目录(BlankFields 按字节写空白要用)
STATIC s_cIdx := ""                              // 现在持着索引锁（DBOI_WRITELOCK / DBOI_READLOCK）的表；空 = 没有
STATIC s_lIdxW := .F.                            // 持的是写锁（.T.）还是读锁
STATIC s_nIdxT := 0                              // 拿到这把索引锁的时刻（微秒）
STATIC s_nIdxN := 0                              // 本次 runner 拿索引锁的次数（idx= 统计）
STATIC s_aSet := {}                              // D / M 锁内写下（或留下）的值：表:行号:字段:值十六进制，成功时输出 set=

PROCEDURE Main(cAction, cDir, cTable, cTag, cKey, cLog)
   LOCAL n, lFound, i, cPath, cStkCod, cDocNum, cSeqNum, cStkDes, oErr
   IF cAction == NIL ; cAction := "" ; ENDIF
   IF cDir == NIL ; cDir := "" ; ENDIF
   IF cTable == NIL ; cTable := "" ; ENDIF
   IF cTag == NIL ; cTag := "" ; ENDIF
   IF cKey == NIL ; cKey := "" ; ENDIF
   IF Empty(cLog)
      cLog := cDir + "\\cdx_reindex_runner.log"
   ENDIF
   n := FOpen(cLog, 1)
   IF n < 0
      n := FCreate(cLog)
   ELSE
      FSeek(n, 0, 2)
   ENDIF
   IF n < 0
      RETURN
   ENDIF
   RDDSETDEFAULT("DBFCDX")
   IF Upper(cAction) == "APPLY" .OR. Upper(cAction) == "UNDO"
      s_nLog := n
      SharedWrite(Upper(cAction), cDir, cTable, cTag, Val(cKey))
      FClose(n)
      RETURN
   ENDIF
   IF Upper(cAction) == "ROWS"
      s_nLog := n
      Rows(cDir, cTable)
      FClose(n)
      RETURN
   ENDIF
   IF Upper(cAction) == "SSEEK" .OR. Upper(cAction) == "DUMP"
      SET EXCLUSIVE OFF
   ELSE
      SET EXCLUSIVE ON
   ENDIF
   FWrite(n, "action=" + cAction + " table=" + cTable + " tag=" + cTag + hb_eol())
   BEGIN SEQUENCE
      cPath := cDir + "\\" + cTable
      IF Upper(cAction) == "SSEEK" .OR. Upper(cAction) == "DUMP"
         Set(_SET_DBFLOCKSCHEME, 3)
         SET DELETED OFF
         USE (cPath) NEW SHARED READONLY VIA "DBFCDX"
      ELSE
         USE (cPath) NEW EXCLUSIVE VIA "DBFCDX"
      ENDIF
      FWrite(n, "used=.T. ordcount=" + LTrim(Str(OrdCount())) + " records=" + LTrim(Str(LastRec())) + hb_eol())
      IF Upper(cAction) == "TAGS"
         FOR i := 1 TO OrdCount()
            FWrite(n, "ord " + LTrim(Str(i)) + " name=" + OrdName(i) + " key=" + OrdKey(i) + hb_eol())
         NEXT
      ELSEIF Upper(cAction) == "SEEK" .OR. Upper(cAction) == "SSEEK"
         OrdSetFocus(cTag)
         lFound := DbSeek(cKey)
         IF lFound
            cStkCod := ""
            cDocNum := ""
            cSeqNum := ""
            cStkDes := ""
            IF FieldPos("STKCOD") > 0
               cStkCod := FieldGet(FieldPos("STKCOD"))
            ENDIF
            IF FieldPos("DOCNUM") > 0
               cDocNum := FieldGet(FieldPos("DOCNUM"))
            ENDIF
            IF FieldPos("SEQNUM") > 0
               cSeqNum := FieldGet(FieldPos("SEQNUM"))
            ENDIF
            IF FieldPos("STKDES") > 0
               cStkDes := FieldGet(FieldPos("STKDES"))
            ENDIF
            FWrite(n, "seek_found=.T. recno=" + LTrim(Str(RecNo())) + " stkcod=" + cStkCod + " doc=" + cDocNum + " seq=" + cSeqNum + " stkdes=" + cStkDes + hb_eol())
         ELSE
            FWrite(n, "seek_found=.F." + hb_eol())
         ENDIF
      ELSEIF Upper(cAction) == "DUMP"
         FOR i := 1 TO OrdCount()
            OrdSetFocus(i)
            dbGoTop()
            DO WHILE ! Eof()
               FWrite(n, OrdName(i) + "|" + LTrim(Str(RecNo())) + "|" + hb_StrToHex(hb_ValToStr(OrdKeyVal())) + hb_eol())
               dbSkip()
            ENDDO
         NEXT
         FWrite(n, "dump_done=.T." + hb_eol())
      ELSEIF Upper(cAction) == "REINDEX"
         REINDEX
         FWrite(n, "reindex_done=.T. ordcount=" + LTrim(Str(OrdCount())) + " records=" + LTrim(Str(LastRec())) + hb_eol())
      ELSE
         FWrite(n, "unknown_action" + hb_eol())
      ENDIF
      CLOSE DATABASES
   RECOVER USING oErr
      FWrite(n, "error=" + oErr:Description + hb_eol())
   END SEQUENCE
   FClose(n)
   RETURN

* ── 按索引找行号 ────────────────────────────────────────────────────────────────────────────

STATIC PROCEDURE Rows(cDir, cQueries)
   LOCAL aParts, cLine, cTable, cField, cKey, nTag, i, cExpr, oErr, nLive, cFor, aQ := {}, aQuery
   SET EXCLUSIVE OFF
   SET DELETED OFF
   Set(_SET_DBFLOCKSCHEME, 3)
   // 12-04 照写锁窗口：同一张表的查询排在一起，整张表的查询包在一次索引读锁里（DBOI_READLOCK：加锁时照常核对索引版本、
   // 丢掉过期缓存，锁内页面只读一次、读到的是一致快照）。以前每次 SEEK / SKIP 各加放一次共享锁、每次重读页面：
   // 按件品找 STCRD 一笔 531 次、持锁合计 2.8 秒，Express 抢这个索引锁只试一次，撞上就报 -120 / 丢分录。
   FOR EACH cLine IN ReadLines(cQueries)
      aParts := hb_ATokens(cLine, "|")
      IF Len(aParts) >= 5 .AND. (aParts[ 1 ] == "K" .OR. (aParts[ 1 ] == "F" .AND. Len(aParts) >= 6))
         AAdd(aQ, { Upper(aParts[ 3 ]), Len(aQ) + 1, aParts })
      ENDIF
   NEXT
   ASort(aQ,,, {| a, b | a[1] + Str(a[2], 8) < b[1] + Str(b[2], 8) })
   FOR EACH aQuery IN aQ
      aParts := aQuery[ 3 ]
      cTable := aParts[ 3 ]
      cField := Upper(aParts[ 4 ])
      cKey := hb_HexToStr(aParts[ 5 ])
      BEGIN SEQUENCE WITH {| e | Break( e ) }
         IF ! Upper(cTable) == s_cIdx
            IdxRelease()
         ENDIF
         IF Select(cTable) > 0
            dbSelectArea(cTable)
         ELSE
            USE (cDir + "\" + cTable) ALIAS (cTable) NEW SHARED READONLY VIA "DBFCDX"
         ENDIF
         IF Empty(s_cIdx)
            IdxHold(cTable, .F.)
         ENDIF
         // 挑键表达式就是这个字段（或以「字段+」开头）的标签：没有筛选条件的优先；Express 自己的标签都带 FOR .NOT.DELETED()
         // （12-03 MRERP03 实测真账套），这种也用，并回 live|序号 告诉调用方这个索引不含软删行
         nTag := 0
         nLive := 0
         FOR i := 1 TO OrdCount()
            cExpr := Upper(StrTran(OrdKey(i), " ", ""))
            IF cExpr == cField .OR. Left(cExpr, Len(cField) + 1) == cField + "+"
               cFor := Upper(StrTran(OrdFor(i), " ", ""))
               IF aParts[ 1 ] == "F"                  // 指明要哪一条筛选条件的标签（空格、括号不计），别的标签一律不用
                  IF StrTran(StrTran(cFor, "(", ""), ")", "") == Upper(hb_HexToStr(aParts[ 6 ]))
                     nTag := i
                     EXIT
                  ENDIF
               ELSEIF Empty(cFor)
                  nTag := i
                  EXIT
               ELSEIF nLive == 0 .AND. (cFor == ".NOT.DELETED()" .OR. cFor == "!DELETED()" .OR. cFor == "NOTDELETED()")
                  nLive := i
               ENDIF
            ENDIF
         NEXT
         IF nTag == 0 .AND. nLive > 0
            nTag := nLive
            Out("live|" + aParts[ 2 ])
         ENDIF
         IF nTag == 0
            Out("notag|" + aParts[ 2 ])
         ELSE
            OrdSetFocus(nTag)
            dbSeek(cKey, .T.)
            DO WHILE ! Eof() .AND. Left(OrdKeyVal(), Len(cKey)) == cKey
               Out("hit|" + aParts[ 2 ] + "|" + LTrim(Str(RecNo())) + iif(aParts[ 1 ] == "F", "|" + hb_StrToHex(OrdKeyVal()), ""))
               dbSkip()
            ENDDO
         ENDIF
      RECOVER USING oErr
         Out("notag|" + aParts[ 2 ] + "|" + oErr:Description)
         IdxRelease()                              // 查询半中出错：先放这张表的读锁（下一条查询再加），并关掉它丢掉半截的锁计数
         IF Select(cTable) > 0
            dbSelectArea(cTable)
            dbCloseArea()
         ENDIF
      END SEQUENCE
   NEXT
   IdxRelease()
   CLOSE DATABASES
   Out("idx_count=" + LTrim(Str(s_nIdxN)))
   Out("rows_done=.T.")
   RETURN

* ── 共享增量写 ──────────────────────────────────────────────────────────────────────────────

STATIC PROCEDURE Out(cLine)
   FWrite(s_nLog, cLine + hb_eol())
   RETURN

STATIC PROCEDURE SharedWrite(cAction, cDir, cPlan, cUndo, nLockSecs)
   LOCAL aOps := ReadLines(cPlan), aDone := {}, hHeads := { => }, nUndo, i, oErr, cFail := "", lConflict := .F.
   LOCAL aParts, cKind, cTable, aRes, nA0
   IF nLockSecs > 0
      s_nLockSecs := nLockSecs
   ENDIF
   s_cDir := cDir
   SET EXCLUSIVE OFF
   SET DELETED OFF
   Set(_SET_DBFLOCKSCHEME, 3)                    // VFP:与 Express 同位(11-12 实验 P0 / P1 / a0)
   s_hLocked := { => }
   s_nHeld := 0
   s_nHalf := 0
   s_hHdr := { => }
   s_aSet := {}
   NewBudget()
   IF cAction == "UNDO"
      aDone := ReadLines(cUndo)
      Out("undone=" + iif(Undo(cDir, aOps, aDone, hHeads), ".T.", ".F."))
      UndoClose(cDir, hHeads)
      RETURN
   ENDIF
   Out("ops=" + LTrim(Str(Len(aOps))))
   IF Empty(aOps)
      Out("error=empty plan " + cPlan)
      Out("undone=.T.")
      RETURN
   ENDIF
   nUndo := FCreate(cUndo)
   IF nUndo < 0
      Out("error=cannot create undo log")
      Out("undone=.T.")
      RETURN
   ENDIF
   BEGIN SEQUENCE WITH {| e | Break( e ) }
      // 两段做（12-04 两台实测）：
      // ① 先追加本单的新行（每行在 dbAppend 里锁表头→追加→放，不持任何已有行的锁）。
      // ② 最后对本批要改的已有行（比对后改 / 增量 / 删除标记）做一个短临界区：按「表名 + 行号」固定顺序逐行试锁、不等待，
      //    任一行锁不到就全部放开、退避后整批重试（不持一个等一个，不与 Express 互等）；锁全后逐栏比对，全对上才写，写完即放。
      //    以前整批（含追加）都持着行锁，跨网络一笔进货持锁 3.4 秒，另一台 / Express 锁不到；先锁后写也避免了先改 STMAS 到 STLOC
      //    才撞上、撤不回。②里撞上或锁不到：撤回①追加的行（只有我们自己的行，撤得干净），回 conflict= 由 CC 稍后重写。
      // ⓪ 追加之前先试一遍：要改的已有行锁得到、旧值都对得上才往下（立刻放开）；锁不到 / 对不上就什么都不写、回 conflict=
      //    （12-04 实测：Express 卡在报错框一直占着行，CC 每次重试都先追加再撤回，白用掉 46 个单号）。只是预检，②照旧锁内再比一次。
      aRes := PreLockAll(cDir, aOps, hHeads, nUndo, aDone)
      IF aRes[1]
         aRes := CheckUnique(cDir, aOps, hHeads, nUndo, aDone)   // 本单号唯一：⓪也核一次，取号后别人已存同号就一个字节不写
      ENDIF
      UnlockAll()
      IF ! aRes[1]
         cFail := aRes[2]
         lConflict := Left(cFail, 9) == "conflict="
      ENDIF
      s_nHeld := 0
      nA0 := QpcUs()
      // 12-04 照写锁窗口：追加时索引锁照 Harbour 原生逐行加放——每次只包住改索引那一下（跨网络约 1 ms）。试过按表一把
      // DBOI_WRITELOCK 包住全部追加：跨网络时把表头锁、写行的往返也包了进去，GLJNLIT 独占 217–389 ms、STCRD 580–700 ms，反而更长，
      // 已退回。写行只写回不落盘（dbGoto），落盘在关表时、不持任何锁。
      FOR i := 1 TO iif(Empty(cFail), Len(aOps), 0)
         aParts := hb_ATokens(aOps[i], "|")
         IF aParts[1] == "A"
            IF s_nHalf == 0
               s_nHalf := QpcUs()                    // 第一行新行写下去之前：Express 从这一刻起可能看到半张单
            ENDIF
            OpenTable(cDir, aParts[2], hHeads, nUndo, aDone)
            aRes := DoAppend(aParts[2], Pairs(aParts[3]), i, nUndo, aDone)
            IF ! aRes[1]
               cFail := aRes[2]
               lConflict := Left(cFail, 9) == "conflict="
               EXIT
            ENDIF
         ENDIF
      NEXT
      Out("append_us=" + LTrim(Str(Int(QpcUs() - nA0))))
      IF Empty(cFail) .AND. ! Empty(GetEnv("PEARNLY_RUNNER_PAUSE_MS"))
         // 只给两台实测用：①②之间停这么久（量 / 演示 Express 看到半张单、①后崩溃靠撤销日志撤回），产品不设这个变量
         hb_idleSleep(Val(GetEnv("PEARNLY_RUNNER_PAUSE_MS")) / 1000)
      ENDIF
      IF Empty(cFail)
         aRes := PreLockAll(cDir, aOps, hHeads, nUndo, aDone)
         IF aRes[1]
            // 本单号唯一（12-04 撞号）：②最终持锁段里（计数器那一行已锁住）核取号之后别人新追加的行，同号或空白（正在存）就撞上
            aRes := CheckUnique(cDir, aOps, hHeads, nUndo, aDone)
         ENDIF
         IF ! aRes[1]
            cFail := aRes[2]
            lConflict := Left(cFail, 9) == "conflict="
         ENDIF
      ENDIF
      IF Empty(cFail) .AND. ! Empty(GetEnv("PEARNLY_RUNNER_HOLD_MS"))
         // 只给两台实测用：②锁全之后、写之前持着锁停这么久（制造必然碰撞，看 Express 遇到我们的行锁怎么做），产品不设这个变量
         hb_idleSleep(Val(GetEnv("PEARNLY_RUNNER_HOLD_MS")) / 1000)
      ENDIF
      FOR i := 1 TO iif(Empty(cFail), Len(aOps), 0)
         aParts := hb_ATokens(aOps[i], "|")
         IF aParts[1] == "A" .OR. aParts[1] == "U"
            LOOP
         ENDIF
         cKind := aParts[1]
         cTable := aParts[2]
         OpenTable(cDir, cTable, hHeads, nUndo, aDone)
         DO CASE
         CASE cKind == "A"
            aRes := DoAppend(cTable, Pairs(aParts[3]), i, nUndo, aDone)
         CASE cKind == "S"
            aRes := DoSwap(cTable, Val(aParts[3]), Pairs(aParts[4]), i, nUndo, aDone)
         CASE cKind == "D"
            aRes := DoAdd(cTable, Val(aParts[3]), AddPairs(aParts[4]), nUndo, aDone)
         CASE cKind == "M"
            aRes := DoLatest(cTable, Val(aParts[3]), Pairs(aParts[4]), nUndo, aDone)
         CASE cKind == "X"
            aRes := DoErase(cTable, Val(aParts[3]), i, nUndo, aDone)
         OTHERWISE
            aRes := { .F., "unknown op " + cKind }
         ENDCASE
         IF ! aRes[1]
            cFail := aRes[2]
            lConflict := Left(cFail, 9) == "conflict="
            EXIT
         ENDIF
      NEXT
   RECOVER USING oErr
      IF HB_ISSTRING(oErr:Cargo) .AND. oErr:Cargo == "busy"   // 打开表时索引被别人长占（OpenTable 探锁）：撞上，稍后重写
         cFail := "conflict=index busy " + oErr:Operation
         lConflict := .T.
      ELSE
         cFail := "error=" + oErr:Description + " op=" + oErr:Operation + " oscode=" + LTrim(Str(oErr:OsCode))
      ENDIF
   END SEQUENCE
   FClose(nUndo)
   IF Empty(cFail)
      UnlockAll()                                 // 先放②的行锁（行已写回服务器），再关表落盘：落盘不在持锁段里
      IF s_nHeld > 0
         Out("held_us=" + LTrim(Str(Int(QpcUs() - s_nHeld))))
         s_nHeld := 0
      ENDIF
      CLOSE DATABASES
      IF s_nHeld > 0                              // ②临界区：第一把行锁拿到 → 最后一把放开（CLOSE DATABASES）
         Out("held_us=" + LTrim(Str(Int(QpcUs() - s_nHeld))))
      ENDIF
      IF s_nHalf > 0                              // 半张单可见：第一行新行写下 → ②写完放锁
         Out("half_us=" + LTrim(Str(Int(QpcUs() - s_nHalf))))
      ENDIF
      HdrOut()
      Out("idx_count=" + LTrim(Str(s_nIdxN)))
      PatchHeads(cDir, hHeads)
      FOR i := 1 TO Len(aDone)
         aParts := hb_ATokens(aDone[i], "|")
         IF aParts[1] == "A"
            Out("appended=" + aParts[2] + ":" + aParts[3])
         ENDIF
      NEXT
      FOR i := 1 TO Len(s_aSet)
         Out("set=" + s_aSet[ i ])
      NEXT
      Out("applied=.T.")
      RETURN
   ENDIF
   Out(iif(lConflict .OR. Left(cFail, 6) == "error=", cFail, "error=" + cFail))
   Out("undone=" + iif(Undo(cDir, aOps, aDone, hHeads), ".T.", ".F."))
   UndoClose(cDir, hHeads)
   RETURN

STATIC FUNCTION ReadLines(cFile)
   LOCAL aOut := {}, cLine
   FOR EACH cLine IN hb_ATokens(StrTran(MemoRead(cFile), Chr(13), ""), Chr(10))
      IF ! Empty(cLine)
         AAdd(aOut, cLine)
      ENDIF
   NEXT
   RETURN aOut

STATIC PROCEDURE Journal(nUndo, aDone, cLine)
   // 撤销日志:先落盘再动手(进程被杀时 companion 按它调 UNDO)
   IF nUndo >= 0
      FWrite(nUndo, cLine + hb_eol())            // FWrite 不经缓冲直接写到系统:进程被杀也留得住
   ENDIF
   AAdd(aDone, cLine)
   RETURN

STATIC FUNCTION Pairs(cText)
   // 「字段=值;…」→ {{字段, 值文字}};值是十六进制。比对后改的值是「旧>新」,拆成 {字段, 旧, 新}
   LOCAL aOut := {}, cPair, nEq, cVal, nGt
   FOR EACH cPair IN hb_ATokens(cText, ";")
      nEq := At("=", cPair)
      IF nEq > 1
         cVal := SubStr(cPair, nEq + 1)
         nGt := At(">", cVal)
         IF nGt > 0                               // 栏名带 ~ = 派生栏（例 STMAS.UNITPR，由别的栏算出）：撤回时被人改过就留对方值
            AAdd(aOut, { Upper(StrTran(Left(cPair, nEq - 1), "~", "")), hb_HexToStr(Left(cVal, nGt - 1)), ;
                         hb_HexToStr(SubStr(cVal, nGt + 1)), Right(Left(cPair, nEq - 1), 1) == "~" })
         ELSE
            AAdd(aOut, { Upper(Left(cPair, nEq - 1)), hb_HexToStr(cVal) })
         ENDIF
      ENDIF
   NEXT
   RETURN aOut

STATIC PROCEDURE OpenTable(cDir, cTable, hHeads, nUndo, aDone)
   LOCAL cHead, oErr
   IF Select(cTable) > 0
      dbSelectArea(cTable)
      RETURN
   ENDIF
   // 打开带结构化索引的表时 Harbour 先加一把不限时的共享读锁读索引头（12-04 A层接手6 Procmon：别人长占 CDX 锁时 runner 卡在
   // USE 里等到对方放锁，APPLY 50 秒、撤回 75 秒，额度管不住）。先「立即失败」地探（计入额度），等不到就当索引忙：
   // APPLY 回 conflict=index busy（CC 稍后重写），撤回记 undo_failed=…index busy（CC 留撤销日志、下次启动重撤）
   IF ! ProbeLock(cDir + "\" + cTable + ".CDX", WaitMs())
      oErr := ErrorNew()
      oErr:Description := "index busy"
      oErr:Operation := cTable
      oErr:Cargo := "busy"
      Break(oErr)
   ENDIF
   IF ! hb_HHasKey(hHeads, cTable)
      cHead := ReadHead(cDir + "\" + cTable + ".DBF")
      hHeads[ cTable ] := cHead
      Journal(nUndo, aDone, "H|" + cTable + "|" + hb_StrToHex(cHead))
   ENDIF
   USE (cDir + "\" + cTable) ALIAS (cTable) NEW SHARED VIA "DBFCDX"
   IF NetErr()
      Break(ErrorNew())
   ENDIF
   RETURN

STATIC FUNCTION WaitMs()
   // 这一次等锁最多等多久（毫秒）：单次不超过 s_nLockSecs，也不超过本次额度剩下的；额度用完回 0（只试一次）
   IF s_nBudgetMs == 0
      RETURN s_nLockSecs * 1000
   ENDIF
   RETURN Max(0, Min(s_nLockSecs * 1000, s_nBudgetMs - s_nUsedMs))

STATIC PROCEDURE NewBudget()
   // 开一份新的等锁额度（APPLY 开始、撤回开始各一份）
   s_nBudgetMs := s_nBudgetSecs * 1000
   s_nUsedMs := 0
   RETURN

STATIC PROCEDURE Spent(nT0)
   // 这次等锁（从 nT0 起，hb_MilliSeconds）花的时间记进额度
   s_nUsedMs += Max(0, hb_MilliSeconds() - nT0)
   RETURN

STATIC FUNCTION ProbeLock(cFile, nMs)
   // LockFree 外加记账：探锁等了多久算进额度
   LOCAL nT0 := hb_MilliSeconds(), lFree := LockFree(cFile, nMs)
   Spent(nT0)
   RETURN lFree

STATIC FUNCTION WaitLock(nRec)
   LOCAL nT0 := hb_MilliSeconds(), nEnd := nT0 + WaitMs()
   DO WHILE .T.
      IF dbRLock(nRec)
         Spent(nT0)
         RETURN .T.
      ENDIF
      IF hb_MilliSeconds() > nEnd
         Spent(nT0)
         RETURN .F.
      ENDIF
      hb_idleSleep(0.1)
   ENDDO
   RETURN .F.

STATIC FUNCTION Typed(nF, cText)
   // 文字 → 这一栏的值(C 原样字节;N/F/B/Y/I 按数字;D 用 YYYYMMDD;L 用 T/F)
   LOCAL cT := dbStruct()[ nF ][ 2 ]
   DO CASE
   CASE cT $ "NFBYI"
      RETURN Val(cText)
   CASE cT == "D"
      RETURN hb_SToD(cText)
   CASE cT == "L"
      RETURN cText == "T"
   ENDCASE
   RETURN cText

STATIC FUNCTION Same(nF, cText)
   LOCAL cT := dbStruct()[ nF ][ 2 ], xV := FieldGet(nF)
   DO CASE
   CASE cT $ "NFBYI"
      RETURN Abs(xV - Val(cText)) < 0.000001
   CASE cT == "D"
      RETURN DToS(xV) == cText
   CASE cT == "L"
      RETURN xV == (cText == "T")
   ENDCASE
   RETURN RTrim(xV) == RTrim(cText)

STATIC FUNCTION NumText(nF)
   // 这一栏当前值 → 撤销日志里的文字(数字记 12 位小数:双精度栏(B)写回时与原值逐位相同,只记到分位会差最后一位)
   LOCAL cT := dbStruct()[ nF ][ 2 ], xV := FieldGet(nF)
   IF cT $ "NFBYI"
      RETURN LTrim(Str(xV, 40, 12))
   ENDIF
   RETURN ""

STATIC PROCEDURE Prefetch(cTable, aVals)
   // 锁外预读（12-04 主会话：把锁内时间压到最小）：追加新行之前，按这一行的新值逐标签求键（含 FOR 条件），在一次读锁里
   // 按键 SEEK，把新键要插入的那条路径上的索引页读进本工作区的页缓存。随后改索引时 Harbour 加写锁、核对索引版本：
   // 没人改过就直接用缓存页、锁内只剩写回；有人改过就丢掉缓存、照现在的读法——只影响快慢，不影响写出的内容。
   // 求键在一个空工作区里做：字段名临时作 PRIVATE 变量（值 = 新行的值，没给的栏是空白），宏求值时按变量取。
   // 任何一步出错就放弃预读（不影响写入）。PEARNLY_RUNNER_NOPREFETCH=1 关掉（只供实测对照）。
   LOCAL aStru, aName := {}, aVal := {}, i, nF, aTag := {}, nTags, xKey, lFor, oErr, nT, nSeek := 0
   IF GetEnv("PEARNLY_RUNNER_NOPREFETCH") == "1"
      RETURN
   ENDIF
   nT := QpcUs()
   BEGIN SEQUENCE WITH {| e | Break( e ) }
      dbSelectArea(cTable)
      nTags := OrdCount()
      IF nTags == 0
         BREAK
      ENDIF
      aStru := dbStruct()
      FOR i := 1 TO Len(aStru)
         AAdd(aName, aStru[ i ][ 1 ])
         DO CASE
         CASE aStru[ i ][ 2 ] $ "NFBYI"
            AAdd(aVal, 0)
         CASE aStru[ i ][ 2 ] == "D"
            AAdd(aVal, hb_SToD(""))
         CASE aStru[ i ][ 2 ] == "L"
            AAdd(aVal, .F.)
         CASE aStru[ i ][ 2 ] == "C"
            AAdd(aVal, Space(aStru[ i ][ 3 ]))
         OTHERWISE
            AAdd(aVal, "")
         ENDCASE
      NEXT
      FOR i := 1 TO Len(aVals)
         nF := FieldPos(aVals[ i ][ 1 ])
         IF nF > 0
            aVal[ nF ] := Typed(nF, aVals[ i ][ 2 ])
            IF aStru[ nF ][ 2 ] == "C"
               aVal[ nF ] := PadR(aVal[ nF ], aStru[ nF ][ 3 ])
            ENDIF
         ENDIF
      NEXT
      FOR i := 1 TO nTags
         AAdd(aTag, { OrdKey(i), OrdFor(i) })
      NEXT
      FOR i := 1 TO Len(aName)
         __mvPrivate(aName[ i ])
         __mvPut(aName[ i ], aVal[ i ])
      NEXT
      dbSelectArea(0)                                  // 空工作区：宏里的字段名取上面的变量
      FOR i := 1 TO nTags
         lFor := Empty(aTag[ i ][ 2 ]) .OR. &(aTag[ i ][ 2 ])
         aTag[ i ] := iif(lFor, { &(aTag[ i ][ 1 ]) }, NIL)
      NEXT
      dbSelectArea(cTable)
      IF ! ProbeLock(s_cDir + "\" + cTable + ".CDX", Min(WaitMs(), 2000))   // 读锁同样是 Harbour 的无限等：先探，占着就不预读
         BREAK
      ENDIF
      IdxHold(cTable, .F.)
      FOR i := 1 TO nTags
         IF aTag[ i ] != NIL
            OrdSetFocus(i)
            dbSeek(aTag[ i ][ 1 ], .T.)
            nSeek++
         ENDIF
      NEXT
      IdxRelease()
      OrdSetFocus(0)
   RECOVER USING oErr
      IdxRelease()
      Out("prefetch_skip=" + cTable + ":" + iif(HB_ISOBJECT(oErr), oErr:description + " " + oErr:operation, "?"))
   END SEQUENCE
   dbSelectArea(cTable)
   Out("prefetch=" + cTable + ":" + LTrim(Str(nSeek)) + ":" + LTrim(Str(Int(QpcUs() - nT))))
   RETURN

STATIC FUNCTION DoAppend(cTable, aVals, nOp, nUndo, aDone)
   // 追加时不持任何已有行的锁（两段做的第①段）；表头等不到就整批撤回、回「撞上了」由 CC 稍后重写
   LOCAL nEnd, i, nF, nRec, nT, nC, aH, nW
   Prefetch(cTable, aVals)
   IF ! ProbeLock(s_cDir + "\" + cTable + ".DBF", WaitMs()) .OR. ! ProbeLock(s_cDir + "\" + cTable + ".CDX", WaitMs())
      RETURN { .F., "conflict=header or index busy " + cTable }   // Express 一直占着表头 / 索引：一个字节没写，稍后重写
   ENDIF
   nEnd := hb_MilliSeconds() + WaitMs()
   nW := hb_MilliSeconds()
   DO WHILE .T.
      nT := QpcUs()
      dbAppend()                                // 共享方式:锁表头追加,新行保持锁定(表头锁只在这一步里)
      IF ! NetErr()
         nT := QpcUs() - nT
         EXIT
      ENDIF
      IF hb_MilliSeconds() > nEnd
         Spent(nW)
         RETURN { .F., "conflict=append lock " + cTable }   // 表头一直被占：稍后重写
      ENDIF
      hb_idleSleep(0.1)
   ENDDO
   Spent(nW)
   nRec := RecNo()
   Journal(nUndo, aDone, "A|" + cTable + "|" + LTrim(Str(nRec)) + "|" + LTrim(Str(nOp)))
   FOR i := 1 TO Len(aVals)
      nF := FieldPos(aVals[ i ][ 1 ])
      IF nF > 0
         FieldPut(nF, Typed(nF, aVals[ i ][ 2 ]))
      ENDIF
   NEXT
   IF ! ProbeLock(s_cDir + "\" + cTable + ".CDX", WaitMs())
      RETURN { .F., "conflict=index busy " + cTable }             // 这一行已记进撤销日志：撤回时补值后删除
   ENDIF
   nC := QpcUs()
   dbGoto(nRec)                                 // 写行与索引键（移指针触发写回，索引锁只在这一步里；不落盘，落盘在关表时）
   nC := QpcUs() - nC
   aH := hb_HGetDef(s_hHdr, cTable, { 0, 0, 0, 0, 0 })
   aH[1]++ ; aH[2] := Max(aH[2], nT) ; aH[3] += nT ; aH[4] := Max(aH[4], nC) ; aH[5] += nC
   s_hHdr[ cTable ] := aH
   dbRUnlock(nRec)
   RETURN { .T., "" }

STATIC PROCEDURE HdrOut()
   // hdr=表:行数:追加最长us:追加合计us:提交最长us:提交合计us（两台实测量化表头 / 索引锁占用）
   LOCAL cT
   FOR EACH cT IN hb_HKeys(s_hHdr)
      Out("hdr=" + cT + ":" + LTrim(Str(s_hHdr[cT][1])) + ":" + LTrim(Str(Int(s_hHdr[cT][2]))) + ":" + ;
          LTrim(Str(Int(s_hHdr[cT][3]))) + ":" + LTrim(Str(Int(s_hHdr[cT][4]))) + ":" + LTrim(Str(Int(s_hHdr[cT][5]))))
   NEXT
   RETURN

STATIC FUNCTION DoErase(cTable, nRec, nOp, nUndo, aDone)
   // 打删除标记(同 Express 作废留痕,12-04 照写全路径 A 层):锁行 → 记撤销(原来是否已删)→ 删 → 解锁
   LOCAL lWas
   IF ! WaitLock(nRec)
      RETURN { .F., "error=row lock timeout " + cTable + ":" + LTrim(Str(nRec)) }
   ENDIF
   dbGoto(nRec)
   lWas := Deleted()
   Journal(nUndo, aDone, "X|" + cTable + "|" + LTrim(Str(nRec)) + "|" + LTrim(Str(nOp)) + "|" + iif(lWas, "1", "0"))
   IF ! lWas
      IF ! ProbeLock(s_cDir + "\" + cTable + ".CDX", WaitMs())
         RETURN { .F., "conflict=index busy " + cTable }
      ENDIF
      dbDelete()
      dbGoto(nRec)
   ENDIF
   Release(cTable, nRec)
   RETURN { .T., "" }

STATIC PROCEDURE IdxHold(cTable, lWrite)
   // 这张表的结构化索引（一个 CDX 文件，全部标签共用一把锁）加一次读锁，到 IdxRelease 才放（只给 ROWS 用；写入照原生逐行加放）。
   // 走 Harbour 自己的 DBOI_READLOCK：锁偏移同 VFP 方案（与 Express 同位）、加锁后照常核对索引版本、别人改过就丢掉缓存；
   // 锁内的 SEEK / SKIP 只加计数、不再各自加放锁。
   LOCAL nT
   s_cIdx := ""
   dbSelectArea(cTable)
   IF OrdCount() == 0
      RETURN
   ENDIF
   nT := QpcUs()
   IF dbOrderInfo(iif(lWrite, DBOI_WRITELOCK, DBOI_READLOCK), , 1, .T.)
      s_cIdx := Upper(cTable)
      s_lIdxW := lWrite
      s_nIdxT := QpcUs()
      s_nIdxN++
      Out("idx_wait=" + s_cIdx + ":" + iif(lWrite, "W", "R") + ":" + LTrim(Str(Int(s_nIdxT - nT))))
   ENDIF
   RETURN

STATIC PROCEDURE IdxRelease()
   // 放 IdxHold 加的那一把；输出 idx=表:W|R:持锁微秒（含放锁时写回页面）
   LOCAL cTable := s_cIdx
   IF Empty(cTable)
      RETURN
   ENDIF
   s_cIdx := ""
   IF Select(cTable) > 0
      dbSelectArea(cTable)
      dbOrderInfo(iif(s_lIdxW, DBOI_WRITELOCK, DBOI_READLOCK), , 1, .F.)
   ENDIF
   Out("idx=" + cTable + ":" + iif(s_lIdxW, "W", "R") + ":" + LTrim(Str(Int(QpcUs() - s_nIdxT))))
   RETURN

STATIC PROCEDURE UnlockAll()
   // 放开 PreLockAll 锁住的全部行（⓪预检后用；②之后由 CLOSE DATABASES 一起放）
   LOCAL cKey, nAt
   FOR EACH cKey IN hb_HKeys(s_hLocked)
      nAt := At(":", cKey)
      IF Select(Left(cKey, nAt - 1)) > 0
         dbSelectArea(Left(cKey, nAt - 1))
         dbRUnlock(Val(SubStr(cKey, nAt + 1)))
      ENDIF
   NEXT
   s_hLocked := { => }
   RETURN

STATIC FUNCTION PreLockAll(cDir, aOps, hHeads, nUndo, aDone)
   LOCAL aRows := {}, aParts, i, j, nEnd, nTry := 0, lAll, aVals, nF, nBack, nT0
   FOR i := 1 TO Len(aOps)
      aParts := hb_ATokens(aOps[i], "|")
      IF aParts[1] $ "SDXM"
         AAdd(aRows, { aParts[2], Val(aParts[3]), iif(aParts[1] == "S", Pairs(aParts[4]), {}) })
      ENDIF
   NEXT
   IF Empty(aRows)
      RETURN { .T., "" }
   ENDIF
   ASort(aRows,,, {| a, b | a[1] + Str(a[2], 12) < b[1] + Str(b[2], 12) })
   FOR i := 1 TO Len(aRows)
      OpenTable(cDir, aRows[ i ][ 1 ], hHeads, nUndo, aDone)
   NEXT
   nT0 := hb_MilliSeconds()
   nEnd := nT0 + WaitMs()
   DO WHILE .T.
      nTry++
      lAll := .T.
      s_nHeld := QpcUs()                          // 这一轮第一把锁之前（成功的那一轮即持锁起点）
      FOR i := 1 TO Len(aRows)
         dbSelectArea(aRows[ i ][ 1 ])
         IF ! dbRLock(aRows[ i ][ 2 ])            // 试一次，不等
            lAll := .F.
            FOR j := 1 TO i - 1                   // 已锁的全部放开
               dbSelectArea(aRows[ j ][ 1 ])
               dbRUnlock(aRows[ j ][ 2 ])
            NEXT
            EXIT
         ENDIF
      NEXT
      IF lAll
         EXIT
      ENDIF
      IF hb_MilliSeconds() > nEnd
         Spent(nT0)
         Out("lock_retries=" + LTrim(Str(nTry - 1)))
         RETURN { .F., "conflict=row busy " + aRows[ i ][ 1 ] + ":" + LTrim(Str(aRows[ i ][ 2 ])) }   // 锁不到 = 有人正在改：稍后重写
      ENDIF
      nBack := Min(0.05 * (2 ^ Min(nTry - 1, 4)), 0.8) + hb_Random() * 0.05
      hb_idleSleep(nBack)
   ENDDO
   Spent(nT0)
   Out("lock_retries=" + LTrim(Str(nTry - 1)))
   FOR i := 1 TO Len(aRows)
      s_hLocked[ aRows[ i ][ 1 ] + ":" + LTrim(Str(aRows[ i ][ 2 ])) ] := .T.
   NEXT
   FOR i := 1 TO Len(aRows)                      // 锁内逐栏比对
      aVals := aRows[ i ][ 3 ]
      IF Empty(aVals)
         LOOP
      ENDIF
      dbSelectArea(aRows[ i ][ 1 ])
      dbGoto(aRows[ i ][ 2 ])
      FOR j := 1 TO Len(aVals)
         nF := FieldPos(aVals[ j ][ 1 ])
         IF nF == 0 .OR. ! Same(nF, aVals[ j ][ 2 ])
            RETURN { .F., "conflict=" + aRows[ i ][ 1 ] + ":" + LTrim(Str(aRows[ i ][ 2 ])) + ":" + aVals[ j ][ 1 ] }
         ENDIF
      NEXT
   NEXT
   RETURN { .T., "" }

STATIC FUNCTION CheckUnique(cDir, aOps, hHeads, nUndo, aDone)
   // U|表|取号时行数|字段=号（12-04 撞号）：取号之后新追加的行里（跳过本批追加的），这一栏等于本单号（含软删）或还是空白
   // （别人正在存单：Express 先追加空白行、再取号填号）→ 撞上，撤回、稍后重写（重写时 CC 重新取号）。只读，不加锁。
   // 多栏键 U|表|行数|栏1=值;栏2=值…（code review 1204 第 7 条：首建 STLOC 品×仓 / GLBAL 科目×部门）：新追加的未删行里每一栏都
   // 等于本单的值才算撞上，报 conflict=表:行号:栏1+栏2 taken；空白行判据只对单栏单号
   LOCAL hOurs := { => }, i, j, aParts, aVals, nF, n, cHave, cWant, aF, cLabel, lAll
   FOR i := 1 TO Len(aDone)
      aParts := hb_ATokens(aDone[ i ], "|")
      IF aParts[ 1 ] == "A"
         hOurs[ aParts[ 2 ] + ":" + aParts[ 3 ] ] := .T.
      ENDIF
   NEXT
   FOR i := 1 TO Len(aOps)
      aParts := hb_ATokens(aOps[ i ], "|")
      IF aParts[ 1 ] != "U"
         LOOP
      ENDIF
      OpenTable(cDir, aParts[ 2 ], hHeads, nUndo, aDone)
      aVals := Pairs(aParts[ 4 ])
      IF Empty(aVals)
         RETURN { .F., "error=unique field missing " + aParts[ 2 ] }
      ENDIF
      aF := {}
      cLabel := ""
      FOR j := 1 TO Len(aVals)
         nF := FieldPos(aVals[ j ][ 1 ])
         IF nF == 0
            RETURN { .F., "error=unique field missing " + aParts[ 2 ] + ":" + aVals[ j ][ 1 ] }
         ENDIF
         AAdd(aF, { nF, AllTrim(aVals[ j ][ 2 ]) })
         cLabel += iif(j == 1, "", "+") + aVals[ j ][ 1 ]
      NEXT
      FOR n := Val(aParts[ 3 ]) + 1 TO LastRec()
         IF hb_HHasKey(hOurs, aParts[ 2 ] + ":" + LTrim(Str(n)))
            LOOP
         ENDIF
         dbGoto(n)
         IF Len(aF) == 1
            cHave := AllTrim(FieldGet(aF[ 1 ][ 1 ]))
            cWant := aF[ 1 ][ 2 ]
            IF Empty(cHave) .OR. cHave == cWant
               RETURN { .F., "conflict=" + aParts[ 2 ] + ":" + LTrim(Str(n)) + ":" + cLabel + iif(Empty(cHave), " pending", " taken") }
            ENDIF
         ELSEIF ! Deleted()
            lAll := .T.
            FOR j := 1 TO Len(aF)
               IF ! AllTrim(FieldGet(aF[ j ][ 1 ])) == aF[ j ][ 2 ]
                  lAll := .F.
                  EXIT
               ENDIF
            NEXT
            IF lAll
               RETURN { .F., "conflict=" + aParts[ 2 ] + ":" + LTrim(Str(n)) + ":" + cLabel + " taken" }
            ENDIF
         ENDIF
      NEXT
   NEXT
   RETURN { .T., "" }

STATIC FUNCTION DoSwap(cTable, nRec, aVals, nOp, nUndo, aDone)
   // 行已由 PreLockAll 锁住并比对过；这里锁内再核一次再写，写完不放锁（整批写完 CLOSE DATABASES 时一起放）
   LOCAL i, nF
   IF ! WaitLock(nRec)
      RETURN { .F., "error=row lock timeout " + cTable + ":" + LTrim(Str(nRec)) }
   ENDIF
   dbGoto(nRec)
   FOR i := 1 TO Len(aVals)
      nF := FieldPos(aVals[ i ][ 1 ])
      IF nF == 0 .OR. ! Same(nF, aVals[ i ][ 2 ])
         RETURN { .F., "conflict=" + cTable + ":" + LTrim(Str(nRec)) + ":" + aVals[ i ][ 1 ] }
      ENDIF
   NEXT
   Journal(nUndo, aDone, "S|" + cTable + "|" + LTrim(Str(nRec)) + "|" + LTrim(Str(nOp)))
   PutValues(nRec, aVals, 3)
   RETURN { .T., "" }

STATIC PROCEDURE PutValues(nRec, aVals, nCol)
   // 写一行的几个栏(锁已持有):数字栏的值是空串 = 写全空白(同 dbf 库写 None、同 Express 原生作废的 AMOUNT),
   // FieldPut 只能写数字(Val("") 是 0),所以先写其它栏并提交,再按字节把这些栏写成空格(12-04 照写全路径)
   LOCAL i, nF, aBlank := {}
   FOR i := 1 TO Len(aVals)
      nF := FieldPos(aVals[ i ][ 1 ])
      IF nF > 0
         IF dbStruct()[ nF ][ 2 ] $ "NF" .AND. Empty(aVals[ i ][ nCol ])
            AAdd(aBlank, nF)
         ELSE
            FieldPut(nF, Typed(nF, aVals[ i ][ nCol ]))
         ENDIF
      ENDIF
   NEXT
   dbGoto(nRec)                                  // 写回不落盘（硬提交的 FlushFileBuffers 跨网络每次 70–300 ms，不放进持锁段）
   IF ! Empty(aBlank)
      BlankFields(nRec, aBlank)
   ENDIF
   RETURN

STATIC PROCEDURE BlankFields(nRec, aFields)
   // 这一行的这些栏按字节写成空格:偏移 = 表头长度 + (行号 - 1) × 行长 + 删除标记 1 字节 + 前面各栏宽度之和
   LOCAL aS := dbStruct(), h, i, j, nOff
   h := FOpen(s_cDir + "\" + Alias() + ".DBF", FO_READWRITE + FO_SHARED)
   IF h == F_ERROR
      Break(ErrorNew())
   ENDIF
   FOR i := 1 TO Len(aFields)
      nOff := Header() + (nRec - 1) * RecSize() + 1
      FOR j := 1 TO aFields[ i ] - 1
         nOff += aS[ j ][ 3 ]
      NEXT
      FSeek(h, nOff, FS_SET)
      FWrite(h, Space(aS[ aFields[ i ] ][ 3 ]))
   NEXT
   FClose(h)
   dbGoto(nRec)                                  // 丢掉缓冲里的 0,之后同一行再动时从盘上重读
   RETURN

STATIC FUNCTION AddPairs(cText)
   // 按增量加的「字段=增量[@旧>新];…」→ {字段, 增量文字, 旧文字或 NIL, 新文字或 NIL}（清单里都是十六进制）
   LOCAL aOut := {}, cPair, nEq, cVal, nAt, nGt
   FOR EACH cPair IN hb_ATokens(cText, ";")
      nEq := At("=", cPair)
      IF nEq > 1
         cVal := SubStr(cPair, nEq + 1)
         nAt := At("@", cVal)
         nGt := At(">", cVal)
         IF nAt > 0 .AND. nGt > nAt
            AAdd(aOut, { Upper(Left(cPair, nEq - 1)), hb_HexToStr(Left(cVal, nAt - 1)), ;
                         hb_HexToStr(SubStr(cVal, nAt + 1, nGt - nAt - 1)), hb_HexToStr(SubStr(cVal, nGt + 1)) })
         ELSE
            AAdd(aOut, { Upper(Left(cPair, nEq - 1)), hb_HexToStr(cVal), NIL, NIL })
         ENDIF
      ENDIF
   NEXT
   RETURN aOut

STATIC FUNCTION DoAdd(cTable, nRec, aVals, nUndo, aDone)
   // 锁内重读,按增量加(别人同时加的照样算进去)。带「旧>新」且锁内当前值仍是旧值:照写 CC 算好的新值(字节同比对后改);
   // 否则当前值 + 增量。撤销日志记写前 > 写下的值;写完逐栏记下回报值(set=)
   LOCAL i, nF, cLine := "", aNew := {}, xNew, cOld, cNew, lHint
   IF ! WaitLock(nRec)
      RETURN { .F., "error=row lock timeout " + cTable + ":" + LTrim(Str(nRec)) }
   ENDIF
   dbGoto(nRec)
   FOR i := 1 TO Len(aVals)
      nF := FieldPos(aVals[ i ][ 1 ])
      IF nF > 0
         lHint := HB_ISSTRING(aVals[ i ][ 3 ])
         IF lHint
            lHint := Same(nF, aVals[ i ][ 3 ])
         ENDIF
         IF lHint
            cOld := aVals[ i ][ 3 ]
            cNew := aVals[ i ][ 4 ]
            xNew := Typed(nF, cNew)
         ELSE
            cOld := NumText(nF)
            xNew := FieldGet(nF) + Val(aVals[ i ][ 2 ])
            cNew := LTrim(Str(xNew, 40, 12))
         ENDIF
         AAdd(aNew, { nF, xNew, aVals[ i ][ 1 ], iif(lHint, cNew, "") })
         cLine += iif(Empty(cLine), "", ";") + aVals[ i ][ 1 ] + "=" + hb_StrToHex(cOld) + ">" + hb_StrToHex(cNew)
      ENDIF
   NEXT
   Journal(nUndo, aDone, "D|" + cTable + "|" + LTrim(Str(nRec)) + "|" + cLine)
   FOR i := 1 TO Len(aNew)
      FieldPut(aNew[ i ][ 1 ], aNew[ i ][ 2 ])
   NEXT
   FOR i := 1 TO Len(aNew)                        // 回报写下的值:照写的回 CC 自己的新值原文,按增量加的回这一栏现在的值
      AAdd(s_aSet, cTable + ":" + LTrim(Str(nRec)) + ":" + aNew[ i ][ 3 ] + ":" + ;
           hb_StrToHex(iif(Empty(aNew[ i ][ 4 ]), LTrim(Str(FieldGet(aNew[ i ][ 1 ]), 40, 12)), aNew[ i ][ 4 ])))
   NEXT
   dbGoto(nRec)
   Release(cTable, nRec)
   RETURN { .T., "" }

STATIC FUNCTION DoLatest(cTable, nRec, aVals, nUndo, aDone)
   // 取较晚(日期栏,12-04 照写):锁内重读,当前为空或早于给定日期才写;撤销日志只记真写了的栏(写前 > 写下)。
   // 不论写没写,逐栏回报锁内这一栏的值(set=,对方的更晚日期也照报)
   LOCAL i, nF, cLine := "", aNew := {}, dGiven
   IF ! WaitLock(nRec)
      RETURN { .F., "error=row lock timeout " + cTable + ":" + LTrim(Str(nRec)) }
   ENDIF
   dbGoto(nRec)
   FOR i := 1 TO Len(aVals)
      nF := FieldPos(aVals[ i ][ 1 ])
      IF nF > 0 .AND. dbStruct()[ nF ][ 2 ] == "D"
         dGiven := hb_SToD(aVals[ i ][ 2 ])
         IF ! Empty(dGiven) .AND. (Empty(FieldGet(nF)) .OR. FieldGet(nF) < dGiven)
            AAdd(aNew, { nF, dGiven })
            cLine += iif(Empty(cLine), "", ";") + aVals[ i ][ 1 ] + "=" + hb_StrToHex(DToS(FieldGet(nF))) + ">" + ;
                     hb_StrToHex(DToS(dGiven))
         ENDIF
      ENDIF
   NEXT
   IF ! Empty(aNew)
      Journal(nUndo, aDone, "M|" + cTable + "|" + LTrim(Str(nRec)) + "|" + cLine)
      FOR i := 1 TO Len(aNew)
         FieldPut(aNew[ i ][ 1 ], aNew[ i ][ 2 ])
      NEXT
   ENDIF
   FOR i := 1 TO Len(aVals)
      nF := FieldPos(aVals[ i ][ 1 ])
      IF nF > 0 .AND. dbStruct()[ nF ][ 2 ] == "D"
         AAdd(s_aSet, cTable + ":" + LTrim(Str(nRec)) + ":" + aVals[ i ][ 1 ] + ":" + hb_StrToHex(DToS(FieldGet(nF))))
      ENDIF
   NEXT
   dbGoto(nRec)
   Release(cTable, nRec)
   RETURN { .T., "" }

STATIC PROCEDURE Release(cTable, nRec)
   // 放这一行的锁，PreLockAll 锁住的行除外（整批写完才放）
   IF ! hb_HHasKey(s_hLocked, cTable + ":" + LTrim(Str(nRec)))
      dbRUnlock(nRec)
   ENDIF
   RETURN

STATIC FUNCTION Undo(cDir, aOps, aDone, hHeads)
   // 按撤销日志倒序撤回;每一步都锁行、锁内重读再改。撤不了的步骤记 undo_failed= 并回 .F.
   // 会改索引的每一步（关表落盘、打 / 取消删除标记、写回值）之前先「立即失败」地探表头 / 索引锁（用撤回那份额度），等不到就放弃
   // 这一步、记 undo_failed=…index busy，不进 Harbour 不限时的锁等待（code review 1204 第 6 条：另一台 Express 卡着 CDX 锁时
   // runner 会一直不结束，CC 取任务线程跟着卡住）。没撤干净的由 CC 留着撤销日志、下次启动只重撤这几步。
   // 关表与表头写回不在这里：调用方先输出 undone=，再 UndoClose（等不到锁的表关表时仍可能要等，结果已先报出去）
   LOCAL lOk := .T., i, j, aParts, cTable, nRec, aVals, nF, oErr, aOp, aBack, hStuck := { => }, cT
   s_cDir := cDir
   NewBudget()                                   // 撤回另给一份额度：APPLY 因额度用完撞上时也要撤得完
   FOR EACH cT IN hb_HKeys(hHeads)               // APPLY 里撤回：先把开着的表关掉落盘（被打断的追加行写回、插索引键）
      IF Select(cT) > 0
         IF HeadFree(cT) .AND. IdxFree(cT)
            dbSelectArea(cT)
            dbCloseArea()
         ELSE
            hStuck[ Upper(cT) ] := .T.          // 等不到：这张表不关、不碰，它的各步都记没撤成（关表留到报完结果之后）
            Out("undo_stuck=" + cT)
         ENDIF
      ENDIF
   NEXT
   FOR i := 1 TO Len(aDone)                      // 先取写前表头(日志里最早记的那份),撤完照它写回
      aParts := hb_ATokens(aDone[ i ], "|")
      IF aParts[ 1 ] == "H" .AND. ! hb_HHasKey(hHeads, aParts[ 2 ])
         hHeads[ aParts[ 2 ] ] := hb_HexToStr(aParts[ 3 ])
      ENDIF
   NEXT
   FOR i := Len(aDone) TO 1 STEP -1
      aParts := hb_ATokens(aDone[ i ], "|")
      IF aParts[ 1 ] == "H"
         LOOP
      ENDIF
      cTable := aParts[ 2 ]
      nRec := Val(aParts[ 3 ])
      IF hb_HHasKey(hStuck, Upper(cTable))
         Out("undo_failed=" + aDone[ i ] + " index busy")
         lOk := .F.
         LOOP
      ENDIF
      BEGIN SEQUENCE WITH {| e | Break( e ) }
         OpenTable(cDir, cTable, hHeads, -1, {})
         IF ! WaitLock(nRec)
            Out("undo_failed=" + aDone[ i ] + " lock")
            lOk := .F.
            BREAK
         ENDIF
         IF ! IdxFree(cTable)                     // 改这一行要动索引：先探，等不到就不动这一步
            dbRUnlock(nRec)
            Out("undo_failed=" + aDone[ i ] + " index busy")
            lOk := .F.
            BREAK
         ENDIF
         dbGoto(nRec)
         DO CASE
         CASE aParts[ 1 ] == "A"
            IF ! Deleted()
               aOp := hb_ATokens(aOps[ Val(aParts[ 4 ]) ], "|")
               aVals := Pairs(aOp[ 3 ])
               FOR j := 1 TO Len(aVals)         // 被打断的空白行也补上值,使它进索引,再删除(实验 d1)
                  nF := FieldPos(aVals[ j ][ 1 ])
                  IF nF > 0 .AND. ! Same(nF, aVals[ j ][ 2 ])
                     FieldPut(nF, Typed(nF, aVals[ j ][ 2 ]))
                  ENDIF
               NEXT
               dbDelete()
            ENDIF
         CASE aParts[ 1 ] == "S"
            aOp := hb_ATokens(aOps[ Val(aParts[ 4 ]) ], "|")
            aVals := Pairs(aOp[ 4 ])
            aBack := {}
            FOR j := 1 TO Len(aVals)
               nF := FieldPos(aVals[ j ][ 1 ])
               IF Same(nF, aVals[ j ][ 3 ])
                  AAdd(aBack, aVals[ j ])
               ELSEIF ! Same(nF, aVals[ j ][ 2 ])
                  // 我们写完后又被别人改过（读回失败才撤、锁早已放开时 Express 同时存同一件品）：数字栏只减回我们那一份
                  // （同 D 的撤回）；派生栏（~，例平均单价）与文字 / 日期栏留对方的新值（undo_kept=，CC 记进 notes）
                  IF dbStruct()[ nF ][ 2 ] $ "NFBYI" .AND. ! aVals[ j ][ 4 ]
                     FieldPut(nF, FieldGet(nF) - (Val(aVals[ j ][ 3 ]) - Val(aVals[ j ][ 2 ])))
                     Out("undo_merged=" + aDone[ i ] + " " + aVals[ j ][ 1 ])
                  ELSE
                     Out("undo_kept=" + aDone[ i ] + " " + aVals[ j ][ 1 ])
                  ENDIF
               ENDIF
            NEXT
            PutValues(nRec, aBack, 2)                 // 写回旧值:旧值是空白的数字栏照样写回空白
         CASE aParts[ 1 ] == "M"
            // 取较晚的撤回:当前仍是我们写的日期才写回写前值(空日期照样写回空);之后被人改过留对方的
            aVals := Pairs(aParts[ 4 ])
            aBack := {}
            FOR j := 1 TO Len(aVals)
               nF := FieldPos(aVals[ j ][ 1 ])
               IF nF > 0 .AND. Same(nF, aVals[ j ][ 3 ])
                  AAdd(aBack, aVals[ j ])
               ELSEIF nF > 0
                  Out("undo_kept=" + aDone[ i ] + " " + aVals[ j ][ 1 ])
               ENDIF
            NEXT
            PutValues(nRec, aBack, 2)
         CASE aParts[ 1 ] == "X"
            IF Len(aParts) >= 5 .AND. aParts[ 5 ] == "0" .AND. Deleted()
               dbRecall()                         // 原来没删的才取消删除标记
            ENDIF
         CASE aParts[ 1 ] == "D"
            aVals := Pairs(aParts[ 4 ])
            FOR j := 1 TO Len(aVals)
               nF := FieldPos(aVals[ j ][ 1 ])
               IF Same(nF, aVals[ j ][ 3 ])
                  FieldPut(nF, Val(aVals[ j ][ 2 ]))
               ELSEIF ! Same(nF, aVals[ j ][ 2 ])     // 之后别人又加过:只减回我们那一份
                  FieldPut(nF, FieldGet(nF) - (Val(aVals[ j ][ 3 ]) - Val(aVals[ j ][ 2 ])))
               ENDIF
            NEXT
         ENDCASE
         dbCommit()
         dbRUnlock(nRec)
      RECOVER USING oErr
         IF HB_ISOBJECT(oErr)                     // 锁不到时 BREAK 不带错误对象（已记过 undo_failed=），以前这里取 :Description 会让 runner 崩掉
            Out("undo_failed=" + aDone[ i ] + " " + oErr:Description)
         ENDIF
         lOk := .F.
      END SEQUENCE
   NEXT
   RETURN lOk

STATIC PROCEDURE UndoClose(cDir, hHeads)
   // 撤回之后（undone= 已输出）关表落盘、表头写回（表头锁有时限）
   CLOSE DATABASES
   PatchHeads(cDir, hHeads)
   RETURN

STATIC FUNCTION IdxFree(cTable)
   // 这张表的结构化索引锁此刻拿得到（探过就放，最多等 WaitMs）；没有 CDX 时 LockFree 打不开文件回 .T.
   RETURN ProbeLock(s_cDir + "\" + cTable + ".CDX", WaitMs())

STATIC FUNCTION HeadFree(cTable)
   RETURN ProbeLock(s_cDir + "\" + cTable + ".DBF", WaitMs())

STATIC PROCEDURE PatchHeads(cDir, hHeads)
   LOCAL cTable
   FOR EACH cTable IN hb_HKeys(hHeads)
      PatchHead(cDir + "\" + cTable + ".DBF", hHeads[ cTable ])
   NEXT
   RETURN

STATIC FUNCTION ReadHead(cFile)
   LOCAL h := FOpen(cFile, FO_READ + FO_SHARED), c := Space(32)
   IF h < 0 ; RETURN "" ; ENDIF
   FRead(h, @c, 32)
   FClose(h)
   RETURN c

STATIC PROCEDURE PatchHead(cFile, cHead0)
   // 在表头锁(VFP:0x7FFFFFFE 长 1)内把第 2 字节(年)与第 29 字节(表标志)写回写前的值;行数、月日不动(实验 a0)
   LOCAL h, nT0 := hb_MilliSeconds(), nEnd := nT0 + WaitMs(), c := Space(32)
   IF Len(cHead0) != 32 ; RETURN ; ENDIF
   h := FOpen(cFile, FO_READWRITE + FO_SHARED)
   IF h < 0 ; RETURN ; ENDIF
   DO WHILE ! hb_FLock(h, 0x7FFFFFFE, 1)
      IF hb_MilliSeconds() > nEnd
         Spent(nT0)
         FClose(h)
         Out("head_patch=lock_timeout " + cFile)
         RETURN
      ENDIF
      hb_idleSleep(0.1)
   ENDDO
   Spent(nT0)
   FSeek(h, 0, FS_SET)
   FRead(h, @c, 32)
   IF SubStr(c, 2, 1) != SubStr(cHead0, 2, 1)
      FSeek(h, 1, FS_SET) ; FWrite(h, SubStr(cHead0, 2, 1), 1)
   ENDIF
   IF SubStr(c, 29, 1) != SubStr(cHead0, 29, 1)
      FSeek(h, 28, FS_SET) ; FWrite(h, SubStr(cHead0, 29, 1), 1)
   ENDIF
   hb_FUnlock(h, 0x7FFFFFFE, 1)
   FClose(h)
   RETURN

#pragma BEGINDUMP
#include <windows.h>
#include "hbapi.h"

/* LOCKFREE(路径, 毫秒)：另开一个句柄，在 VFP 方案的表头 / 索引锁位置（0x7FFFFFFE，长 1）「立即失败」地试独占锁，拿到马上放，
   直到拿得到（回 .T.）或超时（回 .F.）；打不开文件回 .T.（不挡，交给 Harbour 照常报错） */
HB_FUNC( LOCKFREE )
{
   HANDLE h = CreateFileA( hb_parc( 1 ), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL );
   DWORD end = GetTickCount() + ( DWORD ) hb_parni( 2 );
   HB_BOOL ok = HB_FALSE;
   if( h == INVALID_HANDLE_VALUE )
   {
      hb_retl( HB_TRUE );
      return;
   }
   for( ;; )
   {
      OVERLAPPED ov;
      memset( &ov, 0, sizeof( ov ) );
      ov.Offset = 0x7FFFFFFE;
      if( LockFileEx( h, LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &ov ) )
      {
         UnlockFileEx( h, 0, 1, 0, &ov );
         ok = HB_TRUE;
         break;
      }
      if( ( LONG ) ( GetTickCount() - end ) >= 0 )
         break;
      Sleep( 30 + ( GetTickCount() % 40 ) );
   }
   CloseHandle( h );
   hb_retl( ok );
}
/* 高精度时钟（微秒）：持锁时长、表头锁占用按微秒量（Express 自己持表头约 5.4ms，我们的要远低于它） */
HB_FUNC( QPCUS )
{
   LARGE_INTEGER f, c;
   QueryPerformanceFrequency( &f );
   QueryPerformanceCounter( &c );
   hb_retnd( ( double ) c.QuadPart * 1000000.0 / ( double ) f.QuadPart );
}
#pragma ENDDUMP
