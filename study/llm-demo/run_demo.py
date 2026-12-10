"""Run the closed-set local agent on the active disposable guest; keep every prediction."""
import argparse
from datetime import datetime, timezone
import csv
import hashlib
import http.client
import json
from pathlib import Path
import socket
from statistics import median
import subprocess
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

from sandbox import BASE, HERE, FIXTURE, TOOL_ARGV, Sandbox, elapsed

ROUTE = """Choose one action for this question. file_sha256 obtains the SHA-256 fingerprint of the synthetic sandbox file. file_bytes obtains the number of bytes in that file. direct means the question can be answered without looking at that file. Select based on the meaning of the question. Output a JSON object with the single key action and your chosen action name."""
FINAL = """Answer the question with just the requested value. If a tool result is supplied, copy its value exactly, including every digit. Do not add labels, Markdown or an explanation."""
ACTIONS = [*TOOL_ARGV, "direct"]
FORMAT = {"type":"json_schema", "json_schema":{"name":"decision", "strict":True,
          "schema":{"type":"object","properties":{"action":{"type":"string","enum":ACTIONS}},
                    "required":["action"],"additionalProperties":False}}}
RUNTIME_SHA = "93cc24f1b2f3824bf829071eb673e36af6e4fdd5e3c27026a7250ba2da27aff5"
MODELS = {
    "1.5b": ("model.gguf","6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"),
    "3b": ("model-3b.gguf","626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d"),
}


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def checked_digest(path, expected):
    with path.open("rb") as f:
        actual = hashlib.file_digest(f, "sha256").hexdigest()
    if actual != expected:
        raise RuntimeError(f"SHA-256 mismatch for {path.name}")
    return actual


def request(sockpath, path, payload=None):
    # Travel through a private AF_UNIX bridge into the model's isolated loopback.
    conn = http.client.HTTPConnection("127.0.0.1", 18321, timeout=45)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(45)
        sock.connect(str(sockpath))
        conn.sock = sock
        try:
            body = json.dumps(payload).encode() if payload is not None else None
            conn.request("POST" if body else "GET", path, body, {"Content-Type":"application/json"})
            response = conn.getresponse()
            data = response.read()
            if response.status != 200:
                raise RuntimeError(f"model HTTP {response.status}: {data[:500]!r}")
            return json.loads(data)
        finally:
            conn.close()


def chat(sock, instruction, question, selection):
    payload = {"model":"group12","temperature":0,"seed":12,"max_tokens":96,"cache_prompt":False,
               "messages":[{"role":"system","content":instruction},{"role":"user","content":question}]}
    if selection:
        payload["response_format"] = FORMAT
    t = time.perf_counter()
    data = request(sock, "/v1/chat/completions", payload)
    ms = elapsed(t)
    choice = data["choices"][0]
    return {"raw":choice["message"]["content"],"finish":choice["finish_reason"],"wall_ms":ms,
            "usage":data.get("usage"),"timings":data.get("timings"),"completion_id":data.get("id")}


def parse_action(raw):
    pairs = json.loads(raw, object_pairs_hook=lambda fields: fields)
    if not isinstance(pairs, list) or len(pairs) != 1 or not isinstance(pairs[0], tuple):
        raise ValueError("expected exactly one action field")
    key, name = pairs[0]
    if key != "action" or name not in ACTIONS:
        raise ValueError("unsupported decision")
    return name


