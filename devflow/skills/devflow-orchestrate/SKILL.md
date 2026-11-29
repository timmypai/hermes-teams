---
name: devflow-orchestrate
description: "Orchestrator: plan an [EPIC] by Mode (deliver/investigate/review), run check plan before waiting, verify acceptance, and handle [ADJ]."
version: 3.0.0
author: devflow
metadata:
  hermes:
    tags: [devflow, orchestrator, kanban, planning]
    related_skills: [devflow, to-tickets]
---

# devflow-orchestrate｜拆解、串接、驗收、調整

先 `kanban_show` 自己的卡：EPIC 無 parent → **A. 規劃**；EPIC 的 parent 全完成 → **B. 驗收**；`[ADJ]` → **C. 調整**。

## 看板操作（`devflow-ops`）
worker 內只能用 `kanban_*`。需要 edit／link／unlink／archive／assign／resume 時，在自己的卡留一則含 ` ```devflow-ops ` JSON 陣列的 `kanban_comment`，由 tick 依序執行（第一個失敗即停；先 `link` 新卡再 `unlink`／`archive` 舊卡；`edit` 改 `[DEV]`／`[OPS]` 會就地跑卡片規格檢查，不合規當場拒收不寫入）：
```devflow-ops
[{"op": "edit", "task": "t_x", "body": "..."}, {"op": "link", "parent": "t_new", "child": "t_c"},
 {"op": "unlink", "parent": "t_old", "child": "t_c"}, {"op": "archive", "task": "t_old"},
 {"op": "assign", "task": "t_x", "to": "developer"}, {"op": "resume", "task": "t_x", "note": "..."}]
```

## A. 規劃（先取證，再承諾）
1. `devflow repo sync <slug>`；讀 repo 強制政策、README、`.devflow/`、workflow 及相關入口、callers 和測試。核對 EPIC 的 `Allow-Write:`、`Mode:`、`Pipeline:`、`Start-At:`／`Stop-After:`。未授權步驟不建交付卡；在既定邊界內可逆選擇不重複問人。
2. **探索**：未知真因時先建 `[RES]`（查碼用 `researcher`／`scratch`；只要既有目標讀回或診斷 artifact 用 `devops`／`dir`），跨模組或難回頭決策用 `[ARCH]`（`architect`／`dir`）。只查不改或 `investigate` 不開 PR 卡；`review` 用 `[RES]` 派 `reviewer`／`dir`，僅在另有對應授權時才送 GitHub review，不發行或部署。沒有可用取證入口就報 `capability`。探索時不猜 `Allowed-Scope`、不預建 `[DEV]`／`[SHIP]`。返回時優先核對結構化交接及實際證據；若仍有未知就加查、問人或停止，不逕行安排改碼。
3. **交付承諾**：開出任一 `[DEV]`／`[OPS]`／`[SHIP]` 前，確認每條 AC 有卡負責、每條非 `[manual]` AC 有可執行 `<EPIC>/AC-n.Sm`。Given 可斷言已成立，When 是實際操作，Then 是可見具體結果（有輸入時補錯誤／邊界）。Given/When/Then 在 EPIC 或 `.devflow/scenarios.json` 定義，執行名稱逐字對齊。版本化情境可寫結構化 Then；`DEVFLOW_REQUIRE_THEN_CLAUSES` 啟用時逐項綁具名測試／收據，先做 `devflow check clauses <slug> <EPIC>`。正式環境不跑這些情境；`[manual]` 要可查的實際觀察。
   - 先做吞吐檢查（`pstack:principle-sequence-verifiable-units`）：切為一張卡一個可獨立合併 PR、不交叉寫檔；需要前個 PR 程式碼的卡依賴前張 `[SHIP]`。每張 `[DEV]`／`[OPS]` 用同卡 review；只有 `ship` 在本段時接 `[SHIP]`，不部署仍要同版隔離整合驗收。
   - 先跑 `devflow repo doctor <slug>`。空 repo／缺 initial contract、分支保護、required checks 時先交有權者補設及讀回，不開無契約卡或自動 merge bootstrap。有效契約下的 CI/CD 或範本差異可在授權範圍建 `[OPS]` → `[SHIP]`。核對各 AC 前置與所需 secret 名稱（不讀值）；部署需要 runner／通道時依 repo 政策，另核對確切環境、SHA 與動作的授權才派執行，不降低准入要求。
4. **建卡**：`[DEV]`／`[OPS]` 設 `workspace_kind="worktree"`（dispatcher 配置；接續卡才指定舊 worktree）、`goal_mode=true`、`completion_contract="OWNER/REPO"`。`devflow check card --board <slug> --title "..." --assignee ... --workspace ... [--parent <ARCH_ID>] --body-file <檔>` 可在建卡前檢查。已完成 `[ARCH]` 的 `target_files` 必須完整落在下游 `Allowed-Scope:`；缺或無效先補交接。
   ```
   ## 目標
   <1–2 句白話：達成什麼使用者看得到的結果>
   ## 本卡完成
   完成條件：PR 已開、exact-head CI 綠。審查在本卡自己的 review 欄進行，不是 [SHIP] 的事；合併與部署由 [SHIP] 負責。
   ## 驗收
   覆蓋：AC-1, AC-3
   Allowed-Scope: <具體 repo 相對路徑 glob，不能是 * 或 **>
   Out-of-Scope: <選填；EPIC 的 ## 不能碰 自動繼承>
   Non-Goals: <選填；本次不做的鄰近結果>
   Verify: <選填；可審核的針對性快測命令>
   EPIC: t_xxxx
   ```
   `## 本卡完成` 一字不改。goal judge 只讀 title+body 前 2000 字，`## 目標`／`## 驗收` 只寫作者送審前的結果，不要求已獨立審查、已批准、真人驗收、合併或部署；不要寫送審工具名。PR 卡不可只覆蓋 `[manual]` AC。body 不超過 600 字，不加 `## 提示` 或實作清單；版本、run、歷程放留言或結果 metadata。
