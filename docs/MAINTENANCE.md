# 組織維護與清理規則

## 現行排程（2026-12-02 核准）

每週日台灣時間 17:00（UTC 09:00）執行原有上游同步；同一 Workflow 在同步成功後接續分支及 Actions 執行紀錄清理。兩者保留期限均為七天（168 小時）。不新增獨立清理排程；若週日 17:00 自動觸發缺漏，同一控制器的 Runner control 完成事件或中央修復 push 可按每週閘門在補跑窗口正式同步，來源成功才清理，已成功同週不重複。每月同步及手動同步不觸發清理。同步失敗則略過本次清理。

清理與同步共用[私有登錄索引](DEPLOYMENT.md#私有專案自主登錄與中央增量索引)。首次切換前沿用 `UPSTREAM_CONFIG_JSON` 的舊清單；索引正式寫入後，使用索引的有效登錄及保留的暫停項目。沿用既有 `CI_ROUTER_TOKEN`。

## 分支清理

沿用原 Windows Branch-Cleaner 的分類原則：

| 分類 | 規則 |
|---|---|
| 保留 | 預設分支、GitHub 保護分支、已封存／停用 Repo、原保留名稱、upstream／upstream-track、私有索引分支、當前中央設定（含暫停項目）的同步目標 |
| PR 使用中 | 開啟中的 PR 使用同 Repo 分支作為來源或目標 |
| 人工審查 | 無符合的已合併 PR、SHA 不同或存在未合併 PR（含已關閉） |
| 清理候選 | 同 Repo、同分支、完全相同 head SHA 的已合併 PR，且所有相關 PR 均已合併滿七天、未命中保留條件 |

fork 的跨 Repo PR 關聯不一定完整呈現於本 Repo 的 API，故不自動刪除 fork 分支。正在執行 Actions 的分支保留。刪除前重新檢查 Repo、分支、SHA、PR 及 Run；使用精確 Git ref SHA lease，禁止無條件 REST 刪除。Git lease 只原子保護 ref SHA，不能原子鎖定 PR 狀態。刪除後讀回確認。

## Actions 執行紀錄

以每個 Repo 的 `workflow_id` 分組，而非每個 Repo 只留一筆。清理須同時符合建立及最後更新時間均滿七天、已完成、未命中保留規則。以下保留：

- 每個 Workflow 最新一次與最近成功一次；沒有成功紀錄的 Workflow 全部保留。
- 未完成 Run、發布用途 Run、重要驗證紀錄及既有未失效 Artifact 所屬 Run。
- 已封存／停用 Repo 不清理。

已知重要驗證 Run ID 由私有 Repo 的 `.github/maintenance-keep.json` 管理，使用 schema 1、scope organization、owner、keepRunIds。沿用本機工具既有清單，並補入其最新版驗證收據。中央從組織私有 Repo 查找唯一有效清單；缺漏或不一致時不執行清理。不得將私有 Repo 身分或 Run ID 寫入公開控制中心。

刪除前重新盤點該 Workflow、Artifact 及 Run 的 ID、狀態、結論、SHA、attempt、更新時間，再讀回確認。GitHub Actions API 無條件式原子 DELETE，仍有檢查至刪除之間的競爭窗口。全組織盤點完整成功才開始寫入；寫入失敗即停止後續清理並回報合計，不宣稱未刪除已成功處理的資源。

## 所有 CI 不保存 Artifact

所有組織 CI 不上傳 GitHub Actions Artifact，也不以下載 CI Artifact 作為跨 Job 傳遞。編譯／測試輸出留在 Runner 暫存工作區，正式版本使用原有 Repo、Release 資產或正式交付途徑。GitHub Release 資產不是 Actions Artifact，不因此撤除；需要 Artifact 的 Pages 部署不能視為不保存 Artifact 的 CI，未啟用 Pages 的專案保留文件建置驗證而不進行部署。既有 Artifact 不另行大量刪除，仍依原到期及 Run 保留政策處理。

中央提供唯讀稽核目前預設分支的 Workflow 及本地 Action 設定，檢查標準 Artifact 上傳／下載及 GitHub Pages Artifact 部署引用；不把舊歷史分支、第三方 Action 的內部行為或動態產生的程式視為已完整驗證。

## 公開控制中心的資料界線與驗證

[唯讀盤點](../.github/workflows/maintenance-audit.yml)仍可手動執行，僅分類，不刪除。[清理資格驗證](../.github/workflows/weekly-cleanup-qualification.yml)預設只盤點七天候選及進行離線測試。公開日誌只提供合計，不列出私有名稱、SHA、PR／Run ID、私有報表或憑證。

- [35 項回歸測試](https://github.com/AIDevRepos/DevOps-Center/actions/runs/46713005325)通過。
- [首次七天規則真實唯讀盤點](https://github.com/AIDevRepos/DevOps-Center/actions/runs/46713005363)：22 個 Repo、30 個重要 Run 保留識別碼、41 個分支候選、0 個 Actions Run 候選，未執行遠端刪除。

自動清理已接入每週同步成功後的 Job，首次實際遠端刪除結果仍須以定期 Run 終態為準。本機手動工具 v0.3.2 維持手動清理，不強制七天期限。
