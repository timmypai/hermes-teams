# devflow｜Hermes 七 Bot 共用開發流程

這是可安裝到新／既有 repo 的流程原始碼，不代表已派工、測試或部署。Hermes 原生 Kanban、dispatcher 與七個 profile 管任務；GitHub 保存 PR 與 CI 證據；部署狀態以目標讀回為準。接入範本不取代 repo 既有強制安全、分支、審查、發布或部署政策，即使 EPIC 沒抄錄亦適用。要求衝突就停在該步驟，向有權者確認。

## 流程

```mermaid
flowchart TD
  U((使用者)) <-- "Hermes Talk 語音/文字<br/>目標 + AC-1..n" --> H[hermes 預設 Bot]
  H -- "[EPIC] 卡" --> O[orchestrator]
  O -- "devflow check plan" --> C{計畫風險模式}
  C -- advisor --> ADV["[ADV] hermes advisor"]
  C -- needs_input --> U
  ADV -- revise --> ADJ["[ADJ] orchestrator 調整"]
  O -- 選用 --> R[researcher]
  O -- 選用 --> A[architect]
  R --> D
  A --> D[developer<br/>Codex app-server<br/>先寫情境（紅）+ 實作（綠）]
  D -- "PR + exact-head CI" --> V[reviewer 獨立審查]
  V -- request_changes --> D
  V -- 通過 --> S["devops [SHIP]<br/>合併、同版隔離整合 CI<br/>另獲授權才部署並讀回"]
  S --> O2["orchestrator 驗收<br/>devflow check acceptance"]
  O2 -- "全 PASS：完成通知" --> H
  O2 -- FAIL：補卡 --> D
```

- **一個 repo = 一個 Kanban board**；卡片依賴就是流程，dispatcher（default gateway 內）依依賴自動派工。
- **卡片寫範圍，交接附證據**：標題與敘述用白話，依卡型使用固定完成條件與 `覆蓋：AC-n`。`Allowed-Scope:`、`Out-of-Scope:`、`Verify:` 是結構化例外，寫實際 repo 相對路徑 glob 或明定檢查；不在白話段落貼 SHA、run ID 或實作清單。交接 metadata 才列實際 `changed_files`、`callers`、檢查、PR 與 run。
- **驗收貫穿全程**：Hermes 把「怎樣算完成」寫成編號 `AC-n` 並標類型（`[ui]`/`[api]`/`[cli]`/`[lib]`/`[manual]`，語音確認一次）→ orchestrator 把每條展開成 Given/When/Then 情境 `<EPIC>/AC-n.Sm` → developer 先寫可執行情境再實作 → 證據鏈見下方「驗收證據鏈」，全 PASS 才完成 EPIC。
- **計畫與自動推進**：dispatcher 依 parent 派工；EPIC 等子卡時，tick 修復漏設的 `goal_mode` 與固定完成文字，按變動重查卡型、scope、依賴、AC 與情境覆蓋。規則錯誤交 `[ADJ]` 修正。`policy.plan_risk_mode` 明訂語意風險處理：`needs_input`（預設）對不可逆、超出原話／範圍的計畫請使用者定錨；`advisor` 將已判出的疑慮交 `[ADV]`；`off` 不做語意檢查。三種模式均不豁免規則、審查或部署授權。
- **看板自動化**：gateway 的 `on_kanban_dispatch_tick` hook 執行 `devflow tick`，處理 orchestrator 留下的 `devflow-ops`（同一區塊依序執行，第一個失敗後停止）、PR 判斷、卡片恢復、問題路由與計畫檢查。配額不足、缺判斷結果或必要模型不可用時，留待恢復／人處理，不改用其他 provider。
- **上限**：`roles.json` 的 `policy` 與 `worker_config` 控制每輪時間／回合、review 次數、每 EPIC 卡數、PR 檔數、調整與補丁卡數。熔斷後重檢根因或交人定錨，不用重派避開閘門。
- **分段交付**：EPIC 的 `Allow-Write:`／`Mode:` 決定可否交付，`Pipeline:` 可明訂與模式相同的流程。`Start-At:`／`Stop-After:` 限定本輪；本機實作或 exact-head CI 停點用 `devflow checkpoint` 讀回並留證，經使用者指示以 `devflow epic advance` 推進。探索先取證，不先猜 `Allowed-Scope`；進交付才檢齊 AC、情境及依賴。`devflow check handoff` 檢查結構化交接：研究交根因與證據、設計交決策與 `target_files`（下游 scope 必須涵蓋）、作者交 exact-head PR 與測試。
- **Preflight**：在乾淨的卡片 worktree 對 exact HEAD 檢查 scope、檔數、保護檔 hash、PR 格式與必過命令。操作者必須明設 `DOCKER_HOST=unix:///<已授權的本機 socket 路徑>`，不預設使用 `/var/run/docker.sock`；runtime Git 必須支援 `git check-attr --source`。若該提交的 `export-ignore`／`export-subst` 會刪減或改寫快照，preflight 拒絕執行，不能拿不同內容冒充同版。預載無秘密的 `DEVFLOW_PREFLIGHT_IMAGE=sha256:<64 個小寫 hex>`，內含 Bash、git、tar、Python 3、原生工具與離線依賴。每條命令只看該提交的檔案，各走獨立、無網路、無 host 掛載／憑證的容器；不可假設有原始 Git 歷史。缺能力或 `--no-test` 不是通過，不退回 caller 代跑。

