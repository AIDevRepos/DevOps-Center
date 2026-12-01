# 組織維護與清理規則

## Branch-Cleaner 登錄

原有 Windows 互動式 GitHub Actions and Branch Cleaner（v0.3.1，261024-05）同時處理兩類資源：Actions 執行紀錄及 Git 分支。既有桌面工具保持原樣；DevOps-Center 新增不依賴 Windows Console 的唯讀盤點，沿用原有分類原則，並補上中央同步所需的保留範圍。

執行入口：[組織維護盤點（唯讀）](../.github/workflows/maintenance-audit.yml)。使用現有 `CI_ROUTER_TOKEN` 與 `UPSTREAM_CONFIG_JSON`，可選 `branches`、`runs` 或 `all`。目前只有手動執行及盤點程式變更後的驗證，沒有清理排程，也沒有 DELETE、取消或重新執行的程式路徑。

## 分支分類

| 分類 | 規則 |
|---|---|
| KEEP | GitHub 保護分支、預設分支、已封存／停用 Repo、原保留名稱、upstream／upstream-track、中央核准清單（含暫停項目）的目標分支 |
| OPEN | 任何開啟中的 PR 將此分支作為同 Repo 來源或目標 |
| REVIEW | 無完全符合的已合併 PR，分支 SHA 不同，或存在未合併 PR（含已關閉） |
| ELIGIBLE | 同 Repo、同分支、完全相同 SHA 的已合併 PR，且未命中上述保留條件 |

ELIGIBLE 僅表示符合原工具候選條件，不代表已核准刪除。既有工具會在刪除前重新驗證 SHA、Repo 狀態及 PR 關聯；中央版若未來接管實際清理，應保留這些檢查，並處理檢查與刪除之間的競爭條件（例如採 Git ref 的 SHA lease）。需另行確認個別長期維護分支及合併目標的保存需求；不能只靠分支名稱猜測。

## Actions 執行紀錄

原工具可清除所有完成 Run、每個 Repo 只留最新 Run、每個 Repo 只留最近成功 Run，或刪除失敗／取消等 Run。這些操作可能同時刪掉其他 Workflow 的成功證據、日誌及附屬 Artifact，尤其新中心有多種獨立工作。

本次盤點以 `workflow_id` 在每個 Repo 內分組，而不是整個 Repo 只留一筆。所有未完成 Run、每個 Workflow 最新 Run 及最近成功 Run 分別列入保留；若該 Workflow 沒有成功紀錄，全部保留供除錯。其餘已完成 Run 只列為 REVIEW，未指定保留天數，不代表允許刪除。

建議日後確認保存週期與重要驗證／發布 Run 的永久或指定期限保留清單；實際刪除前重新查詢 Run 狀態與身分，不以舊快取直接刪除。Actions、Artifact 及分支分開處理，不自動清理有驗證引用的 Run。

## 公開控制中心的資料界線

盤點涵蓋 PAT 可見的組織 Repo，逐頁讀取分支、PR 或 Run；讀取不完整、重複資料或回傳總數不一致時，整體標記失敗，不輸出可能誤導的部分統計。公開日誌只提供分類合計，不列出私有名稱、SHA、PR／Run ID 或憑證。需要逐項明細時，仍使用原有私有／本機互動式工具；不把私有清理報表發布到公開 Repo。

**目前狀態：已登錄並提供唯讀盤點，實際刪除尚未接管。** 不更動原工具、不啟用定期刪除，也不變更現行同步、路由或 CI 導入排程。
