# 部署及維運說明

現況：獨立公開控制中心已正式啟用。產品程式及其 CI 仍由各專案自行維護。

## 控制中心職責

| Workflow | 觸發方式（台灣時間） | 執行環境 |
|---|---|---|
| upstream-sync | 每週日 17:00（同步成功後接續清理）、17:10 後既有中央 Runner control 完成事件之補跑、每月 1 日 09:17（僅同步）、手動（僅同步） | 公開標準 Linux Runner |
| runner-control | 每小時第 7、22、37、52 分鐘；手動 | 公開標準 Linux Runner |
| org-ci-onboarding | 每日 10:37、手動、程式變更時 dry run | 公開標準 Linux Runner |
| qualification | scripts/tests/qualification 的 main push、手動 | 公開標準 Linux Runner，離線測試 |
| runner-router | 僅私有呼叫端使用的共用 Workflow | 私有呼叫端選定的 Windows Runner |
| org-runner-watchdog | 僅私有呼叫端使用的共用 Workflow | 原有私有 VM 復原工作 |
| request-upstream-sync | 僅私有呼叫端使用的共用 Workflow | 轉送請求至獨立公開控制中心 |
| maintenance-audit | 手動、盤點程式變更時驗證 | 公開標準 Linux Runner，僅唯讀 |
| weekly-cleanup-qualification | 手動、清理／CI Artifact 稽核程式變更時驗證 | 公開標準 Linux Runner，僅唯讀 |

公開 Repo 不取得內部 VM 使用權。共用 Router 及 Watchdog 在私有呼叫端執行，不會讓私有編譯因此免費。即使私有 Hosted 工作無法配置 Runner，中央控制器仍能獨立觀察額度。詳細計費與來源重用建議仍保留於私有 Repo。

## 非公開設定與憑證

沿用現有組織級 fine-grained PAT，透過 `CI_ROUTER_TOKEN` 使用。此憑證具廣泛權限，應限制控制中心預設分支寫入者，禁止不受信任 PR 執行帶憑證工作。私有清單及內部身分不提交公開 Repo；公開日誌或 Artifact 不得包含憑證、私有檔名、私有 Commit ID 或 Repo 名稱。

| Secret | 用途 |
|---|---|
| CI_ROUTER_TOKEN | 現有組織 PAT |
| UPSTREAM_CONFIG_JSON | 舊登錄首次遷移來源；索引 ready 後不再作正式清單 |
| ROUTE_CONFIG_JSON | 私有 Runner 身分及保守額度門檻 |

`UPSTREAM_CONFIG_JSON` 的舊清單格式（僅供已有登錄首次遷移參考，虛構範例）：

```json
{"schema":1,"owner":"example-org","repositories":[{"repository":"example-org/private-project","upstream":"example-source/project","provider":"gitee","upstreamBranch":"main","targetBranch":"upstream","mode":"fast-forward-track","frequency":"monthly"}]}
```

保留 `source-patch`、`sanitized-track`、`snapshot-track` 三種既有模式；暫停中的 `source-mirror` 不自動啟用。`fast-forward-track` 先比較遠端 SHA，拒絕分歧歷史及來源 Workflow 歷史，並讀回目標驗證。只有核准的 main 目標可採 source-patch；其他模式不合併產品分支。已設定下游事件的專案，僅在確認 sanitized-track 結果後發送，dry run 不發送；交接失敗不回滾已驗證來源，產品整合及測試由接收端負責。

手動同步可選 all／weekly／monthly 或指定非公開清單序號；私有轉送端使用不直接顯示名稱的 hash 選擇器。手動預設為正式同步，取消 apply 即 dry run。接受 dispatch 不等於工作已完成。一般 push 不觸發正式同步；只有中央同步 workflow／週期閘門修復的 main push 才能在每週補跑窗口內接續缺漏週期。定期、補跑與手動寫入使用同一 concurrency group。

Runner 設定（虛構範例）：

```json
{"runnerName":"example-runner","safetyReserveUsd":1,"expectedWindowsMinutes":30}
```

