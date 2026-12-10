# 由保存的觀測重算

我們用 Python 3.11 以上的標準函式庫讀回模型回覆、工具輸出、Pod 事件與 cgroup 計數。從專案根目錄執行即可核對保存的統計表。重算只使用本機檔案，輸出寫入暫存目錄。

```sh
python3 -B reproduce.py
```

主實驗包含 96 次重 SQL 請求，以及同一輪另外保存的 24 次輕工具對照。[分析程式](study/cpu-isolation/analyse.py)會重驗每筆答案及工具順序，再產生逐題、逐窗、配對與驗證檔。單 VM resize 與後續的模型／無模型 B–C、綁核、雙 VM 控制時間和動態模型，各使用該輪的分析程式。50 ms 敏感度表以控制方式與區塊編號核對，檔案列舉的先後可因檔案系統而異。[核對入口](reproduce.py)

若只讀一張訂單，以下指令從第一個區塊重驗 PO-104，印出 A–D 的 SQL、到正確答案的時間與實際背景配額。

```sh
python3 -B study/cpu-isolation/inspect_demo.py study/cpu-isolation/formal-20261202
```

## 原實驗的執行條件

KVM guest 配有 3 vCPU、4,608 MiB 記憶體，使用 K3s v1.35.0+k3s1、cgroup v2 與 Agent Sandbox v1.0.3。主機的 RTX 2060 以 llama.cpp 執行 Qwen2.5-3B-Instruct Q4_K_M。前景、背景兩種 Pod 只在 guest 上做 CPU 工作。[VM 啟動設定](study/vm-start.sh) · [K3s 與 controller 版本](study/cpu-isolation/formal-20261202/sandbox.json) · [推論設定](study/cpu-isolation/formal-20261202/environment.json)

原實驗室入口是 [run_lab.py](study/cpu-isolation/run_lab.py)。重跑叢集需另備 KVM、離線 VM／K3s 映像、controller 與 Python OCI、llama.cpp 與 GGUF。啟動器從 `GROUP12_VM_CACHE` 取 VM 資產的絕對路徑，以 `study/active-llm-run` 指定模型快取，並檢查已備妥的 controller 映像。合成 SQLite 分片可由[產生器](study/cpu-isolation/dataset.py)重建，SQLite 版本會影響資料庫檔案的位元組，這次以較新版本重建後，總列數與六組查詢的單據加總均相符。原始列數與雜湊見[實驗清單](study/cpu-isolation/original-dataset-manifest.json)。

## 資料版本

固定 A–D 的程式與逐題資料來自 12 月 2 日的 CPU isolation 實驗，12 月 7 日整理的原始碼包也包含同批量測與單 VM resize。後續的工具大小表與雙 VM／拓撲量測採用 12 月 8–9 日的補測交接。工具大小掃描在這份交接中保留的是彙整表；完整模型的逐題階段資料另列在[工具大小資料夾](followup/tool-size/)。

這份副本以一致代號保留 Pod、容器及程序的關聯，省略主機識別、暫存路徑與程序清單。時間、查詢結果、CPU 計數、模型判定與組別保留原讀值。主實驗的七支量測程式由[原計畫中的 SHA-256](study/cpu-isolation/formal-20261202/plan.json)逐一核對。