## 七個 Bot

| Bot（profile） | 職責 | 卡片 | 主要技能 |
|---|---|---|---|
| hermes（default） | 語音／文字 intake、AC、EPIC、回報進度與 advisor（不替人核准） | `[ADV]` | devflow-intake；grilling |
| orchestrator | 拆解（吞吐檢查）、AC 覆蓋、串依賴、等待、逐條驗收、處理失敗 | `[EPIC]` `[ADJ]` | devflow-orchestrate |
| researcher | 一手來源、方案比較、PoC | `[RES]` | devflow-research |
| architect | 架構、模組邊界、資料模型、介面、ADR | `[ARCH]` | devflow-architect |
| developer | Codex app-server 在 worktree 實作、測試、驗收情境、PR、CI | `[DEV]` | devflow-develop；tdd；diagnosing-bugs |
| reviewer | 不同 GitHub 帳號獨立審查同一 head，核對 CI、範圍與 callers，做獨立行為探測後批准或退件 | review 欄 | devflow-review；code-review |
| devops | repo 接入、runner、merge、部署、回滾 | `[OPS]` `[SHIP]` | devflow-devops |

重要的流程與閘門直接寫進各角色的 devflow skill，不要求安裝其他流程的私有技能。

完整分配見 `roles.json`。pstack 透過 plugin 載入，每個 profile 以 `skills.disabled` 只留分配到的；mattpocock 技能依 `roles.json` `mattpocock_skills.sha` 固定 commit SHA vendor 在 `vendor/mattpocock-skills`（`install.py` 驗證確切 HEAD 與乾淨工作樹，不隨上游漂移），以 `roles/<role>/` 符號連結經 `skills.external_dirs` 提供。

開發規則由 `codex/AGENTS.md` 與 `devflow-develop` 提供；安裝只移除 `roles.json` 中具名的舊技能（包括 `ub-mode`），不清除其他已安裝技能。

**必過 lint 與參考指標分開**：`ci.yml` 的 `quality` job 執行 `.devflow/quality.sh` → `DEVFLOW_LINT_CMD`，非零或未設定就擋。獨立 `quality.yml` 的 `metrics` 只作診斷，其失敗不是 lint 通過。未提供可執行的 `.devflow/coverage.sh` 時只報不含 coverage 的複雜度與重複率，mutation 標示未量測；不猜 test stack 或換命令。提供 hook 才使用其 coverage 資料並執行對應量測。

## 語音入口（Hermes Talk）
- `hermes-talk` plug-in 用 OpenAI Realtime 做雙向語音。語音 session 的提示只有 `SOUL.md`（`PERSONA`，上限 4,000 字）、記憶與 skill 目錄摘要，**看不到 skill 內容**；能直接執行的只有少數唯讀工具，其他工作委派給背景 Hermes agent，結果回來時由語音念出。
- 所以語音端的收需求步驟寫在 `souls/default.md`：用 mattpocock `grilling` 的語音版逐輪釐清（一輪最多 2 題、每題附建議答案、事實自己查、決定交給使用者；說「拷問我」「grill me」時對任何計畫或決定都這樣問），整理成帶類型的 AC、念一次確認，再委派「用 devflow-intake skill 建 EPIC」並附上全部資訊；背景 agent 跑 D0（`devflow check ac`），需要使用者回答時不建卡、把問題回傳給語音。
- 語調：SOUL 開頭規定台灣腔調華語與台灣用語（hermes-talk 的 `PERSONA` 第一段）；Hermes 原生 GPT-Live 模式用 `roles.json` 的 `voice.gpt_live.instructions` 寫同一規則。
- 限制：背景結果只送回發起它的語音 session；Kanban 的進度與完成通知走 gateway 聊天平台，不會進語音。語音中問進度時，由 Hermes 委派背景 agent 讀看板。

## Decisions API 判斷點