控制器讀取 UTC 當月計費及 VM 狀態。若估算額度偏低且已識別的 VM 在線或暫時離線，將既有私有範圍 `CI_ROUTER_BOOTSTRAP` 設為 self-hosted；離線時相容工作等待該 VM 恢復，避免再消耗 Hosted 額度。估算足夠時設為 github-hosted；未知額度或未知／未找到 VM 的低額度狀態保持原路由，不改預算、付款或 Runner Group。此為保守試算，不是 GitHub 核定餘額或必然可配置 Hosted 的保證；UTC 新月份使用新月份資料判斷。控制器程式變更推至 main 時，先執行觀察器與選路純政策測試，再依實際資料自動套用；手動 verify-write 仍只驗原值。私有呼叫端在 runs-on 配置前使用該變數。私有 push／PR 完整重跑（attempt > 1）直接選 VM，不依正常組織路由。

Watchdog 對已成功的產品工作保留其有效結果；只有真正未配置且無成功 product job 的安全情況才會完整重跑。已完成的混合狀態（所有失敗皆無 runner/steps、至少一個產品工作已成功、原始來源仍有效）不取消、不重跑，僅由已存在的私有 VM watchdog 以既有 router token 向中央 runner-control 的固定 automatic dispatch 請求重新觀察，中央仍自行驗證額度與 VM 才更新；不傳私有 run 資料、不直接改變組織變數、不追加權限。實際產品失敗、來源漂移或重試 attempt > 1 不派送。若 token 不可用／dispatch 被拒絕明確留失敗收據，不改用寬鬆路徑。\n\n純彙總／驗收收據 job 可選擇新 Router output `receipt_runner_json`，固定既有私有 Windows VM（離線時等待）；產品編譯、動態測試及容器環境仍使用原 `runner_json` 或明確必要平台。現有 caller 須按個別 Workflow 逐一採用，不能把彙總輸出當作產品環境替代，也不為採用而重新跑成功的既有產品測試。\n\nWatchdog 區分已完成的配置前失敗與至少 30 分鐘的未配置佇列；保留來源新鮮度檢查、單次重試及取消確認，不將真正產品／測試失敗視為配置失敗。排隊不是額度耗盡證據。CI 導入維持建立待審 PR，不自動合併；公開日誌只輸出彙總。實際額度耗盡造成的長時間佇列尚無此次遷移的實例驗證。

### 定期觸發缺漏補救（2026-12-27）

週日 17:00 既有正式 cron 保留，不另建 cron。若本週尚無來源成功收據，自 17:10 至 48 小時內，既有中央 Runner control 的 `schedule` 完成事件可補跑；只接受同中央repo、main、固定 workflow ID 的事件，絕不 checkout 前一個觸發 workflow 提供的分支。另有同步規則修復的精確 main push 作本週補救；普通程式 push 不觸發。補跑是正式 **weekly apply**，與原自動週同步同一 concurrency group 和同一來源／下游／清理流程。使用僅 actions:read 的 GitHub token 核本週同一控制器實際 source step receipts，成功一次即跳過後來的原排程或補跑，來源失敗最多兩次實際嘗試；下游紅燈不能令已成功來源重複。手動及每月同步保持原行為，不算自動週期。查詢錯誤 fail closed；工作記錄要區分 schedule／watchdog／repair、source、downstream、cleanup。

組織清理依 2026-12-02 核准的每週七天政策，接在每週日同步成功後的同一 Workflow 內執行，不另設排程。每月及手動同步不觸發刪除；同步失敗時本次跳過清理。詳細保留及清理規則見[組織維護與清理規則](MAINTENANCE.md)。

所有 CI 禁止保存 Actions Artifact，包括以 Artifact 上傳或下載作為跨 Job 傳遞。建置、測試及驗證使用暫存工作區；正式版本可沿用 Repo、正式 Release 資產及原有交付途徑。不得以 CI Artifact 代替正式交付。既有 Artifact 不因規範變更而額外批次刪除；到期後依原有七天清理及保留條件處理其 Run。

## AI／Connector CI 操作規範（2026-12-09）

適用 AIDevRepos 全部新建、既有、Fork 及非 DEVPRJ 專案。中央 CI 及上游同步以本控制中心為現行權威；各產品保留自己的 CI。

