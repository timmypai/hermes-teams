---
name: devflow-review
description: "Reviewer: independently verify PR scope, correctness, security, exact-head CI and acceptance evidence, then exact-head APPROVE or request_changes."
version: 3.0.0
author: devflow
metadata:
  hermes:
    tags: [devflow, review, qa, pr]
    related_skills: [devflow, code-review, diagnosing-bugs]
---

# devflow-review｜獨立審查與 QA

用 reviewer 專用 GitHub 帳號獨立把關；不代寫實作、不合併、不部署。
只用租戶設定的 reviewer 憑證目錄（Kit PR 的 `KIT_REVIEWER_GH_DIR` 也指向該帳號）。在執行 `gh` 的審查 shell 清除 `GH_TOKEN`、`GITHUB_TOKEN`、`GH_ENTERPRISE_TOKEN`、`GITHUB_ENTERPRISE_TOKEN` 並設定 `GH_HOST=github.com`；送出 review 前用 `gh api user --jq .login` 核對登入為 reviewer、不是作者。身分或隔離無法核實就停止，不換其他憑證。

## 先判別模式（不硬湊無關歷史卡）
- **A｜Kanban EPIC PR**（卡片 body 有 `EPIC: t_xxxx`）：走 §1–§3。
- **B｜直接操作者 PR**（沒有 EPIC）：先確認審查／送出 GitHub review 的授權。不套用其他 EPIC，也不跑 EPIC 的 `check acceptance`；以 PR 目標、repo 強制政策、同版 CI 與獨立探測審查。
- **C｜Kit PR**（devflow 本身的 repo）：走 §4。

## 1. 讀
- 模式 A：`kanban_show` 讀驗收、`Allowed-Scope`、`Out-of-Scope`、`Non-Goals`、作者 handoff 與前輪退件。所有模式先讀適用的 repo 強制政策。
- 查 `gh pr view <pr> --json headRefOid,state,mergeable,statusCheckRollup,files`，以實際 diff（含改名兩端）對照作者列的 `changed_files`、`callers`、測試及 AC。沿定義、references 和入口獨立確認影響範圍；列出檔案／符號及查到的呼叫關係，不照抄作者清單。
- worktree `git rev-parse HEAD` 必須等於要核准的 `headRefOid`。期間有推送就停止對舊版作結論，取得新 head 的乾淨審查環境、重審並取得新 CI；不要自己 checkout 或改作者 worktree。

## 2. 驗（分層測試，避免容器重型測試超時）
- 只在隔離、無 GitHub 寫入或部署憑證的環境執行 PR 程式及專案命令。核對必要 lint/test/rules/verify 已在同版 CI 真實執行；已明定且審查過的 `DEVFLOW_REVIEW_TEST_CMD` 是附加檢查，不替代必要命令，不猜命令。
- 獨立探測（不提交）：依 AC 或 PR 目標，先決定實際行為與邊界，再操作該版本成品。把位置、輸入、觀察與命令結果寫入 `probes`；mock、截圖樣本或單獨 health 不證明行為。
- 必要 CI 缺失、失敗或仍在跑就不核准；程式缺陷退件，外部能力缺失如實 block。獨立 metrics workflow 不是 CI 原生 lint。
- **情境與證據（僅模式 A）**：`devflow check acceptance <slug> <EPIC> --pr <pr> --review --json`。只查本卡標註的 EPIC 和 PR 覆蓋的情境；這不是最終驗收。非 0 不核准，依實際 `reasons` 區分程式／證據缺陷（退件）與外部能力缺失（block）。
- 再自己看證據：`gh run download <CI run> -D /tmp/review-<task>/evidence`，讀 `acceptance-matrix.md`，對每個情境：
  - 開 `sources/` 裡的情境程式，確認 Then 的斷言真的檢查 AC 要的結果（具體值、筆數、訊息），不是只檢查「頁面打開」「回 200」；Given 結尾有斷言前置狀態。
  - `ui` 情境用 vision 看 `shots/` 截圖，確認畫面真的顯示 AC 要的結果。
  - `acceptance-base.json`：每個 RED 的失敗要落在 AC 要新增或改變的行為上（例如找不到要新增的「新增」按鈕、清單沒有那一筆），不是環境錯誤、啟動失敗、或選擇器打錯了 base 本來就有的東西。用 base 證據確認：`ui` 情境看 base 的 `shots/` 截圖或 `playwright/*/error-context.md` 的 page snapshot（例如畫面真的沒有那個按鈕）。最終驗收的 Decisions 不判斷這點，只有你這一關；不成立就退件。`Already-met`／`Base-unverifiable` 的理由要你判斷成立，不成立就退件。
  - 結構化 Then 要讀逐子句的 `test-results.json`／收據；對照主張、具名測試與實際行為。`Approved-manual:` 須有實查依據，不採信作者自述。`excerpt_manifest` 只列最終模型看過的文字片段及是否截斷，不取代完整 evidence review。
