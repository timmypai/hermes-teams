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
- 卡片要你寫「操作腳本」（Bot 對正式服務的 UI 操作，例如登入管理頁後建立或選擇資料、讀出 id）：寫在 `.devflow/ui/ops/<op>.spec.ts`，一個檔一個 `test`，形狀照 `ops/look.spec.ts`：參數讀 `DEVFLOW_OP_ARGS`（JSON），秘密讀環境變數（來自 repo secret `DEVFLOW_OPS_ENV`），結果寫 `DEVFLOW_OP_RESULT`（JSON），關鍵畫面截圖到 `/evidence/<名稱>.png`。每一步用 `expect` 斷言畫面真的到了（找不到就失敗，不要默默略過），寫入前先確認不是重複建立（同名資料已存在就選它）。秘密不寫進結果、截圖或 console。操作腳本不是情境：驗收不會跑 `ops/`，它的正確性另外用一個情境證明（在 CI 的一次性服務上跑同一套步驟）。

## 4. 驗證（Preflight 一站式自檢）
- `devflow pr submit` 先跑完整 exact-HEAD preflight：乾淨 worktree、scope、檔數、保護檔、公版、PR 格式、原生 lint/test、rules，以及每條 `Verify:`。`--dry-run` 只自檢不發布。由操作者指定 `DOCKER_HOST` 的本機 Unix socket 與已預載可識別的 `DEVFLOW_PREFLIGHT_IMAGE`，依 README 的隔離設定執行；缺 runtime 支援或檔案封存不是 exact HEAD 就停，不在持有憑證的 caller 代跑。`--no-test` 不是 PASS。
- repo 在 `.devflow/config.env` 明定 `DEVFLOW_LINT_CMD`、`DEVFLOW_TEST_CMD`，後者寫真實 JUnit 到 `$DEVFLOW_JUNIT`。缺設定、依賴或實際案例就修正或回報，不能猜其他命令。映像、產品情境與 base 對照在隔離 CI 跑。
- 失敗就修根因，不刪測試、不 skip、不加壓警告註解（這些都由 `check` 擋）。規則確實誤判時，才在該行或上一行加 `devflow: allow <rule-id> L-NNNN`，並在同一個 PR 新增那筆教訓。
- 修 bug、修退件或處理部署失敗時，若同類錯誤可能再發生，新增教訓 `.devflow/lessons/L-NNNN.toml`（`id`、`title`、`event`＝PR／run／卡片連結、`root_cause`、`category` 為 `code-pattern`／`architecture`／`verification`／`process`／`kit` 之一、`[enforcement] kind/ref`）。選最能擋住**這個錯誤的語意**的方式：
  - `rule`：錯誤在**單一行**就看得出來（禁用的呼叫、匯入、註解、設定值）。新增 `.devflow/rules/<id>.toml`，附 `expect = "fail"`（這次的錯誤那一行）與 `"pass"` 範例。規則逐行比對，不能跨行，不懂語意；範例先跑 `bash .devflow/check.sh` 確認自測通過。
  - `test`／`journey`（`ref = "路徑::測試名"`，journey 的測試名用情境完整 id）：要看行為或跨行結構才知道錯（權限、資料流、錯誤處理、時序）。寫回歸測試或驗收情境，例如「沒有權限的使用者呼叫 X 會得到 403」。這類錯誤不要寫成正規表示式規則。
  - `skill-only`：上面都做不到才用，`reason` 寫為何無法自動檢查。
  `check` 驗證教訓 ref；新 `rule` 要在改動檔的 base 報錯，新 `test` 要從既有入口重現，以真實 JUnit 證明 base 為指定測試的斷言失敗而非環境錯誤、head 為通過。`DEVFLOW_TEST_CMD` 必須支援 `DEVFLOW_TEST_ONLY` 指定的測試檔並寫 `$DEVFLOW_JUNIT`，不按語言猜執行方式。`journey` 不做自動紅綠證明，不冒稱已證明。