| 判斷點 | 何時 | 問什麼 | 疑慮時 | API 無法使用時 |
|---|---|---|---|---|
| D0 `check ac` | 建 EPIC 前 | AC 是否清楚、貼近原話 | 修改或請使用者決定 | 未判定，不建卡 |
| D1 `check plan` | 計畫變動時 | 卡型、範圍、依賴、AC 覆蓋必查；啟用語意風險時比對原話與不可逆操作 | 依 `plan_risk_mode` 請人定錨或詢問 advisor | 需語意判斷時未判定，不以其他模型代答 |
| D2 `check pr` / `ship merge` | 送審與合併前 | 同版 PR 的範圍、保護檔、修正標記、理由、教訓與標準流程 | 審查疑慮；必要時另取得有權者對該 head 的核准 | 未判定，不合併 |
| D3 `devflow check acceptance` | orchestrator 最終驗收（確定性檢查全過後） | 完整結構化 Then 子句以確定性收據判定；其餘 AC 由 Decisions 看實際證據與斷言（base 紅燈是否落在目標行為由 reviewer 判斷） | 該 AC FAIL，依原因修正 | 需要模型時記 `UNJUDGED`（exit 3）：不補卡，`needs_input` 告知使用者 |

- 每次呼叫失敗（網路、429、5xx）先等 5 秒重試一次；4xx 直接算失敗。沒回答的題目一律視為無法判斷。
- 模型各有指定職責。不可用不是反對也不是通過，不以 advisor、另一個 provider 或卡片上的自述代替缺少的判斷。

## CI/CD

| 階段 | 執行位置 | 內容 |
|---|---|---|
| PR／整合 CI | GitHub-hosted 隔離環境 | `ci.yml` 匯總 `quality`（原生 lint）、`test`（原生測試）、`check`（rules／教訓）、`verify`（真實成品情境）；PR 另需 `verify-base`。`devflow-ci` 必須成功。PR head/base 證據是 `devflow-evidence-pr/base-<head sha>-<attempt>`（`pr`、`base` 分別命名）；default branch 現行 SHA 的 dispatch 完整驗收產生 `devflow-evidence-integration-<sha>-<attempt>` |
| Deploy（選用） | 租戶指定的受保護 environment、目標 self-hosted runner | 預設 `DEVFLOW_DEPLOY=false`。合併不部署；另核准 repo／目標／動作／完整版號後才 dispatch `deploy.yml`，`expected_sha` 必須等於預設分支當前 SHA。核對環境與該 run 的獨立核准，再建置、啟動並讀回運行中容器／映像上的 revision 與健康。`devflow-evidence-deploy-<sha>-<attempt>` 的 `deployment.json` 不含 AC。失敗採證，以上次成功 release 嘗試恢復，不宣稱新版上線 |
| Repro（除錯） | GitHub-hosted `ubuntu-latest`，`workflow_dispatch` | `repro.yml`：任一分支起服務、只跑指定情境（`DEVFLOW_ONLY=<EPIC>/AC-n[.Sm]`）、全程 trace、採證 → artifact `devflow-repro-<run>`。developer 用它在 Hermes 外重現整合層問題，不碰正式主機、沒有部署秘密 |
| Operate（另行授權的正式操作） | 受保護 environment、目標 runner | `devflow operate <slug> <op>` 經環境核准才執行預設分支審查過的 `.devflow/ui/ops/<op>.spec.ts`；不傳秘密參數，保留實際結果與截圖。不是部署或整合驗收 |

**接入必填**：在 `.devflow/config.env` 明定 `DEVFLOW_LINT_CMD`、`DEVFLOW_TEST_CMD`（單引號包住 Bash 命令或 repo 自有入口）。真實測試寫 JUnit 到 `$DEVFLOW_JUNIT`，至少一個通過案例且無 failure/error；指定 `$DEVFLOW_TEST_ONLY` 時跑該檔。缺命令、未執行、空報告不能換命令或用 metrics 代替。產品情境在 `.devflow/verify.sh`；UI 在 `.devflow/ui/` 固定 Playwright 版本並提交 `package-lock.json` 供 `npm ci`。

**服務與部署**：服務映像要帶 `org.opencontainers.image.revision=$DEVFLOW_SOURCE_SHA`，由 `DEVFLOW_SERVICE` 的容器埠 `DEVFLOW_APP_PORT` 映到 `127.0.0.1:$DEVFLOW_PORT`，為 `DEVFLOW_HEALTH_PATH` 指定實際唯讀、成功回 2xx 的端點。部署前，將 repo variable `DEVFLOW_DEPLOY_ENVIRONMENT` 指向既有 GitHub environment，配置獨立 required reviewers；核准須能核對環境 ID、本次 run 與非發起者的 reviewer。舊 run 不重用授權，要重新 dispatch。正式操作也要經受保護環境，不從一般 worker 直連。

**Codebase 分析不是另一個 CI job**：規劃先沿真實入口、介面追到 callers／消費者與測試。developer 交出同一 head 的變更檔（含改名）、受影響的路徑／符號、AC、執行命令與證據；reviewer 依 diff 及 references 獨立核對。可用 LSP／索引時記錄實查的關係；未接索引、找不到動態 caller 或沒跑測試要說明，不把技能名稱當成已執行的驗證。