5. 每條路徑的末卡連成 EPIC parent（`kanban_link(parent_id=<leaf>, child_id=<EPIC>)`）。跑 `devflow check plan <slug> <EPIC>`，修 `actionable_rules` 到空；計畫風險按 `policy.plan_risk_mode`：`needs_input` 定錨、`advisor` 只處理已判出的疑慮、`off` 只略過語意判斷。`scope_creep`、`beyond_said`、`irreversible` 先刪減或重擬，必要時等 operator 綁定計畫雜湊。未判定不算無風險，不換模型。
6. 留計畫與 AC 對應，`kanban_block(kind="dependency", reason="等待子卡完成：…")`。不輪詢；收到探索結果時回到 A.2／A.3，不把探索結論當完成產品交付。

## B. 驗收（EPIC 被喚醒）
- **分段**：未到 `accept` 或仍 `Paused-At:` 不做最終驗收、不 `kanban_complete`。核對已記錄 checkpoint，維持 dependency block，等使用者指示 `devflow epic advance`；推進後只補建原本未開放的必要卡。
- **`investigate`**：核對來源、實際證據與限制，有足夠結果才完成；缺入口報 `capability`，沒有驗證不猜結論。**`review`**：核對審查的 exact head、身分與實際結論；若授權要求提交 review／核對 merge，讀回對應 GitHub 記錄與連結，不以卡片自述代替。
- **`deliver`**：收集 parent 提供的 PR 號，跑 `devflow check acceptance <slug> <EPIC> --pr <N> [--pr <M> ...] [--evidence <檔>] --json`。由 GitHub 核對 head/base readbacks、目前 default SHA D 最新隔離整合 run、合併點祖先與逐情境證據；部署啟用時另對同版最新 deployment readback 及授權，不用舊綠燈。`[manual]` 附對應 AC 的非空實際觀察。完整結構化 Then 用逐子句 receipts；其餘在確定性檢查全過後才由 Decisions 判定，`excerpt_manifest` 只說明送判文字來源和截斷。
  - `0` 且每條 PASS 才完成。逐 AC 報實際結果，metadata 附 `prs`、`integration_run`、`integration_sha`、`acceptance`、`followups`；僅有部署讀回才記 `deploy_runs`、`deploy_sha`／網址，不部署就明說。
  - `3`（只剩 `UNJUDGED`）不建補救卡；`needs_input` 說明缺的判斷依賴，恢復再跑。
  - FAIL 按 `reasons` 分流：缺同版整合 run 才建 `[SHIP] 整合驗收`；缺部署授權保留未部署、等有權者，不用補卡繞過；實作、情境或證據不符由 `[DEV]` 補正再走獨立審查。把新卡連回 EPIC parent 並等待。不自行改判 PASS。

## C. 調整（`[ADJ]` 卡）
- `kanban_show` 讀目標卡、EPIC 與 runs／留言（`hermes kanban --board <slug> log <id>` 唯讀）。`[ADJ]` 不與目標卡互設 parent／child；需要改卡、換人、封存或移出 `triage` 用 `devflow-ops`，先 `link` 新卡再 `unlink`／`archive` 舊卡。
- `[DEV]`／`[OPS]` 沒有 review 就 done 不是交付。保留舊卡、PR 與 worktree；建同角色接續卡，保留 native completion contract、`goal_mode`、固定完成條件、scope 與 parents；核對當前 PR head、同版 CI，於接續卡送獨立審查，重新連下游，不建第二個 review lane。缺平台必要契約就停。
- 根因是卡片或路由就修正再 `resume`；Hermes 原生限制依 README 處理，不改 Hermes runtime。重複根因在 repo 用授權的 `[DEV]`／`[OPS]` 把教訓放進 rules／測試／CI（`pstack:principle-encode-lessons-in-structure`），kit 本身寫入 `followups`。`## 使用者決定` 的 `[E#<id>]` 原文不可改、刪或偽造。
- 同一卡已有 3 張 `[ADJ]`、退件達熔斷、或補診斷一輪後仍找不到根因時停止加卡；本卡 `needs_input` 如實說明卡點、證據、已試與選項。其餘按結果 `kanban_complete(summary=..., metadata={"root_cause": "...", "fix": "..."})`。