## 5. PR（唯一提交入口）
先以小而有序的英文 conventional commit 提交本卡改動。若已獲准推進到 `ci`：
```bash
devflow pr submit <slug> <task-id> --dir . \
  --pr-title "<type>: <摘要>" --pr-body-file "<工作樹外的 PR 說明檔>"
```
它使用擬發布的 PR 內容做 preflight；失敗不 push、不開 PR。不要用直接 `git push`／`gh pr create` 取代。說明檔寫「做了什麼／怎麼驗證」及適用的 `Covers:`、`Lesson:`／豁免；PR 用 `Kanban: <task-id>` 綁卡。
- `Stop-After: implement`：完成本機 commit 與測試後跑 `devflow checkpoint <slug> <task-id> --dir .`，用原樣 `block_reason` 呼叫 `kanban_block(kind="dependency", reason=...)`；不 push、不開 PR、不送審、不完成卡。由使用者指示 `devflow epic advance` 後再續。
- `Stop-After: ci`：用 `pr submit` 開 PR，`gh pr checks --watch` 期間 `kanban_heartbeat`；同一 head CI 綠後跑 `devflow checkpoint <slug> <task-id> --dir .`，用原樣 `block_reason` dependency block；尚未到 `review` 不送審。
- `ci.yml` 保留 `devflow-ci` 彙總與所有必要 `needs`；新增必過 job 同時納入。
- PR 標題用 `<type>: <摘要>`。修 bug、修退件、修部署失敗用 `fix:`（撤回用 `revert:`）；CI `check` job 的 lesson gate 要求這類 PR 的說明有一行 `Lesson: L-NNNN`（這個 PR 新增或更新的教訓），或 `No-lesson: <為什麼這個錯誤不會再犯>`（至少 10 字，reviewer 會判斷）。不是 fix 的 PR 不用寫。
- `Covers:` 列出這個 PR 負責的每個情境完整 id（可多行）。CI 的 `verify` 要求這些情境都在報告裡且通過；`verify-base` 在 PR 的 base 上（用你的測試程式）只跑這些情境，每個都必須是**紅燈**：健康檢查與 Given 通過，第一個失敗出現在 When 或 Then。
  - base 上就通過（GREEN）：通常是斷言太弱，先加強 Then；真的修改前就已成立（回歸保護）才寫 `Already-met: <id> <理由>`。
  - base 跑不到 When（INVALID：Given、seed、登入、導航失敗，或 base 沒有服務）：先確認不是情境寫錯；確實因為 base 缺前置條件才寫 `Base-unverifiable: <id> <理由>`。
  - 兩種豁免都會由 `devflow-judgment` 與 reviewer 判斷理由，不成立會退件。
- 引用的教訓在 base 就已存在 = 同一根因又出現，表示原本的擋法沒擋住：在同一個 PR 更新那筆教訓（例如 `skill-only` 改成 `rule`／`test`，`event` 補上這次的連結），否則 lesson gate 失敗。
- 教訓的錯誤是在更早的 PR 修掉的（這個 PR 的 base 已經沒有錯誤程式）時，說明加 `No-proof: <原因與修正 PR>`，跳過證明；reviewer 會判斷。改了 PR 說明會自動重跑 CI。
- 等待 CI 時 `kanban_heartbeat`。沒有可核對的同一 head 成功 CI 就不能送審；缺少 workflow、runner 或權限時標示阻塞，不用「沒有 CI」放行。
- 保留 `devflow-ci` 對 `quality`（原生 lint）、`test`、`check`、`verify` 的強制依賴；PR 另需 `verify-base`。不可把獨立 `quality.yml` 的 `metrics` 指標當成 lint。
- 若獨立 workflow 已產生 `devflow-quality-<sha>`，只用來定位本次變更裡的複雜度、重複和測試缺口。沒有報告就寫未執行，不說指標通過。
- 指標缺 coverage 時依 repo 既有覆蓋率程序收集，不用零覆蓋的報告宣稱驗證。這與必過的原生 lint/test 分開。
- CI 的 `verify`／`verify-base` 失敗：`gh run view <id> --log-failed` 看哪個情境、哪一段；`gh run download <id>` 取證據（`acceptance-matrix.md`、`acceptance.json`、`acceptance-base.json`、截圖 `shots/`、步驟輸出 `logs/`）與 `devflow-diagnostics-pr-<sha>`（容器狀態、退出碼、log）。修到綠。
- CI 失敗先處理根因：程式問題修在原 PR，外部能力缺失回報 `capability`，不送審也不宣稱 CI 已通過。
- **送審前確定性自檢**：核對 GitHub 同一 head 成功 CI 後、呼叫 `kanban_request_review` 前，用本卡標註的 EPIC 執行：
  ```bash
  devflow check acceptance <slug> <EPIC> --pr <PR號> --review --json
  ```
  `Covers:` 每個情境 ID、步驟與 EPIC 一致，head 已通過，base 為行為 RED 或有可查的對應豁免。非 0 不送審；補證據或修好根因後對同一版重跑。