**診斷與除錯**：`capture.sh` 只讀（容器清單、`State` 的退出碼/OOM/健康/重啟次數、限時 log、健康探測、主機磁碟/記憶體），不輸出 `Config.Env`；`redact.py` 以 `deploy/.env` 的值與常見憑證樣式遮罩，遮罩失敗就刪 log。遮罩是盡力而為，應用程式仍不應記錄秘密。診斷 artifact 與 AC 證據分開，保留 7 天。

**驗收證據鏈（真的驗證，不是空跑）**：
- 情境：每條非 `[manual]` AC 至少有一個可執行的 `S<m>`，各有 Given/When/Then。`[manual]` 必須提供與該 AC 對應的非空實際觀察（`--evidence`），缺證據就是 FAIL。
- 執行：有服務的 `[ui]`/`[api]` 用 `.devflow/ui/ac.ts` 的 `scenario()`（Playwright，`retries: 0`），`[cli]`/`[lib]` 用 `verify.sh` 的 `scenario`（打建好的映像或套件）。兩者寫同一種事件，`acceptance.py` 彙整成 `acceptance.json`／`acceptance-matrix.md`；情境失敗不中斷，最後才以非 0 結束；不再有「沒有 Dockerfile 就略過」。
- 紅綠證明：`verify-base` 在 PR base 上用 head 的 `.devflow/` 只跑 `Covers:` 的情境。RED = 健康檢查與 Given 通過、第一個失敗在 When/Then；base 也通過（GREEN）只有 `Already-met:`、Given/環境失敗（INVALID）只有 `Base-unverifiable:` 才放行，兩種理由都由 `devflow-judgment` 與 reviewer 判斷。
- 子句：在 `.devflow/scenarios.json` 可用 `then_clauses`（搭配文字 `then`）或結構化 `then`，以具名測試／收據對應每項 Then 主張。`DEVFLOW_REQUIRE_THEN_CLAUSES=true` 時不可省略；`devflow check clauses` 可先檢查覆蓋、測試與 runner 可達性。驗收核對 head/base/整合 CI 的 `test-results.json` 與實際收據，不用宣告或情境總綠燈代替逐項證據。
- 身分：PR head/base 核對 repo、workflow、event、SHA、run、attempt 與非空報告。最終驗收鎖 default branch **目前** SHA D：每個相關 PR 合併點須為 D 的祖先，完整情境須在 D 的隔離整合 CI 通過。若 D 最新 run 未成功，不能選更舊綠燈。
- 部署：啟用部署時另需 D 最新 `deploy.yml` dispatch 的 readback artifact：`deployment.json` 的 `identity`、`service`、`container_id`、`image_id`、`source_sha`、`health` 與真實目標吻合。自訂 build 必須把 `DEVFLOW_SOURCE_SHA` 寫入 `org.opencontainers.image.revision`。正式環境不跑 smoke 或一般 AC；只回報讀回的版本。無部署只報 `integration_sha`，不填 `deploy_sha` 或服務網址。
- 判斷：證據缺失、範圍不符或版本不符直接 FAIL。完整結構化子句由收據判定，其餘 AC 在確定性條件通過後才交 Decisions；JSON 結果的 `excerpt_manifest` 記錄送判的來源與證據文字片段（路徑、總字數、送出字數及是否截斷），不是額外的執行證明。`--review` 只檢查 PR 所覆蓋的情境，不做最終驗收；reviewer 仍須獨立查閱完整證據並判斷 base 紅燈是否為目標行為。最終檢查 exit 0 且每條 PASS 才完成；未判定、未執行、mock、smoke 或口頭同意都不能改判 PASS。
- 限制：PR 可以改自己的 `ci.yml`、`verify.sh`、`acceptance.py`，所以身分核對擋得住用錯 run、舊版本、別的 EPIC 的報告，擋不住刻意偽造；防偽需要驗收程式改由 default branch 或 Hermes 端提供（見「信任邊界」）。

