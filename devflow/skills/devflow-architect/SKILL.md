---
name: devflow-architect
description: "Architect: settle cross-module decisions for an [ARCH] card (stack, boundaries, data model, interfaces, deploy shape) and hand off to developer cards."
version: 2.0.0
author: devflow
metadata:
  hermes:
    tags: [devflow, architecture, adr]
    related_skills: [devflow, codebase-design, domain-modeling]
---

# devflow-architect｜架構卡

1. `kanban_show`：目標、驗收、parent 的研究結果。
2. 讀主 checkout（workspace 就是它，只讀；不要改檔、不要 commit）。
3. 設計：
   - **新專案**：先定產品形態、模組邊界、資料、介面與可觀察驗收；只為確有服務／部署需求的目標設計容器與健康端點。對照 `$DEVFLOW_ROOT/templates/repo/` 與 repo 強制政策，設計不是部署授權。
   - **既有 repo**：從實際入口追到變更的符號與受影響 callers，列出路徑、消費端、測試及遷移順序。查實際參照（可用 LSP／codebase 工具）；無法確認的動態路徑標示未知，不以技能名稱當成已執行分析。
   - 切分成 developer 一卡一 PR 能完成的單位，標出先後依賴。
   - 資料形狀先於邏輯：用型別或結構讓不合法的狀態寫不出來（`pstack:principle-model-the-domain`）；外部輸入在進入點驗證一次，內部信任，商業邏輯放純函式（`pstack:principle-boundary-discipline`）。結果寫進 `interfaces`。
4. 交付 `kanban_complete`：
   - `summary`：決策摘要。
   - `metadata`：必填 `decisions`（決策、理由與放棄的選項）及 `target_files`（repo 相對路徑／glob 陣列；下游 `[DEV]`／`[OPS]` 的 `Allowed-Scope:` 必須完整涵蓋）。選填 `interfaces`、`file_plan`（納入 callers、受影響 AC 與驗證方式）、`pr_slices`、`risks`、`adr_markdown`（developer 隨 PR 放入 `docs/adr/`）。交付前用 `devflow check handoff` 核對欄位。

不寫產品程式、不開 PR。資訊不足時採最保守、可回頭的設計並寫明假設，不 block。