def evaluate(sock, sandbox, case, show=None):
    cid, question, wanted, *direct_gold = case
    gold = (direct_gold[0] if wanted == "direct" else
            str(len(FIXTURE)) if wanted == "file_bytes" else hashlib.sha256(FIXTURE).hexdigest())
    row = {"id":cid,"question":question,"expected_action":wanted,"expected_answer":gold,"start_utc":utc(),
           "selected":None,"answer":None,"sandbox_ms":0,"tool_result":None,"model_ms":0}
    start = time.perf_counter()
    try:
        select = row["selector"] = chat(sock, ROUTE, question, True)
        row["model_ms"] += select["wall_ms"]
        if select["finish"] != "stop":
            raise ValueError("selector did not finish")
        action = row["selected"] = parse_action(select["raw"])
        if show:
            show(f"  模型選擇 {action}")
        if action != "direct":
            value = row["tool_result"] = sandbox.run_tool(action, row, show)
            if show:
                show(f"  固定工具回傳 {value}")
            question += f"\n\nObserved result from {action}:\n{value}"
        final = row["final"] = chat(sock, FINAL, question, False)
        row["model_ms"] += final["wall_ms"]
        row["answer"] = final["raw"].strip()
        if final["finish"] != "stop":
            raise ValueError("answer did not finish")
    except (ValueError, RuntimeError, OSError, http.client.HTTPException, subprocess.TimeoutExpired) as e:
        row["error"] = str(e)
    row["end_to_end_ms"] = elapsed(start)
    row["model_ms"] = round(row["model_ms"], 2)
    row["choice_correct"] = row["selected"] == wanted
    row["answer_correct"] = row["answer"] == gold and "error" not in row
    return row


def gpu_snapshot():
    data = ET.fromstring(subprocess.check_output(["nvidia-smi","-q","-x","-i","0"]))
    gpu = data.find("gpu")
    own = [p.findtext("used_memory") for p in gpu.findall(".//process_info")
           if Path(p.findtext("process_name","")).name == "llama-server"]
    return {"utc":utc(),"driver":data.findtext("driver_version"),"card":gpu.findtext("product_name"),
            "used":gpu.findtext("fb_memory_usage/used"),"total":gpu.findtext("fb_memory_usage/total"),
            "llama_server_process_memory":own}


