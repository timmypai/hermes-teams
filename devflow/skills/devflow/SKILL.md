---
name: devflow
description: "Core invariants shared by all 7 devflow bots: authority order, workflow modes, card types, plain-language contract, and safety breakers."
version: 3.0.0
author: devflow
metadata:
  hermes:
    tags: [devflow, kanban, workflow, team]
---

# devflow｜七 Bot 共用核心契約

一個 repo = 一個 Kanban board；卡片與依賴就是流程，dispatcher 依依賴自動派工。聊天紀錄、本機筆記、輪詢都不是交接。

## 1. 權威與授權
- 先讀 repo 的 `AGENTS.md`、適用的強制安全、審查、分支、發布／部署政策及 `.devflow` 契約。EPIC 的使用者原話與決定界定目標和本次授權；devflow 在這些限制內安排角色與交接。不把未抄錄的政策當豁免，不把代理偏好當新要求，也不自行擴張產品範圍。
- 要求與強制政策不相容就停在該動作，引用政策請有權者決定。送審、獨立核准、合併、發布、部署、回滾是不同授權；實際部署或回滾要有該 repo、目標環境、確切版本與動作的具體授權。`[SHIP]`、CI 綠、環境設定或合併許可都不能代替。

## 2. 邊界與分段
- `Allow-Write: false` 或 `Mode: investigate`／`review` 不開 `[DEV]`／`[OPS]`；預設 `deliver` 也只在已授權範圍內推進。未知真因先做 `[RES]`／`[ARCH]`，不預猜 scope 或預建出貨卡。開始交付承諾才檢齊 AC 覆蓋、情境及依賴。
- `Pipeline:` 明訂與 `Mode` 相符的流程，`Start-At:`／`Stop-After:` 限定實際步驟（交付順序 `repro → design → implement → ci → review → ship → accept`）。到停點記 checkpoint／等待，依使用者指示用 `devflow epic advance` 推進；流程推進不代表新增權限。
- board slug 由 `devflow repo list` 查；`devflow repo path <slug>` 是預設分支主 checkout，PR 卡由 dispatcher 準備 `wt/<task-id>` worktree。

## 3. 八種卡型與角色邊界
| 卡片 | assignee | workspace | 交付 |
|---|---|---|---|
| `[EPIC]` | orchestrator | `dir` | 驗收結論（Hermes 建） |
| `[RES]` | researcher（查碼／歷史）；devops（依授權讀目標證據）；`review` 模式可 reviewer | researcher `scratch`；devops／reviewer `dir` | 根因與可查證的來源 |
| `[ARCH]` | architect | `dir`（唯讀） | 決策、介面、`target_files` |
| `[DEV]` | developer | `worktree` | exact-head CI 的 PR；同卡獨立審查 |
| `[OPS]` | devops | `worktree` | infra PR；同卡獨立審查 |
| `[SHIP]` | devops | `dir` | 合併與同版整合結果；有部署才交讀回 |
| `[ADV]` | default（租戶指定 advisor 模型） | `scratch` | 評估並交 `verdict: ok/revise`，不代表核准 |
| `[ADJ]` | orchestrator | `dir` | 跨卡調整、熔斷或失敗卡處理 |

工作卡由 orchestrator 規劃建立。例外：`[SHIP]` 因程式碼問題失敗時，devops 可開修正卡與接續 `[SHIP]`，原卡事後補丁上限 2 張，不回連至原 `[SHIP]`。其他角色把計畫調整寫進 `followups`。

## 4. 卡片、證據與交接
- 標題、提問與 body 寫白話目標和結果；SHA、run、容器旗標與改動檔清單放交接 metadata 或證據留言。卡片 ≤ 600 字（不含固定 `## 本卡完成` 與 EPIC 的驗收／原話／決定）。`覆蓋：`、`EPIC:`、`Allowed-Scope:`、`Out-of-Scope:`、`Verify:` 是結構化例外。
- `[DEV]`／`[OPS]` 有固定 `## 本卡完成`、`覆蓋：AC-n`、非全域 `Allowed-Scope:`、`EPIC:`；選填 `Out-of-Scope:`（繼承 `## 不能碰`）、`Non-Goals:`、`Verify:`。先完成並讀回 repo initial contract、branch protection 與 required checks 才派 PR 卡，建卡必須 `goal_mode=true` 及 `completion_contract="OWNER/REPO"`。`contract=no`、無法讀回或方案不支援時停止，不改用無契約卡。
- 交接前以 `devflow check handoff` 檢查 metadata。`[ARCH]` 的 `target_files` 要全部納入下游 `Allowed-Scope:`。PR 卡的 `kanban_request_review`／`kanban_complete` 必帶 `published_pr`，附實際 `head_sha`、`changed_files`（含改名兩端）、callers、測試與確切證據。`summary` 寫白話結論；作者只送同卡 review，不自己完成。
- 自動化 AC 只用 head/base CI 與 default branch 現行 SHA 的隔離整合 CI 驗收，逐情境／子句核對版本、run、attempt、真實輸出與斷言。`deployment.json` 只驗證另行授權的正式部署讀回，不證明 AC。空跑、mock、smoke、舊 run 或口頭同意都不是 PASS。
- `## 使用者決定` 中 `devflow answer` 寫入的 `[E#<id>]` 原文不可改寫、刪除或偽造。答覆紀錄不是 operator 核准。

## 5. 推進、阻擋與身分
- 每輪結束呼叫適用的終結工具（`complete`／`request_review`／`request_changes`／`block`），長操作用 `kanban_heartbeat`。worker 用 `kanban_*` 改看板；需 edit／archive／link／unlink／assign／resume 由 orchestrator 用 `devflow-ops`。不改 Hermes runtime 或另起 scheduler。
- `capability` 是缺權限／工具；`needs_input` 是需要人決定或必要判斷不可取得；`dependency` 用於等待已連結的前置卡或 pipeline 停點。一般提問首行 `問題：<具體問題>？選項：A / B（建議 A）`，下列背景與後果；要使用者動手就明說「做完回覆『完成』」。核准題保留原問題與完整版本、原請求碼／計畫雜湊。
- 受保護檔 `devflow approve` 和 `devflow approve-plan` 只由 operator 在獨立受保護 runtime 親自記錄，Bot Chat／worker 不代跑。GitHub 只用不同登入、不同憑證目錄的 builder 與 reviewer；`devflow-judgment` 固定由 reviewer 送出，不改用 builder。登入、目錄及 UID 檢查不是 OS 隔離。沒有憑證／執行隔離不作可信交付。不輸出秘密，不在有寫入憑證的環境跑 PR 程式。
- 同卡退件到 `max_review_rounds`（預設 2）即熔斷，由 orchestrator／architect 重檢根因；計畫、卡片與回合預算照 `roles.json`，不靠重派或換模型放行。
- 已授權的部署／正式操作只走指定的受保護 workflow；現行公版為手動 dispatch，不隨 merge 部署。與 repo 強制政策不相容就停止，不覆寫政策或使用其他通道。
- 回答阻塞題、轉交 operator 核准、擴充 scope 或推進 pipeline：`skill_view devflow-chat`。查完整參數：`skill_view devflow-cli`。各角色額外方法論依 `roles.json` 分配，不安裝私有替代流程。