**規則與教訓（用檢查取代 prompt）**：同樣的錯誤不再寫進 skill 提醒，而是變成 `check` job 的檢查。
- 規則 `.devflow/rules/<id>.toml`：路徑範圍 + 正規表示式，**每條必須附 `expect = "fail"` 與 `"pass"` 範例**；`check` 先用範例自測，規則抓不到自己的錯誤範例就 CI 失敗。範本內建 `no-sleep-fix`（固定等待掩蓋時序問題）、`no-suppress`（壓 lint／型別警告）、`no-skip-test`（跳過或聚焦測試）；各 repo 自行加模組邊界等規則。
- 豁免：該行或上一行 `devflow: allow <rule-id> L-NNNN`，L-NNNN 必須是存在的教訓。既有 repo 接入時 `check.sh --write-baseline` 記錄舊違規（以規則＋路徑＋該行內容比對），之後只擋新增。
- 教訓 `.devflow/lessons/L-NNNN.toml`：事件、根因、分類、由什麼擋（`rule`／`test`／`journey`／`template`／`cli`／`skill-only`）；`check` 驗證 ref 指到的規則或檔案確實存在，`skill-only` 必須寫理由。
- PR 的 lesson gate：`fix:`／`revert:` 說明須有 `Lesson:` 或有理由的 `No-lesson:`。同一根因再次出現須更新原教訓。新規則要能在 base 報錯；新回歸測試用 `DEVFLOW_TEST_ONLY` 與真實 JUnit 證明指定案例在 base 為斷言失敗、head 通過，不以 error、skip 或測試收集失敗代替。顯式 `No-proof:` 需獨立審查；不能宣稱被豁免的證明已執行。
- `check pr` 比對 scope、變更檔數、保護檔與 hash，也依 PR 內容做語意判斷。保護檔的人類核准只採 `devflow approve` 的 repo／PR／exact-head 請求記錄；計畫風險同意只採 `devflow approve-plan` 綁定該 EPIC 計畫雜湊的記錄。worker、EPIC 文字、模型或 reviewer 都不能代替操作者。判斷結果綁 head、標題與說明，未判定不換模型。`ship merge` 合併前還要重新核對同一 head 成功 CI 與獨立 reviewer 最新有效核准。
- `devflow-judgment` 由獨立於 builder 與 PR 作者的 reviewer 帳號送出，不替代 GitHub review 或人類核准。保護檔與計畫核准由 operator 親自在受保護 runtime 記錄，要求 `operator.uid` 為相符的非 root EUID；bot 不代跑。UID 比對、不同登入與不同目錄不是 OS 權限隔離：必須防止 worker 讀其他 token、改 config 或寫 operator state，並隔離不可信 PR 程式，不得退回共用 builder 身分。透過 `config.json` 的宣告式 `isolation_mode`（由 `devflow repo doctor` 讀回）區分邊界：`os_isolated`（預設）要求完整 OS 憑證隔離才可出貨與部署；operator 明示宣告 `single_user_desktop` 時，揭露單人桌面無 OS 憑證隔離，允許在不放寬雙帳號、exact-head 與保護檔規則的前提下推進 PR、GitHub-hosted 隔離 CI 與獨立審查至 `Stop-After: review`，但 `ship merge` 與自動部署／`operate` 強制 fail-closed，須由人工合併或改於 `os_isolated` 環境執行。
- **Kit CI**：`DEVFLOW_KIT_TEST_IMAGE` 是公開可信的 `image@sha256:<64 hex>`，含 Bash、git 與相容 Hermes SDK；`DEVFLOW_KIT_TEST_PYTHON` 是 SDK interpreter 的絕對路徑。CI 從 `devflow/tests/requirements-kit.txt` 驗證 pytest wheel 雜湊後，在無網路的建置步驟加到一次性測試映像，不推送映像或使用正式憑證。缺設定就失敗。這些本機契約與邏輯回歸只驗 kit，不是已派工、合併、部署或產品 AC 的證據。

**信任邊界**：共享 self-hosted runner 的 repo 與 workflow 可能接觸同一使用者的 rootless Docker；workflow 條件不是主機隔離。先讀 repo 強制安全／准入政策，不因 EPIC 沒重述便略過。若標準通道不符合該 repo 政策，停止部署而非降級。平台授權、secret、runner 與環境保護由操作者配置，不在 PR 執行環境測試。

**部署就緒（讀回，不假設）**：`devflow repo doctor <slug>` 檢查契約檔、埠、required checks 與啟用部署時的 runner、fork approval。ruleset 不支援或無法讀回不是通過。`deploy_ready` 只描述接入條件，不代表平台已核准或版本已上線。用在：
- `devflow repo add`：申請 runner 後最多等 2 分鐘讀回註冊，輸出 `deploy_ready` 與各項結果。
- 新 repo 的 initial contract、branch protection／required checks 與獨立讀回由有權者依 repo 政策先完成，之後才派可自動合併的 PR 卡。缺契約、`ci-required` 或方案不支援 ruleset 時停止；不能用第一次無保護的自動 merge 啟動流程。
- `devflow ship merge`：`runner-online`／`runner-request`／`fork-approval`（PR 修不了的通道項目）沒過就不判斷、不合併，exit 5 並輸出現成的 `capability` 問題，`[SHIP]` 照它 block，tick 把問題送到你看的聊天。這三項不放進計畫：`contract=yes` 的 `[OPS]` 一定要有 PR 才能完成。
- 沒有讓 tick 主動通知 runner 問題：Hermes 只能 block `ready`／`running` 的卡，留言也不會通知聊天，所以問題由 `[SHIP]` 的 `capability` block 帶到聊天。

