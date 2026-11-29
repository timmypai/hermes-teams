# 開發驗證參考

## 修 bug、退件或部署失敗：教訓與紅綠證據

若同類錯誤可能再發生，新增或更新 `.devflow/lessons/L-NNNN.toml`：`id`、`title`、`event`（PR、run 或卡片連結）、`root_cause`、`category`（`code-pattern`／`architecture`／`verification`／`process`／`kit`），以及 `[enforcement] kind/ref`。依能捕捉根因的最小層級選擇：

- `rule`：只適用於能逐行判定的錯誤。`.devflow/rules/<id>.toml` 要有錯誤行的 `expect = "fail"` 與可接受的 `"pass"` 樣例。用 `bash .devflow/check.sh` 跑自測；新規則須在改動檔的 base 報錯。
- `test`／`journey`：跨行、權限、資料流、時序等行為用測試或驗收情境。`ref` 為 `路徑::測試名`，journey 的測試名用完整情境 ID。新 test 用原生 `DEVFLOW_TEST_CMD`、`DEVFLOW_TEST_ONLY` 與真實 `$DEVFLOW_JUNIT` 證明指定測試 base 是斷言失敗、head 通過；收集錯誤或沒有該測試不算紅。lesson gate 不替 journey 提供自動紅綠證明，情境自己的驗證要求仍適用。
- `skill-only`：其他方式都不可行時使用，寫 `reason`。

`fix:`／`revert:` 說明指定 `Lesson: L-NNNN`，或寫 `No-lesson: <至少 10 字的理由>` 供審查。相同根因再次出現時更新原教訓並強化擋法；若錯誤已在更早 PR 修掉，說明加 `No-proof: <原因與修正 PR>`，由 reviewer 判斷，不宣稱已證明。

## `verify-base` 不是環境測試

`Covers:` 列出本 PR 負責的每個情境完整 ID。head 需要通過，base 的健康檢查與 Given 要先通過，第一個失敗須在 When 或 Then。

- base 通過（GREEN）：先確認 Then 強度。只有真的屬既有行為保護才寫 `Already-met: <id> <理由>`。
- base 到不了 When（INVALID）：先排除情境、seed 錯誤。若 base 確實缺少該前置條件，才寫 `Base-unverifiable: <id> <理由>`。
- 兩種豁免都必須能被 `devflow-judgment` 與獨立 reviewer 查核。修改 PR 說明後核對重跑的同版 CI。

驗收失敗先用 `gh run view <id> --log-failed` 找情境與步驟；`gh run download <id>` 取 `acceptance-matrix.md`、`acceptance.json`、`acceptance-base.json`、`shots/`、`logs/` 或 `devflow-diagnostics-pr-<sha>`。`devflow-quality-<sha>` 的複雜度、重複與覆蓋率只能定位改動的風險；沒有有效報告就標示未執行，不能代替原生 lint 或產品測試。

## 整合故障、部署後才出現的 bug

先核對 run／attempt，讀 `devflow-diagnostics-deploy-<sha>-<attempt>` 的容器狀態、log 與健康讀回。能在原生測試重現就用隔離 preflight；需整個服務才用真實情境與獲准的 GitHub-hosted `repro.yml`。不在正式主機執行除錯程式。

```bash
gh workflow run repro.yml --ref wt/<task-id> -f only="<EPIC>/AC-2.S1" -f trace=true
gh run list --workflow repro.yml --event workflow_dispatch --commit <重現版本完整SHA> --json databaseId,headSha,status,url
gh run watch <id> --exit-status
gh run download <id> -D /tmp/repro-<task>-<id>
```

核對 `evidence/` 的步驟輸出、截圖、trace 與 `acceptance.json`；看 `diagnostics/repro/` 容器狀態和 log。一次變更一個假設，非秘密除錯設定放 `.devflow/repro.env`，暫時 log 加唯一前綴。送 review 前清除暫時設定與 log，保留有效的行為回歸，在 handoff 說明根因。沒有可用的 `repro.yml` 就用隔離 CI，記錄缺少的能力；沒有足夠證據時標記未知，交 orchestrator，不猜版本或根因。

## 有授權的正式 UI 操作腳本

腳本放 `.devflow/ui/ops/<op>.spec.ts`，一檔一 test，依 `ops/look.spec.ts`：JSON 參數讀 `DEVFLOW_OP_ARGS`，秘密由 repo 的 `DEVFLOW_OPS_ENV` 注入，結果寫 `DEVFLOW_OP_RESULT`，不含秘密的關鍵畫面存 `/evidence/`。每步以 `expect` 驗證真的到達；寫入前避免重複建立。正式操作不是驗收情境，另外在隔離 CI 的一次性服務用情境驗證同一行為。