- 正常開發使用既有 Push／PR CI，依實際變更及授權提交原始碼、Workflow、查詢 Run／Job／Logs，或對符合既有重跑條件的 Run 使用提供者支援的重跑操作。不要為普通開發另加觸發器、空提交、排程或每案探測。
- 主動同步或 Dispatch 只使用正式已授權的觸發入口及當次工具確實提供的操作；沒有相應工具時，明確提供既有手動入口或使用者可執行的正式命令。不得使用臨時高權限 Workflow 或其他替代路徑繞過安全攔截；不修改既有中央架構以規避工具限制。
- 缺少 Dispatch 工具、GitHub API 拒絕、Runner／CI 失敗、安全攔截分開回報。單次攔截不代表 GitHub 封鎖、永久限制或一般 Push CI 失效；不推測未公開的原因。停止遭安全攔截的操作，繼續其他獲授權且未受影響的開發；不重送或改寫同一被攔截操作以規避檢查。
- 只有出現具體能力疑點且有實際需要時，才在隔離測試分支做無憑證、無跨 Repo 寫入、無 Artifact 的普通 CI smoke test。依實際 Commit、Run ID、結論及必要日誌判定；Dispatch 接受不等於同步成功，須核對目標追蹤分支與實際來源版本。
- 一般 CI 維持最小權限、既有 Runner 路由、無 Artifact；不將歷史相容入口誤作現行控制器。不得因本規範批次重寫既有專案 Workflow。

