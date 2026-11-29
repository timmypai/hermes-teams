# 維運參考

## 接入：公版契約對照

`$DEVFLOW_ROOT/templates/repo/` 是權威來源。核對下列實際入口，不拿範例當已設定或已執行：

| 檔案 | 用途 |
|---|---|
| `.devflow/config.env` | `DEVFLOW_APP`、主機 `DEVFLOW_PORT`、容器 `DEVFLOW_APP_PORT`、`DEVFLOW_SERVICE`、`DEVFLOW_HEALTH_PATH`、`DEVFLOW_DEPLOY`，及專案原生 lint/test 命令 |
| `.devflow/quality.sh`、`.devflow/test.sh` | 原生 lint、真實測試及 `$DEVFLOW_JUNIT`；缺命令不通過 |
| `.devflow/verify.sh`、`acceptance.py`、`verify-base.sh` | 產出 `acceptance.json`、`acceptance-matrix.md`，驗證 head 與 base；只在隔離 CI 跑 |
| `.devflow/up.sh`、`playwright.sh`、`ui/` | CI 用 `deploy/compose.yml` 起服務；Playwright 的 `ac.ts` 綁 UI/API 情境，UI 截圖存 `shots/` |
| `.devflow/check.sh`、`check.py`、`rules/*.toml`、`lessons/` | 先自測規則，再掃描追蹤檔；例外引用存在的教訓 |
| `.devflow/deploy.sh`、`capture.sh`、`redact.py` | 核對版本、映像、健康、採證與回滾。採容器 State、限時 log、健康與主機資源；依部署設定和通用模式遮罩秘密，失敗刪 log |
| `deploy/compose.yml` | `image: ${DEVFLOW_IMAGE}` 與 `build`；映像標籤帶 `org.opencontainers.image.revision=$DEVFLOW_SOURCE_SHA`，自訂 build 亦同 |
| `.github/workflows/` | `ci.yml` 的 `devflow-ci` 匯合 lint、test、check、verify，PR 加 verify-base；`deploy.yml` 手動部署；`repro.yml` 隔離重現；`operate.yml` 正式操作；獨立 `quality.yml` 僅 metrics |

部署用 `DEVFLOW_RELEASE_FILES` 列必要回滾設定；GitHub Secret `DEVFLOW_APP_ENV` 提供 `deploy/.env`。服務預設只綁 `127.0.0.1:<DEVFLOW_PORT>`，公開存取另請示。先核對現有環境與獨立審查者，再把 `DEVFLOW_DEPLOY_ENVIRONMENT` 指向該受保護環境。不要為沒有部署的 repo 啟用 `DEVFLOW_DEPLOY`。

## 正式服務 UI 操作

只執行已明確核准的目標、預設分支完整 SHA 及已審查 `.devflow/ui/ops/<op>.spec.ts`；`operate.yml` 的受保護環境必須另核准本次 run。操作腳本由 `.devflow/operate.sh` 呼叫。`--arg` 會出現在 workflow inputs，不放秘密。

```bash
devflow operate <slug> look --arg path=/login
devflow operate <slug> <op> --arg key=value
```

`look` 只是唯讀操作範例；就 `conclusion`、`failures`、`result`、`images`、`run` 核對實際 UI，必要時用 `vision_analyze` 檢查關鍵截圖。非 0 不宣稱操作成功；即使成功也不是部署或驗收證據。

缺 `DEVFLOW_OPS_ENV` 時只讀 `gh secret list -R <repo>` 的名稱；由操作者在 GitHub 設置所需 secret，禁止在聊天收值。回覆後重新讀回，未設定就維持 capability 阻塞。需本人登入、MFA、不可回復操作同意或本人才能提供的資料，才請該操作者輸入。缺必要操作腳本就寫入 handoff 的 `followups` 交 orchestrator，不由 `[SHIP]` 反覆新增上游卡或宣稱完成。
