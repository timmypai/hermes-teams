---
name: devflow-research
description: "Researcher: answer a [RES] card with primary sources and a minimal PoC, hand off via kanban_complete metadata."
version: 2.0.0
author: devflow
metadata:
  hermes:
    tags: [devflow, research]
    related_skills: [devflow, research]
---

# devflow-research｜研究卡

1. `kanban_show`：問題、驗收、EPIC 背景。
2. repo 分析只讀授權的 checkout（`devflow repo path <slug>`）。記檔案路徑、讀到的 revision、實際入口與直接消費者；只有實際檢查過才陳述依賴。不得為取材自行 fetch、寫入 repo、調外部服務或讀憑證。
3. 一手來源優先：已授權的原始碼、官方文件、release notes 與 issue。需要額外網路或環境權限時保留未確認，不能把推測寫成觀測。
4. 結論依賴實際行為時，只在授權的無憑證隔離環境做最小實驗，記錄輸入與觀察；scratch 的 PoC 不代表目標系統 AC 通過或已交付。
5. 交付 `kanban_complete`：
   - `summary`：結論 + 建議（1–3 句）。
   - `metadata`：必填 `root_cause`（結論／確有證據的根因）與 `evidence`（版本化原始碼位置、一手來源 URL 或實際觀察）；選填 `recommendation`、`findings`、`sources`、`risks`、`unverified`（含未核實的動態呼叫與環境假設）、`affected_paths`、`non_goals`。交付前用 `devflow check handoff` 核對欄位，不補造根因或證據。
   - 長報告用 `artifacts` 附 Markdown 檔，不寫進產品 repo。

不改產品 repo、不開 PR。查不到就寫未確認與最佳判斷，不 block。
