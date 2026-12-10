# 工具大小、vCPU 放置與動態配額

我們在固定 A–D 比較後，分別改動工具大小、vCPU 的宿主核心位置與配額控制方式。各輪的工具 Pod 狀態、重複單位與控制範圍如下。[主實驗](../study/cpu-isolation/RESULTS.md)

<a id="request"></a>

## 提高前景 request｜簡報第 9 頁

原 A–D 資料中，B 到 C 的收貨工具多用了 0.282 CPU 秒，牆鐘時間增加 0.096 秒，均為 24 對的中位差。後來的 24 對未綁核模型測試中，程序 CPU 增加 238 ms，SQL 只差 +3 ms，整台 guest 的 steal 差中位數為 0 tick。這兩輪各自支持「更多 CPU 時間沒有帶來穩定的查詢加速」。[原 24 對](tool-size/paired_summary.csv) · [後續模型實驗](tables/exp1-normal-bc-summary.json) · [無模型控制](tables/b-c-no-model-summary.json)

<a id="topology"></a>

## vCPU 放置｜簡報第 10 頁

我們對照兩種 guest CPU 拓撲與兩種宿主放置方式。每格獨立開機兩次，每次各跑六對固定查詢。三個 vCPU 分居三個實體核時，加入背景的 SQL 延遲代價為 0.69–0.84 秒；其中兩個 vCPU 共用同一實體核的 SMT 同胞時，代價為 1.01–1.24 秒。範圍取各次開機的 B − A 配對中位數。提高 request 的 C − B 差值在各次開機間方向不一。[八次開機的結果](tables/exp1-exp3-pinned-summary.json#L22-L101) · [綁核讀回範例](raw/exp3-cell-sp-boot-1/pin-start.json) · [分析方法](analysis/analyse-pinned-topologies.py)

<a id="tools"></a>

## 輕工具與控制路徑｜簡報第 11 頁

四種 SQL 大小在無上限背景下，工具內耗時為前景獨跑的 1.95–2.54 倍，每個大小與組別各做四次固定呼叫。另一輪以真模型執行輕量 JSON 與中等 SQL，兩種工作各有 A–D 四組，每組 24 題。輕量工作 A、B 共同答對的 20 對中，每題兩次 exec 的**合計**往返時間增加 0.591 秒，整題增加 0.505 秒，到 Pod Ready 的時間反而縮短 0.132 秒。此處的 0.591 秒以一題為單位。[各大小的探針](tool-size/probe_medians.csv) · [192 次模型請求](tool-size/request_stages.csv) · [共同正確配對](tool-size/paired_correct_A_B.csv)

同一次補測也掃過不同背景限額。從 500m 放寬到 1000m 時，背景從每秒 202 塊增至 419 塊，工具則從 0.937 秒增至 1.092 秒，各設定四次。較早的輕工具對照每組只有六題，另存於生命週期表。[限額掃描](tool-size/medians.csv) · [早期六題對照](tool-size/light_lifecycle.csv)

<a id="quota"></a>

## 控制命令到實際降速｜簡報第 12 頁

在雙 VM 實驗中，我們以四種方法各切換 30 次，從下令起算時間。表中「降速起點」是讀回後，首段連續三個 100 ms 視窗均低於門檻的起點。看到第三窗結束才取得持續降速的確認。

| 控制範圍 | 命令回覆中位數 | 降速起點中位數 | 確認可用中位數 |
|---|---:|---:|---:|
| L1｜Kubernetes 容器 resize | 304.2 ms | 533.3 ms | 833.3 ms |
| L2｜guest 內的容器 cgroup | 180.9 ms | 397.5 ms | 697.5 ms |
| L3｜host 上整台背景 QEMU 的 cgroup | 6.4 ms | 26.5 ms | 326.5 ms |

L1、L2 讀取 vCPU 執行量，L3 讀取整台 QEMU 的 cgroup。第四個控制 L4 暫停整台背景 VM，使服務也停下。[逐次量測](tables/exp2-actuator-rows.csv) · [三個時間點的計算](analysis/analyse-actuation.py#L19-L34) · [四組統計](tables/exp2-actuator-summary.json)

<a id="dynamic"></a>

## 固定與動態限額｜簡報第 13 頁

雙 VM 的工具 Pod 預先就緒。三種策略各跑 24 題、各答對 20 題。以固定 500m 為基準，Kubernetes 動態配額的共同正確配對慢 3.469 秒；host 動態配額慢 0.092 秒，同時背景吞吐為固定組的 1.52 倍。L3 限制整個背景 VM；固定與 L1 限制背景容器。背景吞吐包含答案完成後的剩餘觀測時間，這組比較涵蓋控制時間和控制範圍兩種差異。[72 次模型實驗](tables/exp2-dynamic-summary.json#L15-L62) · [配對輸入](tables/exp2-dynamic-rows.csv) · [雙 VM 固定查詢基準](tables/exp2-dual-vm-ab-formal.csv)

較早的單 VM 原地 resize 另有六對模型任務，五對共同答對。相對固定 500m，動態配額多花 1.93 秒；固定 18 秒窗內的背景吞吐增加 77.2%。[早期六對結果](../study/cpu-resize/derived/paired.csv) · [當次驗證](../study/cpu-resize/derived/summary.json)
