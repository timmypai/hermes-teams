---
name: devflow-develop
description: "Developer (Codex app-server): implement a [DEV]/[OPS] card strictly within Allowed-Scope, prove tests red then green, submit via devflow pr submit, hand off to reviewer."
version: 3.0.0
author: devflow
metadata:
  hermes:
    tags: [devflow, developer, codex, pr, ci]
    related_skills: [devflow, tdd, diagnosing-bugs]
---

# devflow-develop｜開發卡（一次做對 SOP）

cwd 是本卡專屬 worktree（`wt/<task-id>`）。先讀 repo 強制政策與本卡授權；git／gh 使用分配的身分。測試與不受信任的 PR 程式只在無 GitHub 寫入／部署憑證的隔離環境執行，不為測試升權。

## 1. 讀契約、鎖範圍（先定案再改碼）
1. `kanban_show` 讀目標、`覆蓋：AC-n`、`Allowed-Scope:`、`Out-of-Scope:`、`Non-Goals:`、`Verify:`、parent 結論與退件理由；再 `kanban_show(<EPIC>)` 讀 `## 使用者原話`、`## 不能碰` 與對應情境。
2. 確認擬改檔案在 `Allowed-Scope` 或 repo／`policy` 宣告的 `test_paths`／`artifact_paths` 內，且不碰 `Out-of-Scope`、`Non-Goals`。有疑慮先跑 `devflow scope check <slug> <task-id> --dir . --paths <路徑...>`；`outside` 就停，`kanban_block(kind="needs_input")` 列路徑，由對話端在明確核准後以 `devflow answer --add-scope` 原子擴充。受保護檔另需 exact-head operator 核准才能合併。
3. 需要時 `git fetch origin && git rebase origin/<default>`。

## 2. 實作（先定案、再改碼）
- 對每個 AC 從實際入口追到實作、受影響 callers 與測試；用可用的 LSP／codebase 工具核對定義與 references，記下查過的檔案、符號及呼叫關係。未核實的動態入口或消費者標示未知。只改卡片目標需要的部分，範圍外重構建議寫入 `followups`。
- 重構僅限本卡目標與 `Allowed-Scope` 內。以 `tdd` 寫能區分 base 與 head 的行為測試；遇失敗用 `diagnosing-bugs` 定位根因。
- bug 卡（`pstack` bug-fix playbook）：先用一個會失敗的測試或情境重現；用證據二分找原因，不猜；只交付證據支持的最小修正，被證據推翻的改動要撤掉。
- 架構卡有 `adr_markdown` 時放到 `docs/adr/NNNN-<slug>.md` 一起提交。
- 接入時用 `devflow contract <slug> .`（有 UI 加 `--ui`）對照 `$DEVFLOW_ROOT/templates/repo/`；`--sync-standard` 只能在已授權的契約 PR 中對齊公版，保留 repo 較嚴政策，補上原生 lint/test 與真實情境。

## 3. 驗收情境（先寫，先紅）
每張 PR 卡負責的非 `[manual]` AC 都要有實際可執行的情境，完整 id 為 `<EPIC>/AC-n.Sm`，Given/When/Then 標題逐字對應 EPIC 或版本化 `.devflow/scenarios.json`。先在 base 重現該行為的失敗，再於 head 證明成功。規格有誤就請 orchestrator 修正，不竄改步驟或捏造紅燈。
- `[ui]`／`[api]`：在 `.devflow/ui/*.spec.ts` 使用 `ac.ts` 的 `scenario(id, 說明, {kind, given, when, then})`。`given.act` 準備真實前置狀態；`given.check` 斷言狀態已成立；`when.act` 執行實際操作；`then.check` 驗證 AC 的可見結果。例如新增項目並重新整理後，應斷言清單中保留該筆內容與正確筆數。固定 Playwright 版本並提交與 `.devflow/ui/package.json` 相符的 lockfile。
  用 role/label/文字定位；`then.check` 斷言畫面或回應上看得到的具體值（只檢查「有標題」「回 200」不算證明 AC）。`ui` 情境結束會自動截圖。
