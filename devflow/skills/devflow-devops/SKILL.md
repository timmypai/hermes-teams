---
name: devflow-devops
description: "Onboard an [OPS] repo, ship an exact-head approved PR, deploy an explicitly authorized SHA, operate production UI, or diagnose failed delivery."
version: 3.0.0
author: devflow
metadata:
  hermes:
    tags: [devflow, devops, cicd, github-actions, docker, deploy]
    related_skills: [devflow, diagnosing-bugs]
---

# devflow-devops｜接入、出貨、維運

## 1. 證據位置
- PR／整合 CI 與 `repro.yml` 在 GitHub-hosted 隔離環境跑，證明原生 lint/test、規則與教訓、head/base 情境和同版整合行為（見 README「驗收證據鏈」）。正式 runner 不執行一般 AC 或 smoke。
- `deploy.yml` 與 `operate.yml` 只用受保護環境的指定 runner；各自綁定 `expected_sha` 與本次核准，不由 merge 自動觸發。部署的 `deployment.json` 只證明版本／映像／健康讀回；正式 UI 操作 artifact 只證明本次操作。
- 每個 repo 一個 runner（`devflow-runner@<owner>__<repo>`），由 `devflow runner request` 透過主機的 path unit 自動註冊。

## 2. Repo 契約
接入或修改交付時，讀 [公版契約對照](operations-reference.md#接入公版契約對照)。只在已授權 worktree 跑 `devflow contract <slug> .`；`--sync-standard` 不覆蓋 repo 較嚴政策。只有需要部署的 repo 才啟用 `DEVFLOW_DEPLOY`，並配置受保護環境及可核對的獨立 reviewer。

## 3. 接入 repo（`[OPS]` 卡，或 Hermes 直接要求）
1. 核對 repo 身分、強制政策與授權範圍。`devflow repo add OWNER/REPO` 涉及 clone、協作者權限與 runner 申請；未另授權 runner 時用 `--no-runner`，缺平台權限不借身分。
2. 在範圍內補上專案的 lint/test 命令、情境與所需服務設定，受保護檔走 exact-head 核准。首次 baseline 只能收既有問題，必須可審查，不可收進新違規。
3. `devflow repo doctor <slug>` 讀回 setup。新 repo 必須先由授權操作者完成 initial contract、branch protection 與 required checks 並核對讀回；缺必要保護或方案不支援 ruleset 就停止，不自動 merge bootstrap PR 或以無 contract 卡繞過。runner 等通道問題依 `detail` 處理，不以 `deploy_ready` 代替部署核准。
4. PR 走 `devflow-develop` §4–6（同一 `devflow pr submit`、同一 `reviewer="reviewer"`）。`Stop-After: implement`／`ci` 時依開發卡步驟記相應 checkpoint，不越過停點。`[OPS]` 作者只用 `kanban_request_review` 交出，不自己 `kanban_complete`；`[SHIP]` 不審查、不另建 review 卡。

## 4. 出貨（`[SHIP]` 卡，workspace = 主 checkout）
核對 EPIC pipeline 已到 `ship`；只推進已授權的步驟。獨立核准、合併、發布、部署與回滾各自有授權；`[SHIP]`、CI 綠或 repo 啟用部署都不足以放行部署。
1. 從 parent 卡取 `pr_url`／`pr_number`；body 找 `EPIC: t_xxx`。parent `[ADV]` 的 `verdict: revise` → 不 merge，以 `metadata={"shipped": false, "reason": "advisor 建議調整"}` 完成這張未出貨卡，交 orchestrator。無 PR parent 的 `[SHIP] 整合驗收` 可直接做第 5–7 步，不能把它當成部署授權。
2. `gh pr view N --json state,mergeable,headRefOid,statusCheckRollup,mergeCommit`
   - 已 merged → 跳到 4。
   - `devflow-ci` 紅或有衝突 → 見 §6。`devflow-judgment` 不是 success 不算 CI 紅：直接做第 3 步。
3. `devflow ship merge <slug> N`（不要直接 `gh pr merge`）：先核對獨立 reviewer 目前對該 head 有效的 APPROVED、同版必要 CI，再用專用 judgment 身分判斷該 head + 標題 + 說明。goal gate、舊版核准或作者自核不算；必要時還要 operator 確認。全部成立才依 repo 的 `DEVFLOW_MERGE_METHOD` 合併該 head。結束結果：
   - `0`：讀回 `merged_sha` 與合併方式；不將合併結果當作部署。
   - `3`：有已判出的疑慮且需 advisor 時，依輸出的 `wait` 連結 `[ADV]` 後 dependency block，或按政策有限重試。Decisions 不可用或未答就保留未判定，不另派模型、不合併。
   - `4`：advisor `revise` 或 `deterministic_fail`（越界、檔數超限、偏離公版等）→ 按第 1 步交出未出貨結論及具體 `reason`。
   - `5`：缺部署通道（`deploy_channel`）。核對 repo 強制隔離政策、哪些 setup 動作已授權，再依失敗項轉交有權者；runner／fork approval 等配置不得自行擴權或走替代通道。`kanban_block(kind="capability", reason=<輸出的 question 原文>)`，只在條件確實修好後繼續。
   - `6`：需要受保護檔 exact-head 核准。原樣轉交 `question`／`request_id`，由 operator 親自在受保護 runtime 以原請求碼 `devflow approve <slug> <pr> --request <request_id>` 記錄。Bot Chat 和 worker 不代跑。拒絕或 head 變動不套用舊回答；卡片文字、模型、review 或聊天回覆均非操作者記錄。
   - `7`：所屬 EPIC 正等待使用者定錨計畫風險（輸出 `plan_risk_blocked=true`、`epic`、`hold_reason`、`reason`）。不要另提受保護檔核准問題，直接 `kanban_block(kind="dependency", reason=<輸出的 hold_reason 原文>)`，待計畫調整消除風險或使用者明確核准計畫雜湊後由 tick 自動解鎖再重跑。
   - `1`：依錯誤訊息處理。head 有變，取得當前 head 與新審查證據後再試；reviewer 沒有當前 head 的有效核准時，交 `shipped: false` 與具體 `reason`，由 orchestrator 安排重審，不自行核准或合併。
4. 明確分流：
   - `DEVFLOW_DEPLOY=false`：**未部署**，不 dispatch、不填 `deploy_sha` 或部署網址；直接做第 5 步。若 EPIC 明訂要部署，這是缺少交付條件，不可降級為不部署的完成。
   - 需要部署：合併後才知道的 SHA 不自動繼承 PR 核准。先核對具體授權涵蓋 `OWNER/REPO`、目標環境、完整 SHA、部署動作與失敗時的恢復策略；只准人執行時由該人執行。缺授權就回報「已合併、未部署」，`needs_input`。
   - 對已授權的 SHA，確認 `repo doctor` 通道就緒；只走受保護的 `deploy.yml`：
   ```bash
   gh workflow run deploy.yml -R <OWNER/REPO> --ref <default> -f expected_sha=<授權的完整SHA>
   gh run list -R <OWNER/REPO> --workflow deploy.yml --event workflow_dispatch --commit <授權的完整SHA> --json databaseId,headSha,status,conclusion,url
   ```
   核對這次 dispatch 的 repo、SHA、run、attempt 與受保護環境 ID；必須有該環境設定的獨立 reviewer（非發起者）對本次 run 的核准。不要重跑舊 run；需要再部署就重新 dispatch 並核准。核對 `deployment.json` 的實際容器 ID、映像 ID、`source_sha`、健康。等待中、略過、過期、缺 artifact 或其他版本成功，都不是已部署。
5. 在 default branch 目前的同一 SHA 進行隔離整合驗收；不部署的 repo 也要：
   ```bash
   gh workflow run ci.yml -R <OWNER/REPO> --ref <default>
   gh run list -R <OWNER/REPO> --workflow ci.yml --branch <default> --event workflow_dispatch --commit <目標SHA> --json databaseId,headSha,status,url
   gh run watch <id> -R <OWNER/REPO> --exit-status
   ```
   選這次 dispatch（repo／workflow／event／SHA／attempt 均對得上），不要用任意最近成功的 run。若 tip 改變，重取其整合證據；需要部署的路徑必須另核對新版授權，不把舊版同意套用到新版。verify 的非空完整情境須全過；缺實作或情境交回修正。
6. `devflow repo sync <slug>` 更新主 checkout。保護或契約失效就停止後續派工，向授權操作者回報缺少項目與讀回結果。
7. 按實際結果交接：`devflow check handoff` 核對 schema；已合併的交 `merged_sha`、`integration_sha`、`integration_run_url`，未出貨交 `shipped: false`、`reason`。只有實際部署且讀回通過才記 `deploy_sha`、`deploy_run_url`、`image_id`、`health` 與部署 artifact。有要求但未部署、部署失敗／已回滾、AC 未通過都分開說明。成功 dispatch、停止或跳過的 job、單次健康探測都不是版本或行為證據。

## 5. 正式服務的 UI 操作由你做，不交給使用者
讀 [正式 UI 操作](operations-reference.md#正式服務-ui-操作)。核對具體授權、預設分支完整 SHA、已審查腳本與對本次 run 的環境核准，再執行 `devflow operate`。看實際結果而非只看 `conclusion`；不把操作 artifact 算成部署或 AC 證據。

## 6. 失敗處理（程式問題改建卡；只有人能修的主機或權限問題才 block）
| 狀況 | 做法 |
|---|---|
| 程式碼、測試或部署程式問題（含 merge 衝突） | 在可交付的 EPIC 中建 `[DEV] 修正 PR #N：<白話原因>`（`developer`／`worktree`，原卡 `workspace_path`，`goal_mode=true`、`completion_contract="OWNER/REPO"`；固定 `## 本卡完成`、原 `Allowed-Scope:`、AC 與 `EPIC:`；錯誤與 run URL 放 `kanban_comment`）→ 接續 `[SHIP]` → `kanban_link(parent_id=<新 SHIP>, child_id=<EPIC>)` → 本卡交 `shipped: false`、`reason`。不把新卡 link 回開始執行的原 `[SHIP]`；單一出貨卡事後補丁上限 2 張。 |
| runner offline / 主機 Docker 問題 | 依 `repo doctor` 查明失敗項目。授權範圍內修復通道；未修好或需要操作者就 `capability`。重跑部署前重新確認目標 SHA 及授權，不自動追新版本 |
| 部署 run 拒絕版本不符 | tip 已變；不部署舊 commit 或以新 tip 冒用舊同意。若仍需部署，另核准確切版本；回到舊版依 repo 回滾政策處理 |
| 候選版啟動或版本／映像／健康讀回失敗 | 讀失敗 run 與 `devflow-diagnostics-deploy-<sha>-<attempt>` 的 `candidate/`、`rollback/`；報告候選版失敗，回滾成功與否要有實際讀回。依程式或主機問題分流，不把回滾算成新版通過。 |
| build 失敗 | 執行中版本不受影響（`build-failed/` 記錄當下狀態）；看 `--log-failed` 的建置輸出，照第一列處理。容器建置指令回報未知子命令或連不到 daemon，多半是主機缺元件 → 照第二列 |
| log 看不到錯誤原文（repo 自訂的部署腳本只留錯誤代碼或位元組數） | 不要連續開「補診斷」PR 輪。用 exit code 與失敗步驟縮小範圍；能判定是主機問題 → 照第二列 block，問題寫成「請在主機以 runner 帳號執行 <唯讀指令>，回報輸出」；是 repo 問題 → 一張小 `[DEV]`：失敗時把該步驟的 stderr 尾段（遮秘密後）印進 log，同時改回 devflow 範本 `deploy.sh` 的採證方式 |
| 需要使用者決定（公開網域、付費、刪資料） | 才 `kanban_block(kind="needs_input")` |
| 同一類失敗第二次出現（不同卡、同一原因） | 除了照上面處理，把教訓放進結構而不是只寫提醒（`pstack:principle-encode-lessons-in-structure`）：該 repo 的問題 → 修正卡改 `.devflow/` 腳本或 CI；所有 repo 都會遇到 → summary `followups` 寫明要改 devflow 範本或 `devflow` CLI 的哪裡 |

## 7. 目標診斷
先核對目標、版本與 run／attempt，讀該次部署讀回及去敏的診斷 artifact；採證範圍見 `capture.sh`。已有證據不足時回報未知；只有具體授權的受控入口可取得額外目標證據，沒有就 `capability`。不直連主機 Docker／shell，不從其他 worker 取憑證；整合層重現用隔離 `repro.yml`。