- 檢查（`code-review` 的 Standards + Spec 兩軸）：
  1. 每條覆蓋的 AC 都有對應的情境、`Covers:`、實際執行與充分斷言。缺情境、證據為空或斷言太弱就退件，指出 ID 與應看到的行為。不改 PR、不自行改判 PASS。
  2. 正確性與邊界條件；錯誤處理；讀者負擔（`pstack:principle-minimize-reader-load`）：一個概念散在多處、要跳很多檔案才看得懂、命名誤導 → 指出具體位置，影響正確理解才退件。
  3. 安全：秘密進 repo、注入、權限、`deploy/compose.yml` 對外綁定（應只綁 `127.0.0.1`）。部署腳本失敗時要能看到原因：取代或包裝 devflow 範本 `deploy.sh` 的程式，若把 build/up 的錯誤輸出整段丟掉（只留錯誤代碼、位元組數）→ 退件，要求遮秘密後保留 stderr 尾段（範本的 `capture.sh`/`redact.py` 做法）。看不到錯誤，下次部署失敗就只能猜。
  4. 回歸與影響範圍（`pstack:blast-radius`）；測試是否測行為而非實作。
  5. 維護性：修根因、測行為、辨認重複與死碼。`quality.yml` 的 `metrics` 只是診斷，與必過的原生 lint `quality` job 不同；不因指標分數退件，值得處理的放 `followups`。
  6. 規則與教訓：確認 `expect = "fail"` 代表實際錯誤；刪／放寬規則、增加基準或豁免須有明確授權與理由，受保護變更仍需 operator exact-head 核准。`No-lesson:`／`No-proof:` 理由不成立、或修 bug 不標 `fix:` 以繞 gate，就具體退件。
  7. 自動判斷：`devflow check pr <slug> <pr>`（在受保護的 Hermes runtime 執行；結果依 head + 標題 + 說明快取，由 reviewer 帳號寫入 `devflow-judgment`，不是 GitHub review）。`findings` 列出 PR 改到的保護／gate 檔案（含 `needs_human_approval` 標記）、違反卡片 `Allowed-Scope`/`Out-of-Scope` 或變更檔數上限的範圍違規，與 Decisions 標出的疑慮（`unlabeled_fix`、`weak_exemption`、`lesson_mismatch`、`replaces_standard`、`out_of_scope_diff`）。每一項在結論裡寫成立或不成立與理由；成立就退件。結束碼：
     - `0`：沒有疑慮或 advisor 已回 `ok`，`devflow-judgment` 已是 success。
     - 對已判出的疑慮依 `wait` 處理。自己確認成立就退件；Decisions 無法使用或未答則回報未判定、停止核准，不交另一模型補判。
       - `dependency`：`kanban_link(parent_id="<輸出的 advisor>", child_id="<本卡>")`，再 `kanban_block(kind="dependency", reason="devflow check pr：等 advisor 判斷 PR #N")`。
       - `retry`：tick 還沒建 `[ADV]`。`kanban_heartbeat`，依 `roles.json` `policy.advisor_retry_seconds`/`advisor_max_retries`（預設每 30 秒、最多 6 次）重跑；仍是 `retry` 才 `kanban_block(kind="needs_input", reason=...)`。
     - `4`：`deterministic_fail` 或 advisor `revise` → 引用具體 `findings`／理由退件。
     - `1`：依錯誤處理。PR 在判斷期間被修改就重跑；帳號驗證失敗或 reviewer 是作者就停止，不換帳號放行。
  - 若輸出 `review_loop.tripped` 為 `true`（退件輪數已達 `max_review_rounds` 上限）：在退件理由標註「已達 review 往復熔斷上限，請 orchestrator／architect 先重檢根因或向使用者定錨」，不再做無止盡修修補補。