- repo 契約：`templates/repo/`（`devflow contract <slug> . [--ui]` 補進授權的 worktree）。保護可用 `devflow repo protect <slug>` 設定；生效以平台讀回為準。所有 `[DEV]`／`[OPS]` 必須帶 repo 的 native completion contract。
- Runner：經授權的 `devflow repo add` 可申請；不部署用 `--no-runner`。另可 `devflow runner request OWNER/REPO` 與 `runner status` 查註冊結果。request/status 路徑依安裝的資料根；主機端由受控 service 安裝，不用容器內的任意工作流操作主機。
- 服務綁 `127.0.0.1:<port>`。有部署讀回才提供 `devflow repo access <slug>` 的 SSH tunnel 與網址（租戶 `host.ssh`）。入口或對外公開需遵守 repo 強制政策與授權；網址不是已健康或 AC 通過的證據。
- 專案綁定：一個 Hermes 專案（根 profile）↔ 一個看板 ↔ 一個 repo。`devflow repo add` 呼叫 `repo bind`：找主路徑就是 clone 的專案沿用，沒有就新建，再寫看板 `board.json` 的 `project_id`（Kanban API、Mobile、語音讀這個）與專案的 `board_slug`。同 remote 的專案在別的路徑、專案已綁別的看板、多個候選、看板指向已封存專案時一律停止、不做變更，由人處理。`devflow repo doctor` 唯讀檢查綁定與部署就緒。

## 身分與權限
- **租戶設定**：操作者提供不入版控的 `$DEVFLOW_ROOT/config.json`（或以 `DEVFLOW_CONFIG` 指向絕對路徑）。七個 `profiles.<role>.provider` 仍須明設；`model: auto` 代表保留該 Hermes profile 已存的有效主模型，沒有就拒絕安裝，不把 `auto` 寫成模型名稱。每個 `model` 也可明設具體值。`advisor.model/provider`、`decisions.model/url`、`host.ssh` 另行設定；provider 需要時才設 `plugins`、`api_mode`、`base_url`。配額或 provider 不可用不換模型重派。
- **GitHub**：只設定 `gh.builder`、`gh.reviewer`。兩個欄位都是 GitHub.com 已登入帳號的絕對 `GH_CONFIG_DIR`；目錄不得相同或互相包含，登入也必須不同。reviewer 憑證需要 GitHub review 與 commit status 寫入權限。升級時移除舊的 `gh.judgment` 欄位；devflow 不用環境變數改選帳號。部署憑證不提供給一般 worker。語意判斷用 `DEVFLOW_DECISIONS_API_KEY`，不跨 profile 探索金鑰或在 repo 留值。
- **Codex**：開發者 profile 的模型與 app-server 模型須相符。`bin/codex-developer` 使用指定的 `DEVFLOW_CODEX_BIN` 或 PATH 中的 `codex`；該租戶的 skills、模型、登入皆在 `$DEVFLOW_HERMES_DATA/profiles/developer/codex`，不借用其他帳號的 home。沙箱執行許可不授予合併或部署權。