## 5.5 除錯迴圈（整合層問題、部署後才出現的 bug）
重現分兩層：已提交程式的原生測試走 preflight 的隔離工具鏈，整合層用獲准的 GitHub-hosted `repro.yml`，不跑到正式主機。照 `diagnosing-bugs`：先有會紅的重現，再提出假設、修正並重跑。
1. 先讀現有證據：對應的部署失敗 run／attempt，下載 `devflow-diagnostics-deploy-<sha>-<attempt>`，以實際採到的容器狀態、log、health 定位；缺資料就標記未知，不猜版本／故障原因。
2. 原生測試可重現就在 repo 補 regression；只透過不持有憑證的隔離工具鏈執行。需要整個服務才寫成驗收情境。
3. 整合層重現 / 驗證假設：push 卡片分支後
   ```bash
   gh workflow run repro.yml --ref wt/<task-id> -f only="<EPIC>/AC-2.S1" -f trace=true
   gh run list --workflow repro.yml --event workflow_dispatch --commit <重現版本完整SHA> --json databaseId,headSha,status,url
   gh run watch <id> --exit-status; gh run download <id> -D /tmp/repro-<task>-<id>
   ```
   artifact 有 `evidence/`（情境步驟輸出、截圖、trace.zip、`acceptance.json`）與 `diagnostics/repro/`（容器狀態、log）。一次只改一個變數；暫時的除錯 log 加唯一前綴（如 `[DEBUG-a4f2]`），非秘密的除錯設定（如 `LOG_LEVEL=debug`）放 `.devflow/repro.env`。
4. 送 review 前：移除除錯 log 前綴與 `.devflow/repro.env`，把重現留成正式測試或情境，handoff `log` 寫下被證實的原因。
- repo 沒有 `repro.yml`（或還不在 default branch）→ 只能用一般 CI 迭代，並在 `followups` 寫「升級 devflow 契約（repro）」。
- repro 沒有部署秘密與正式資料；只在正式環境才出現的問題，在 handoff 寫明重現不了的原因與已排除的假設，交 orchestrator。

## 6. 交付
僅在 EPIC 已進入 `review` 且 `pr submit` 未要求 `next_action=wait_ci_then_checkpoint` 時交接。用 `devflow check handoff <slug> <task-id> --metadata-file <交接JSON>` 確認結構，作者只用 `kanban_request_review`，不自行 `kanban_complete`：
```
kanban_request_review(
  reviewer="reviewer",
  summary="PR #<N>（head <完整 SHA>）：<白話變更與測試>；exact-head devflow-ci 綠",
  metadata={"published_pr": "<PR URL>", "pr_url": "<PR URL>", "pr_number": N, "branch": "wt/<id>", "head_sha": "<git rev-parse HEAD>",
            "changed_files": ["<diff 實際路徑；重新命名含舊路徑>"], "callers": ["<入口／受影響 caller → 變更符號；測試位置>"],
            "tests": ["<實際指令、exit 與報告位置>"], "acceptance": {"<EPIC>/AC-1.S1": "<head/base run、步驟與實際結果>"},
            "ci_run": "<同版 CI run URL>", "metrics": "<若有，獨立 metrics 報告與觀察；無則說未執行>",
            "log": ["<做了什麼> — <為什麼>", ...], "followups": [...]})
```
被退件時在同一個 worktree 與 PR 修正、`pr submit` 後再送審。不 merge、不部署、不 push 到 main；範圍外發現寫進 `followups`。

Hermes `goal_mode` 會對照 `## 本卡完成`；`summary` 須明示 PR、完整 exact head SHA 與該 head 的 CI 綠燈。遇 `continuation turn` 或 goal judge 拒絕，核對證據及摘要後最多重試一次；同版證據已齊仍遭拒，就 `kanban_block` 附拒絕原文，嚴禁改呼叫 `kanban_complete`、猜測改碼或重開 PR。