已驗證：2026-12-09 無憑證的獨立分支 Workflow 建立及 Push CI 成功，[Run 48294360843](https://github.com/AIDevRepos/DevOps-Center/actions/runs/48294360843) 與[Run 48294392812](https://github.com/AIDevRepos/DevOps-Center/actions/runs/48294392812) 均輸出 CI_TEST_OK。這僅證明一般 Workflow／Push／日誌能力，未證明主動 Dispatch 或高權限跨 Repo 觸發可用。

## 私有專案自主登錄與中央增量索引

符合資格的新建或既有專案在私有 Repo 的預設分支提交 `.github/upstream-sync.json`，格式為 `{"schema":1,"enabled":true,"sync":{...原單筆同步設定...}}`；由現有每日 Onboarding 發現及驗證，無須逐案修改 Secret。中央索引存於既有私有控制資料專用分支，公開 Repo 不存專案資料。既有 Secret 僅作首次遷移來源及 bootstrap 正式 writer；索引 ready 後，以已驗證索引內的舊契約／暫停清單和各私有專案設定為準，不回退 Secret。首次遷移要求原每筆 active 登錄與實際專案設定完全相符（預設 provider/frequency 正規化），才寫入索引並讀回。原 paused 項目保持暫停，不會因設定檔出現而自動啟用。既有序號保留，新項目追加，刪除後不重用序號。

每天完整分頁取得組織 Repo 清單，限可存取、未封存／停用、非 fork 的私有 Repo；每次只讀設定檔，使用 ETag 304 重用已驗證設定及 Blob SHA，不下載完整 Repo。正式同步僅分頁讀取組織 Repo metadata 以定位私有索引宿主，並只重查已登錄設定及 Repo 身分，不重新逐一掃描全組織設定；刪除設定或 enabled=false 停止同步。未發現的新 Repo 於下一次 Onboarding 納入，手動 key 仍沿用；無法確認設定或索引時停止，不將失權視為可寫入。管理者可用既有 Onboarding 手動正式入口提前登錄，不新增排程。新 source-patch 或 afterSyncEvent 契約需中央先完成資格驗證，現有契約保持原樣；新追蹤模式可直接自主登錄。source-patch 排除專案登錄檔，避免上游變更登錄權限。

確認登錄進度時，Onboarding 的 `apply=False` 只證明盤點與遷移核對結果。既有每日排程或 [Onboarding 手動入口](https://github.com/AIDevRepos/DevOps-Center/actions/workflows/org-ci-onboarding.yml)（關閉 `dry_run`）成功寫入並讀回索引後，才確認 ready 及該專案正式登錄。接著使用[中央上游同步](https://github.com/AIDevRepos/DevOps-Center/actions/workflows/upstream-sync.yml)選定該項目的 slot 或既有匿名 key，先以 `apply=false` 驗證候選，再依既有排程或核准的手動同步核對 Run、目標分支 SHA 與來源版本。公開紀錄僅保留匿名序號和彙總。

來源同步最多三個獨立 process 並行，認證環境及工作區隔離，原來源時間上限調整至 90 分鐘，總 Job 140 分鐘；同一中央 concurrency group 禁止重疊寫入。下游驗收最多四個並行唯讀查詢，使用本次暫存設定及收據，清理／盤點沿用同一索引且保留目標及索引分支。無 Artifact，無新增 PAT／Secret。

## 選擇性正式版本追蹤（selective-release-track）

新增 GitHub 來源專用模式，僅寫入 `upstream-track`，不接收 `upstreamBranch` 或 `afterSyncEvent`。可明確選擇 `stable-tags`（原始官方 Repo 符合固定 major.minor.patch 的 Tag，包含 annotated tag 解參照）或 `github-releases`（另要求正式已發布、非 draft／prerelease 的 GitHub Release）。以固定系列及已核准 baseline Tag／完整 SHA 為下限，選取最高數字 patch，排除 preview、跨系列及降版；基準或已追蹤 Tag 被移動即停止；同一次執行推送前再核對基準、上一版及候選 Tag，GitHub Release 模式亦重查發布狀態。既有追蹤分支的模式／版本系列／基準不可直接改寫，跨系列須另行審查遷移。Tag 模式不宣稱存在 GitHub Releases 頁面。版本選擇不代表產品接受。

專案預設分支 `.github/upstream-sync.json` 自主登錄範例（名稱、版本及 SHA 為虛構值）：

```json
{"schema":1,"enabled":true,"sync":{"repository":"example-org/private-project","upstream":"example-source/project","targetBranch":"upstream-track","mode":"selective-release-track","frequency":"weekly","releasePolicy":{"refType":"stable-tags","tagPrefix":"v","series":"1.0","baselineTag":"v1.0.1","baselineSha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},"selection":{"paths":["src/module/","eng/Version.Details.xml","LICENSE"],"dependencies":[{"id":"runtime","repository":"example-source/runtime","paths":["lib/"],"pin":{"manifestPath":"eng/Version.Details.xml","dependencyNames":["Example.Dependency"],"sourceMapping":null}}]}}}
```

選擇範圍為精確檔案或尾端 `/` 的目錄遞迴，不支援任意 glob；每項均須存在，不接受 symlink、submodule、路徑穿越、Workflow。跨 Repo pin 首版支援 .NET `Version.Details.xml` 類型：明確名稱的 `Dependency/Uri` 與 `Sha` 一致，可另指定 `Source Mapping` 驗證同一 pin；不跟隨該相依 Repo 最新 branch。未支援的其他 manifest 格式不硬套。Git 部分 fetch 只在暫存 bare repo 讀取所選版本與 blob，批次取得選取內容，核對原始 Git blob SHA、SHA256 和大小；不 checkout 或執行來源。每次最多 10,000 檔、單檔 16 MiB、合計 128 MiB，超限停止，不偷偷截斷。

追蹤分支內容為 `sources/primary/原路徑`、`sources/<相依id>/原路徑`、`upstream-selection-state.json`（版本 Tag、commit、選擇範圍摘要、相依 pin、原始路徑、blob SHA、SHA256、大小）。完整 Git diff 提供新增、刪除、修改及相依版本變更；不自動推斷安全性或符號相依閉包。保留歷史，不覆寫非本模式分支；既有狀態與樹不符停止；以舊 tip 作唯一父 commit 並 exact lease 防止競爭覆寫，推送後讀回。Dry Run 產生候選 tree 但不寫入遠端。不改產品分支、不自動啟用候選轉換；來源同步結果及下游驗收依現行流程分列。新增選擇項須先由專案 Owner 確認實際路徑與相依閉包，中央登錄核准後再驗證。清理仍保留中央註冊目標。

## 上游同步及下游 CI 驗收規範（2026-12-14）

- 分開記錄「來源同步／讀回」、「下游派送或 push 觸發」、「產品 CI 終態」及「每週清理」；不得以中央同步綠燈代替產品驗收。
- 對來源直接寫入產品分支的專案，依本次寫入的確切 head SHA、目標 branch、既有 Workflow 與 push 事件追蹤；對 repository_dispatch 下游整合，依本次 tracking SHA、Owner SHA、中央 Run／attempt 與接收端的事件身分追蹤。只核對時間相近或最近一次綠燈不足以證明本次變更。
- 下游結果分為成功、失敗、取消、等待中、未找到／未驗證及不適用；無更新且未觸發下游的情況明列，不宣稱產品 CI 已通過。若已派送但未取得終態，不宣稱整體成功。同步成功但下游失敗時，保留來源追蹤成果，回報產品待修，不強制發布或回滾已驗證的來源。
- 產品 CI 失敗須以真實 Job／Step／Logs 定位，保留既有檢查；格式失敗以相同版本格式化工具處理，不取消格式檢查；來源整合衝突須核對三方差異、保留上游功能與本地客製，通過原有測試及建置後才發布。不得以重新執行、忽略失敗或僅修改規範代替修正。
- 中央清理仍依來源同步成功的既有條件執行，與產品 CI 終態分別記錄；不新增阻擋條件。公開結果只呈現匿名序號及合計，私有明細與 SHA 留在專案 Run；禁止 Artifact。
- 定期同步需記錄預定時間及實際觸發時間；延遲或漏發屬平台排程異常，不等同同步程式失敗。未找到 Run 時應說明查詢範圍，不推定原因。


## 下游 CI 自動追蹤實作

同步 Job 在 Runner 暫存目錄保存本次精確寫入／派送收據，不使用 Artifact、跨 Job 私有輸出或遠端狀態庫。來源直接寫入追蹤既有 CI push 的完整 SHA、branch、Workflow 及實際測試步驟；本地化派送使用接收端 Run 名稱中的完整追蹤 SHA、Owner SHA、來源 SHA、中央 Workflow SHA、Run ID 及 attempt 交叉核對。成功發布、已整合（noop）、被更新取代、失敗、取消與未驗證分別呈現；不把被取代的綠燈當作發布成功。沒有下游契約的追蹤分支列不適用；未更新且沒有派送列無更新。最多查詢 30 分鐘，逾時回報等待或未找到並使驗收步驟非成功，不終止或重跑下游。公開日誌和摘要僅呈現序號與狀態，不包含私有身分。每週清理依來源同步步驟的獨立結論執行，不受下游驗收失敗阻擋；因同一 Runner 無須交換私有資料，清理在驗收結束後接續。原排程及寫入模式不變。

## 正式接管及驗證收據

- PAT 讀取、組織變數原值 PATCH 及讀回通過。
- 19 項 Git 回歸、額度觀察、Watchdog 分類及模擬生命週期、Onboarding 自我測試通過。
- 上游真實 dry run：7 個目標，0 失敗。
- [首次正式同步 46693336398](https://github.com/AIDevRepos/DevOps-Center/actions/runs/46693336398)：7 個目標，3 更新、4 無變更、0 失敗，dry_run=False；下游事件已接受，接收端產品整合 Run 亦已成功。
- [實際自動路由 46694448060](https://github.com/AIDevRepos/DevOps-Center/actions/runs/46694448060)：成功設定 github-hosted，讀回驗證。
- 私有範本 Hosted smoke 及明確 VM 路由、VM 實際執行均通過；私有 Run 明細不列於公開文件。
- [Onboarding 唯讀稽核 46694176710](https://github.com/AIDevRepos/DevOps-Center/actions/runs/46694176710)：22 個 Repo，19 個符合掃描條件，0 錯誤。尚不以此唯讀結果宣稱建立 PR 已驗證。

舊上游及 Onboarding 定期寫入已改成轉送入口；既有私有預設分支的 Router／Watchdog 呼叫已改指新中心，歷史分支仍有相容轉送。原產品 CI 保留自己的建置、封裝及 GUI 測試。詳細計費及來源重用建議維持私有，不把私有程式移至公開 Repo。個別產品未因更換呼叫入口而全部重新建置。