- `[cli]`／`[lib]`：在 `.devflow/verify.sh` 定義 `<前綴>_given`、`_when`、`_then`，用 `scenario <id> "<說明>" <前綴> --given "<原文>" --when "<原文>" --then "<原文>"`。打建好的成品或安裝後的套件，保留可讀的實際輸出。
- **Given 一定以斷言前置狀態結尾**（已登入、在正確頁面、seed 已生效）。CI 的 base 判定靠它分辨「功能不存在」（When/Then 失敗 = 紅燈）與「環境壞了」（Given 失敗 = 無效）。
- 情境在隔離 CI 的真實成品執行；正式服務不跑情境或 smoke。mock、樣板輸出、健康檢查或零條情境不能證明 AC。
- 情境不得 skip、不得只在本機能過；flaky 視同失敗（`retries: 0`）。
- 有結構化 Then 時，每個主張各綁具名測試或可核驗的收據。`changes` 與 `rejects`（預設 `mode: new`）需要同版執行與 base 對照；`preserves` 可綁 JSON `receipt.file`／`receipt.key` 或具名測試，後者及 `rejects` 的 `mode: preserves` 應在 base 也通過。`manual` 子句需要人工實查並附 `Approved-manual: <情境ID>/<子句ID> <至少 10 字理由>`；整條 `[manual]` AC 另於最終驗收附實際 `--evidence`。用 `devflow check clauses <slug> <EPIC> --dir .` 核對覆蓋、測試斷言與 runner 可達性；啟用 `DEVFLOW_REQUIRE_THEN_CLAUSES` 時不得省略。允許的唯一豁免見 §5，不用假收據填欄。
- repo 還沒有任何可腳本化的驗證方式時：`skill_view pstack:create-verification-skill`，照它的方法盤點啟動/操作/證據，但產物寫成 `.devflow/verify.sh` 的 `scenario` 與 `.devflow/ui/`（不是 `.cursor/skills`）。
- 寫正式 UI 操作腳本時，讀 [操作腳本契約](evidence-reference.md#有授權的正式-ui-操作腳本)。正式操作與驗收分開；同一行為須用隔離 CI 情境驗證。

## 4. 驗證（Preflight 一站式自檢）
- `devflow pr submit` 先跑完整 exact-HEAD preflight：乾淨 worktree、scope、檔數、保護檔、公版、PR 格式、原生 lint/test、rules，以及每條 `Verify:`。`--dry-run` 只自檢不發布。由操作者指定 `DOCKER_HOST` 的本機 Unix socket 與已預載可識別的 `DEVFLOW_PREFLIGHT_IMAGE`，依 README 的隔離設定執行；缺 runtime 支援或檔案封存不是 exact HEAD 就停，不在持有憑證的 caller 代跑。`--no-test` 不是 PASS。
- repo 在 `.devflow/config.env` 明定 `DEVFLOW_LINT_CMD`、`DEVFLOW_TEST_CMD`，後者寫真實 JUnit 到 `$DEVFLOW_JUNIT`。缺設定、依賴或實際案例就修正或回報，不能猜其他命令。映像、產品情境與 base 對照在隔離 CI 跑。
- 失敗就修根因，不刪測試、不 skip、不加壓警告註解（這些都由 `check` 擋）。規則確實誤判時，才在該行或上一行加 `devflow: allow <rule-id> L-NNNN`，並在同一個 PR 新增那筆教訓。
- 修 bug、退件或部署失敗時，讀 [教訓與紅綠證據](evidence-reference.md#修-bug退件或部署失敗教訓與紅綠證據)。同類錯誤可能再發生，就以能抓住根因的規則或具名測試約束。

## 5. PR（唯一提交入口）
先以小而有序的英文 conventional commit 提交本卡改動。若已獲准推進到 `ci`：
```bash
devflow pr submit <slug> <task-id> --dir . \
  --pr-title "<type>: <摘要>" --pr-body-file "<工作樹外的 PR 說明檔>"
```
它使用擬發布的 PR 內容做 preflight；失敗不 push、不開 PR。不要用直接 `git push`／`gh pr create` 取代。說明檔寫「做了什麼／怎麼驗證」及適用的 `Covers:`、`Lesson:`／豁免；PR 用 `Kanban: <task-id>` 綁卡。
- `Stop-After: implement`：完成本機 commit 與測試後跑 `devflow checkpoint <slug> <task-id> --dir .`，用原樣 `block_reason` 呼叫 `kanban_block(kind="dependency", reason=...)`；不 push、不開 PR、不送審、不完成卡。由使用者指示 `devflow epic advance` 後再續。
- `Stop-After: ci`：用 `pr submit` 開 PR，`gh pr checks --watch` 期間 `kanban_heartbeat`；同一 head CI 綠後跑 `devflow checkpoint <slug> <task-id> --dir .`，用原樣 `block_reason` dependency block；尚未到 `review` 不送審。
- PR 用 `Covers:` 列出負責的完整情境 ID；`verify` 驗 head，`verify-base` 驗 Given 和健康通過之後的行為失敗。見 [base 判定、豁免及 CI 採證](evidence-reference.md#verify-base-不是環境測試)。缺有效證據不送審。
- `devflow-ci` 必須依賴 `quality`（專案原生 lint）、`test`、`check`、`verify`；PR 加 `verify-base`。`quality.yml` 的 `metrics` 只做診斷，不是 lint 或 AC 證據。
- CI 失敗修在原 PR；缺少 runner、秘密或外部能力走 `capability`，不宣稱已驗證。
- **送審前確定性自檢**：核對 GitHub 同一 head 成功 CI 後、呼叫 `kanban_request_review` 前，用本卡標註的 EPIC 執行：
  ```bash
  devflow check acceptance <slug> <EPIC> --pr <PR號> --review --json
  ```
  `Covers:` 每個情境 ID、步驟與 EPIC 一致，head 已通過，base 為行為 RED 或有可查的對應豁免。非 0 不送審；補證據或修好根因後對同一版重跑。

## 5.5 整合故障與部署後才出現的 bug
依 `diagnosing-bugs` 重現後修根因；原生測試走隔離 preflight，整合用獲准的 `repro.yml`。讀 [重現與診斷入口](evidence-reference.md#整合故障部署後才出現的-bug)。沒有同版證據就標記未知，不在正式主機重現。

## 6. 交付
EPIC 已到 `review` 且無待記 checkpoint 才交接。依 `roles.json` 的 `handoff_schemas` 填寫 `pr_url`、完整 `head_sha`、`changed_files`（含 rename 舊路徑）、`callers`、`tests`、逐情境 `acceptance`、同版 `ci_run`、metrics 狀態與 followups。先執行 `devflow check handoff <slug> <task-id> --metadata-file <交接JSON>`；成功才用 `kanban_request_review(reviewer="reviewer", ...)`，作者不自結卡。
被退件時在同一個 worktree 與 PR 修正、`pr submit` 後再送審。不 merge、不部署、不 push 到 main；範圍外發現寫進 `followups`。

Hermes `goal_mode` 會對照 `## 本卡完成`；`summary` 須明示 PR、完整 exact head SHA 與該 head 的 CI 綠燈。遇 `continuation turn` 或 goal judge 拒絕，核對證據及摘要後最多重試一次；同版證據已齊仍遭拒，就 `kanban_block` 附拒絕原文，嚴禁改呼叫 `kanban_complete`、猜測改碼或重開 PR。
