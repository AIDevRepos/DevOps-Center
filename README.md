# DevOps-Center

AIDevRepos 組織級 DevOps 自動化與控制中心。

## 職責

- 上游來源同步（包含外部 Git 服務）。
- 私有 CI Runner 路由、額度觀察及配置失敗復原。
- 新專案 CI 導入。
- 組織維護（Branch-Cleaner）：每週上游同步成功後清理滿七天且符合保留條件的分支及 Actions 紀錄；另提供唯讀盤點。

中央控制工作獨立於本公開 Repo 的標準 GitHub-hosted Runner 執行。內部 VM 只供原有私有 Repo 使用；各專案仍自行負責編譯、測試與發布。共用 Workflow 被私有 Repo 呼叫時，仍屬私有 Repo 的執行與計費範圍。

## 維運原則

本中心負責獨立上游排程、Runner 額度控制、共用 Watchdog 實作與 CI 導入。舊定期寫入入口已改為相容轉送，禁止同一目標分支同時存在兩套定期寫入者。

私有 Repo 名稱、上游對照、內部 Runner 身分、憑證及詳細私有日誌不得提交到公開 Repo 或輸出至公開 Actions 日誌及 Artifact。使用限定授權的憑證與非公開設定來源；不得在外部 fork PR 中執行帶憑證或私有來源的工作。不自動購買額度或變更計費設定。

**所有 CI 不保存 GitHub Actions Artifact。** 編譯、測試及檢查在 Runner 暫存工作區完成，不上傳或依賴 CI Artifact。需要交付的正式版本仍由 Repo 或既有 Release 資產發布，與 Actions Artifact 分開。

本中心的說明文件與維運規範以繁體中文撰寫；程式識別字、API 欄位及必要技術名稱保留原名。

- [部署及維運說明](docs/DEPLOYMENT.md)
- [組織維護與清理規則](docs/MAINTENANCE.md)
