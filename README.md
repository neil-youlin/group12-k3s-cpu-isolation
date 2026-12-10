# 第 12 組｜K3s 上的 CPU 隔離與 Agent 延遲

我們在一台 3 vCPU 的 K3s 虛擬機上，讓訂單對帳 Agent 的 SQL 工具與三個 SHA-256 背景 worker 共用 CPU。模型 Qwen2.5-3B 在虛擬機外的 RTX 2060 上推論。我們同時量前景多久交出正確答案，以及背景做完多少工作。

**把背景限為半核後，正確答案的中位等待時間從 7.50 秒降到 6.00 秒，背景吞吐也從每秒 1,237.5 塊降到 209.4 塊。** 這是相同前景 request 下的 C、D 比較，兩組都答對 20/24 題。結果限於這台主機與這批合成訂單。[配對結果與限制](study/cpu-isolation/RESULTS.md)

## 四組固定配置

| 組別 | 前景 CPU request | 背景 CPU request／limit | 收貨 SQL（秒） | 到正確答案（秒） | 背景吞吐（塊／秒） |
|---|---:|---|---:|---:|---:|
| A｜前景獨跑 | 250m | 無背景 | 0.70 | 5.11 | — |
| B｜加入背景 | 250m | 250m／無上限 | 1.43 | 7.52 | 1,253.7 |
| C｜提高前景 request | 1000m | 250m／無上限 | 1.49 | 7.50 | 1,237.5 |
| D｜限制背景 | 1000m | 250m／500m | 0.89 | 6.00 | 209.4 |

四組前景均無 CPU limit。每組的 SQL 欄取全部 24 題的中位數，正確答案欄取通過驗證的 20 題。背景欄取八個 43 秒觀測窗的中位數，每塊是 4 MiB 通過雜湊核對的資料。[分組計畫](study/cpu-isolation/formal-20261202/plan.json#L116-L137) · [原始統計表](study/cpu-isolation/derived/summary.json)

## 程式與證據

`study/cpu-isolation/` 收錄主實驗程式，`formal-20261202/` 是逐次紀錄，`derived/` 是對應統計。Agent 與驗證器位於 `study/agent-diagnostic/`，補測的分析、觀測與統計分別位於 `followup/analysis/`、`raw/`、`tables/`。

| 想看哪個問題 | 對應檔案 |
|---|---|
| Agent 怎麼依派貨清單選收貨工具？ | [模型決策與兩次工具呼叫](study/agent-diagnostic/run.py#L55-L88) · [三個 SQLite 分片的查詢](study/cpu-isolation/foreground.py#L17-L55) |
| 四組設定如何進入 Pod？ | [前、背景的資源設定](study/cpu-isolation/lab.py#L78-L118) · [背景如何計數](study/cpu-isolation/background.py#L25-L44) |
| 一題如何判定答對？半核是否生效？ | [D 組 PO-104 的模型答案與真值](study/cpu-isolation/formal-20261202/ledger-01-D/PO-104.json#L547-L578) · [同一輪的核心配額讀值](study/cpu-isolation/formal-20261202/ledger-01-D/trial.json#L74-L82) |
| 哪些題目變快，代價多少？ | [逐題配對差](study/cpu-isolation/derived/paired.csv) · [每個觀測窗的背景計數](study/cpu-isolation/derived/trials.csv) · [四組比較圖](study/cpu-isolation/derived/main.png) |
| SMT、輕工具與動態配額的證據在哪裡？ | [補充實驗與簡報頁次](followup/README.md) |
| 如何用保存的紀錄重算？ | [離線核對與實驗室條件](REPRODUCE.md) |