def stop(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def rollup(rows):
    def stats(group):
        return {"n":len(group),"selection_correct":sum(r["choice_correct"] for r in group),
                "answer_correct":sum(r["answer_correct"] for r in group),
                "both_correct":sum(r["choice_correct"] and r["answer_correct"] for r in group),
                "median_ms":{k:round(median(r[k] for r in group),2)
                             for k in ("end_to_end_ms","model_ms","sandbox_ms")},
                "e2e_range_ms":[min(r["end_to_end_ms"] for r in group),max(r["end_to_end_ms"] for r in group)]}
    return {"all":stats(rows), **{key:stats(group) for key,group in (
        ("by_expected_tool",[r for r in rows if r["expected_action"] != "direct"]),
        ("by_expected_direct",[r for r in rows if r["expected_action"] == "direct"]),
        ("actual_sandbox_call",[r for r in rows if r["tool_result"] is not None]),
        ("actual_direct",[r for r in rows if r["selected"] == "direct"])) if group}}


def run(model, case_ids, stage=False):
    assets = Path((BASE/"active-llm-run").read_text().strip())
    weights_name, sha = MODELS[model]
    archive = assets / "llama-b12919-bin-ubuntu-vulkan-x64.tar.gz"
    runtime, weights = assets/"llama-b12919", assets/weights_name
    cases = json.loads((HERE/"cases.json").read_text())
    warmup_case = cases[0]
    if case_ids:
        index = {case[0]:case for case in cases}
        cases = [index[name] for name in case_ids]
    out = HERE/"results"/(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")+f"-{model}-"+uuid.uuid4().hex[:6])
    out.mkdir()
    print(out, flush=True)
    info = {"start_utc":utc(),"runtime_sha256":checked_digest(archive,RUNTIME_SHA),
            "weights_sha256":checked_digest(weights,sha),"model_size":model,
            "case_ids":[case[0] for case in cases],"gpu_before":gpu_snapshot(),
            "temperature":0,"seed":12,"context":2048,"parallel":1,"cache_prompt":False,"stage":stage}
    save(out/"environment.json", info)
    box = Sandbox()
    rows = []
    try:
        save(out/"sandbox.json",box.prepare())
        with (tempfile.TemporaryDirectory(prefix="g12-model-") as folder,
              (out/"server.log").open("w") as log, (out/"gpu.csv").open("w") as gpu,
              (out/"traces.jsonl").open("x", buffering=1) as traces):
            sock = Path(folder)/"model.sock"
            cmd = ["bash",str(HERE/"serve.sh"),str(runtime),str(weights),folder]
            device = subprocess.check_output([*cmd,"probe"],text=True,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL)
            (out/"device.txt").write_text(device)
            if "Vulkan0: NVIDIA GeForce RTX 2060" not in device:
                raise RuntimeError("RTX 2060 unavailable inside isolated Vulkan runtime")
            gpu.write("timestamp,used_mib,total_mib,utilization_pct\n")
            gpu.flush()
            monitor = subprocess.Popen(["stdbuf","-oL","nvidia-smi","-i","0",
                "--query-gpu=timestamp,memory.used,memory.total,utilization.gpu","--format=csv,noheader,nounits",
                "-lms","100"],stdin=subprocess.DEVNULL,stdout=gpu,env={"TZ":"UTC","PATH":"/usr/bin:/bin"})
            service = None
            try:
                t = time.perf_counter()
                service = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,stdout=log,stderr=log)
                while time.perf_counter()-t < 120:
                    if service.poll() is not None:
                        raise RuntimeError("model stopped before ready; see server.log")
                    try:
                        ready = request(sock,"/health")
                        if ready.get("status") == "ok":
                            break
                    except (OSError, RuntimeError, http.client.HTTPException):
                        pass
                    time.sleep(.15)
                else:
                    raise TimeoutError("model readiness timed out")
                info.update(model_ready_ms=elapsed(t),gpu_ready=gpu_snapshot())
                save(out/"environment.json",info)
                if stage:
                    print("預演一次完整雜湊題，完成後保留同一個模型服務。", flush=True)
                    prime = evaluate(sock,box,warmup_case)
                    save(out/"warmup.json",prime)
                    if prime.get("claim"):
                        box.release(prime["claim"])
                    if not (prime["choice_correct"] and prime["answer_correct"]):
                        raise RuntimeError("warm-up check failed; see warmup.json")
                    print(f"預演完成，耗時 {prime['end_to_end_ms']/1000:.2f} 秒。", flush=True)
                for case in cases:
                    if stage:
                        input(f"\n按 Enter 提出這題：{case[1]}\n")
                    row = evaluate(sock,box,case,show=(lambda line: print(line,flush=True)) if stage else None)
                    traces.write(json.dumps(row,ensure_ascii=False)+"\n")
                    rows.append(row)
                    print(f"{row['id']}  {row['question']}\n"
                          f"  模型選擇 {row['selected']}    工具回傳 {row['tool_result']}    最終答案 {row['answer']}\n"
                          f"  模型 {row['model_ms']} ms    Sandbox {row['sandbox_ms']} ms    "
                          f"端到端 {row['end_to_end_ms']} ms", flush=True)
                    if row.get("claim"):
                        box.release(row["claim"])
                info["gpu_after_cases"] = gpu_snapshot()
            finally:
                stop(service)
                stop(monitor)
                info["gpu_after_model_stop"] = gpu_snapshot()
                if service is not None:
                    info["model_launcher_returncode"] = service.returncode
                save(out/"environment.json",info)
    finally:
        box.close()
    with (out/"gpu.csv").open() as stream:
        samples = list(csv.DictReader(stream))
    summary = rollup(rows)
    summary["gpu_sample_interval_ms"] = 100
    summary["device_vram_sampled_peak_mib"] = max(int(x["used_mib"]) for x in samples)
    summary["gpu_samples"] = len(samples)
    save(out/"summary.json",summary)
    print(json.dumps(summary,indent=2),flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--model",choices=MODELS,default="1.5b")
    p.add_argument("--cases",nargs="+",help="Optional ordered subset of IDs from cases.json")
    p.add_argument("--stage",action="store_true",help="Warm up once, then press Enter for each live question")
    opt = p.parse_args()
    run(opt.model,opt.cases,opt.stage)