## Hermes 原生限制與對應（不改 Hermes 程式）
| 原生行為 | 影響 | devflow 對應 |
|---|---|---|
| 原生 PR `completion_contract` 核對 exact-head required checks | ruleset 不支援、缺契約或無法查證時不能自動交付 | 由授權操作者先完成 contract／protection 與讀回；不得用 local-only、新建無契約卡或忽略缺 CI 放行 |
| dispatcher 派出的 worker 寫入看板只能透過 `kanban_*` 工具；`hermes kanban` CLI 的寫入（edit、archive、unlink、assign、unblock）與 `kanban list`（會重算 ready）在 worker 內被 Hermes 擋下 | orchestrator 在 `[EPIC]`/`[ADJ]` 不能改寫、封存、解除依賴或重跑別張卡；worker 內的 hook 也被擋 | orchestrator 留 `devflow-ops` 留言；default profile 的 `on_kanban_dispatch_tick` hook（在 gateway dispatcher 內，不受 worker 限制）由 `devflow tick` 執行。devflow 讀看板只用 `kanban show` |
| 卡片通知只送給訂閱的聊天；只有在聊天裡建的卡（與它的子卡）會自動訂閱，新訂閱從當下最新事件開始，不補送之前的事件；default profile 的 `local` 聊天（Hermes 的 Bot Chat）通知器找不到 adapter，訂閱會被無聲略過 | 語音委派、CLI 或 `hermes chat --oneshot` 建的卡沒有人看的聊天；`needs_input` 問題沒人收到，事後補訂閱也收不到那次 block；送到 Hermes Bot Chat 的問題永遠不會出現 | 只有「有人看、通知送得到的聊天」算數：`inbox list` 列的 default profile App（`api_server`）聊天（排除 `local`，以及 oneshot、kanban、subagent、cron session）加上收件聊天。`devflow tick` 每次執行：未完成且沒有訂閱這類聊天的卡，訂閱到它 EPIC 有人看的聊天，沒有就訂閱到收件聊天（`devflow inbox`；`inbox set <chat>` 指定，否則用最近活動的 App 聊天）；卡在 `needs_input`/`capability` 而沒有任何這類聊天收過這次 block 的，用 Hermes 的 `rewind_notify_cursor` 把該聊天的訂閱游標退到該事件前一格，由 Hermes 自己的通知器送出並喚醒 Hermes。每個 block 事件只補送一次（`state/tick.json` 的 `asked`）。負責 bot 有 Bot Chat（且有 terminal）時，問題另外送到那個 bot 的 Bot Chat 由它問，Hermes 只回一行指過去（`devflow pending`） |
| 留言含 PR 網址的卡，dispatcher 24 小時內不重派（除非有交接事件）；unblock 不重設失敗計數 | 開過 PR 後 block / crash 的卡 unblock 了也不會跑；parent 剛完成、留言裡有 PR 網址的卡（例如 `[SHIP]`）進 ready 後也被扣住 | `resume`（block → 取消指派 → 指派回原 Bot → unblock）：Hermes 聊天用 `devflow resume`，orchestrator 用 `devflow-ops`。parent 完成（`promoted`）後還沒跑過就被 `active_pr` 扣住的卡，tick 自動 `resume` 一次（每次 promoted 一次） |
| Desktop 送出訊息有兩道 ownership 檢查，只有第一道（`prompt.submit`）會把訊息轉進 gateway 佇列；gateway 在兩道之間開始一輪（例如看板通知喚醒）時，第二道（`tui_gateway/prompt_turn.py` `_admit_prompt_turn`）直接拒絕 | 在收看板通知的聊天打字，偶爾跳出 `SESSION_NOT_OWNED` 拒絕訊息 | 減緩，不是修正：`devflow inbox set <chat>` 指定一個專用通知聊天後，tick 把所有未完成卡片的通知訂閱移到那裡（移除其他 default profile 的使用者聊天訂閱；各 Bot 的 Bot Chat 保留），你打字的聊天不再被看板喚醒。被拒時重送即可 |
| 模型可用性取決於帳號與 runtime | 不支援或缺憑證會令該角色無法判斷 | 報告缺少的租戶能力，恢復後用原模型；不自動改 provider |
| goal_mode 卡呼叫 `kanban_request_review` 或 `kanban_complete` 前，goal judge 只讀 `title + body` 前 2000 字，判斷卡片「完成」了沒，不知道是哪個工具呼叫（`tools/kanban_tools.py` `_goal_gate`） | body 把送審後才會發生的事（已交 review、批准、合併、部署）寫成完成條件、在文字裡寫送審工具名稱，或「本卡完成」在 2000 字之後，送審永遠被拒 | `## 本卡完成` 是 devflow 的固定文字（`DONE_TEXT`）：`check card` 與 `check plan` 檢查文字與位置；EPIC 等待時 tick 把改過的文字改回固定文字並在 EPIC 留言。用哪個工具交出寫在 skill（`devflow-develop` §6），judge 讀不到 |
| 卡片 done 後不能回到 review 欄（`kanban_request_review` 只接受進行中的卡） | `[DEV]`/`[OPS]` 作者自己 `kanban_complete`（沒送審）後，PR 沒有獨立審查，`[SHIP]` 合併不了 | 預防：固定文字寫明「審查在本卡自己的 review 欄」，skill 寫明作者只用 `kanban_request_review` 交出。發生時 orchestrator 照 `devflow-orchestrate`「C. 調整」建接續卡送審 |
| worker 用 needs_input/capability block 的問題一律等人回答 | 「請管理端修工具／交接」這類流程問題送到使用者，沒人能答，整條鏈停住 | 預設 `auto_flow_adj: false` 不跑額外 LLM 元循環（由 `devflow pending` 呈現或交 orchestrator 處理）；明確啟用 `auto_flow_adj: true` 時，tick 對每次 block 問一次 Decisions「是否只有使用者能回答」，有把握不是（機率 ≤ 1−`pass`）就建 `[ADJ] 流程阻塞 t_x`（body 第二行 `處理：t_x`）給 orchestrator，一張卡最多 `adj_per_card`（預設 2）張 `[ADJ]`，超過即照常問使用者。 |
| Bot 的瀏覽器在 Hermes 容器裡；每個 rootless Docker 都是 `--disable-host-loopback`，容器連不到主機 `127.0.0.1` 上的服務 | Bot 看不到也操作不了已部署服務的畫面，改請使用者開 SSH tunnel 代做 | `devflow operate`：在能連到服務的 VM runner 上跑 repo 裡審查過的 Playwright 操作腳本，回傳結果與截圖；devops 有 `vision` 看截圖。skill 規定畫面操作由 Bot 做，只有本人在場、同意、本人帳號登入/MFA、只有他有的資料才問使用者 |
| 卡片 unblock 後再 block 同樣的問題，Hermes 判定重複阻擋（`block_loop_detected`），卡轉進 triage 並通知「orchestration attention needed」 | 使用者對「請你設 secret」只回「同意」，Hermes 就交回答案重跑；重查仍缺、再 block 同一題，卡進 triage | 預防：要使用者自己動手的 `capability` 問題寫成「請你 <動作>，做完回覆『完成』」，Hermes 與 Bot Chat 只在使用者說做完或暫緩時才 `devflow answer`。已進 triage：`devflow pending` 仍列出這題，使用者做完後照常 `devflow answer` 或 `devflow resume` |
| worker 建立新卡在 `triage` 並連成下游卡的 parent，但沒有 `needs_input`/`capability` block | dispatcher 不認領 `triage`，EPIC 留言也不喚醒等待中的 orchestrator，`flow_blocks` 與通知都不觸發，依賴鏈無聲停住 | `devflow tick` 的 `stalled_triage` 偵測到有未完成下游卡且無 block 事件的 `triage` 卡時，自動建一張 `[ADJ] 流程阻塞 t_x`（`處理：t_x`）交 orchestrator 確認規格／路由並以 `devflow-ops` `resume` 移出 `triage`；已有未完成 `[ADJ]` 則改留言該卡；達 `adj_per_card` 上限時改將該卡轉為可回覆的 `needs_input` 問題通知使用者 |