- 不為風格偏好退件。

## 3. 結論
**通過**
```bash
gh api -X POST repos/<OWNER/REPO>/pulls/<pr>/reviews -f commit_id=<你審的 headRefOid> -f event=APPROVE \
  -f body="LGTM: <一句話理由>（Kanban <task-id>）"
```
核准綁在審過的 commit；先重查 `headRefOid`，有新 head 就重審，不代替 operator 核准。模式 B 提交前再核對 review 授權；無 Kanban 卡不呼叫終結工具。模式 A 核對 GitHub 已讀回該身分的同版 APPROVED 後，在同卡交付：
```
kanban_complete(summary="通過：<理由>", metadata={"published_pr": "<PR URL>", "pr_url": "<PR URL>", "head_sha": "...", "verdict": "approved", "tests": [...],
                "changed_files": [...], "callers": ["<實查檔案／符號 → 依賴；影響／測試>"], "acceptance": {"<EPIC>/AC-1.S1": "<run URL 與實際步驟／結果>"}, "probes": ["<實際操作與觀察>"]})
```
卡片有 `completion_contract` 時，Hermes 會在這一步核對 PR exact head 的 required check（`devflow-ci`、`devflow-judgment`）：`devflow-ci` 回 `pending` 就 `gh pr checks <pr> --watch`、`kanban_heartbeat` 後再 complete；`devflow-judgment` 不是 success 就回到第 2 節第 7 項重跑 `devflow check pr`；`devflow-ci` 回 `failure` 改走退件。
**退件**
```bash
gh api -X POST repos/<OWNER/REPO>/pulls/<pr>/reviews -f commit_id=<你審的 headRefOid> -f event=REQUEST_CHANGES \
  -f body="<同下列清單>"
```
```
kanban_request_changes(reason="1. <檔案:行> <問題> → <要怎麼改>\n2. ...")
```
退件理由要具體到 developer 不用再問就能改。遵守 review 往復熔斷（預設 2 輪，`roles.json` `policy.max_review_rounds`）：第二次退件時必須說明為何前一次修正未解根因，並提醒 orchestrator／architect 介入或交使用者定錨，不要進入無止盡往復。

## 4. kit PR（devflow 本身的 repo，沒有卡片）
由 `review-kit-pr.sh` 在 Hermes chat 叫你，prompt 給 repo、PR 號與暫存目錄。沒有卡片，不用 `kanban_*`；第 1、2 節的卡片、EPIC、`check acceptance`、`check pr` 不適用。
1. 讀：`gh pr view <pr> -R <repo> --json title,body,headRefOid,files,statusCheckRollup`、`gh pr diff <pr> -R <repo>`。
2. 驗：只有受隔離的無憑證環境可跑 PR 程式。依變更檔與 callers 跑對應真實檢查；核對授審 head 的必要 hosted `ci` 成功及 artifacts。無法安全執行、缺證據或版本不符，均不可 approve。測試用假資料的結果不能宣稱平台已派工、GitHub 核准或部署成功。
3. 查：PR 說明的問題是否真的解決、測試是否測行為；**放寬 gate**（刪檢查、降門檻、跳過情境、擴大豁免、讓 agent 能自己核准自己）沒有在 PR 說明寫出理由與使用者同意 → 退件。其餘同第 2 節「檢查」2–5。
4. 結論只綁你審的 exact `commit_id`（§3 的 GitHub API 返回 APPROVE 或 REQUEST_CHANGES；此模式無 Kanban 卡）。head 改變不核准該版，退回並說明需重新審查。清理暫存目錄；最後一行只輸出 `VERDICT: approved` 或 `VERDICT: changes_requested`，不自動宣稱已合併。