## 新 repo / 既有 repo
提供 repo、目標、完成條件與授權範圍。新增 repo、設定權限或註冊 runner 不是本地改檔的預設動作；新 repo 先由有權者完成 initial contract／protection 並讀回。更新 kit 不會自動換掉 consumer 既有契約：在授權的 worktree 比對 `templates/repo/`，保留 repo 較嚴政策，經契約 PR、同版 CI、獨立審查與必要 operator 核准後升級。

## 檔案
| 路徑（相對於 `$DEVFLOW_ROOT`） | 內容 |
|---|---|
| `roles.json` | 角色、技能分配、設定 |
| `souls/` | 各 Bot SOUL（install 時寫入 `<profile>/SOUL.md` 的 devflow 區塊） |
| `skills/` | devflow 團隊技能 |
| `bin/devflow` | repo / board / contract / runner / preflight / check card / check plan / check acceptance / check pr / ship merge / approve / approve-plan / stats / tick CLI 入口 |
| `lib/` | 模組化核心函式庫：`policy.py`（宣告式政策）、`kanban_adapter.py`（Hermes DB 適配器）、`scope.py`（範圍與清潔度檢查）、`preflight.py`（開發前自檢）、`breakers.py`（熔斷）、`trust.py`（憑證隔離與保護檔 hash）、`standard.py`（公版交付驗證）、`vendor.py`（外部技能 SHA 釘選驗證）、`stats.py`（唯讀流程遙測） |
| `bin/codex-developer` | developer 的 Codex 啟動器 |
| `codex/AGENTS.md` | developer Codex 全域指示 |
| `gitconfig` | 所有 Bot 共用的 git 設定（`GIT_CONFIG_GLOBAL`，經 `gh auth git-credential` 取憑證） |
| `templates/repo/`、`templates/ui/` | repo 契約（CI/CD、deploy、test、驗收情境與 `acceptance.py`）與 Playwright 情境骨架（`ac.ts`） |
| `install.py` | 由部署環境的 Hermes Python 安裝租戶提供的角色設定；不在一般 worker 執行 |
| `state/repos.json` | 已接入 repo 與埠 |

**維運不是預設後續步驟**：本機編輯不需安裝、重啟 gateway 或部署。操作者另獲具體授權後才從可信 checkout 用 `deploy-kit.sh`。明設 `VM`、`VM_KEY`（絕對路徑）、`HERMES_CONTAINER`、非 root 的 `HERMES_RUNTIME_UID`／`HERMES_CONTAINER_USER`，以及容器內的絕對 `DEVFLOW_HERMES_DATA`、`DEVFLOW_ROOT`。非 `--kit-only` 安裝另需 `DEVFLOW_HERMES_PY`；`--host` 另需相對應的 `HERMES_DATA_HOST` 與 `RUNNER_USER`。套件不包含租戶設定或秘密。診斷使用對應 run 的採證與目標讀回；舊的主機直連除錯入口不提供。

**Kit PR 審查**：只有 repo 政策許可且審查與合併皆已授權時才用 `./review-kit-pr.sh <PR>`；這不是本地唯讀檢查。它等待 CI，使用獨立於作者的 reviewer 依 `devflow-review` §4 向 GitHub 送 review；通過並讀回該身分的 exact-head 核准才嘗試合併，退件時 exit 4。明設 `KIT_REPO`、`KIT_REVIEWER`、`KIT_REVIEWER_GH_DIR` 與上述共用連線設定。放寬 gate 需有理由與授權；合併成功仍不是部署授權。見[根 README 的交付政策](../README.md#delivery-policy)。
