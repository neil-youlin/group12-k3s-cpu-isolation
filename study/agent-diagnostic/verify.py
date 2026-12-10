"""Independent host verifier. SQLite reconciles trusted fixture bytes without model code."""
import csv
import json
from pathlib import Path
import sqlite3

HERE = Path(__file__).resolve().parent
DESKS = ("west", "east", "north")
ACTIONS = ("read_dispatch", "read_west_receipts", "read_east_receipts", "read_north_receipts", "finish")

def object_only(text):
    def unique(items):
        if len(items) != len(dict(items)):
            raise ValueError("duplicate JSON field")
        return dict(items)
    obj = json.loads(text, object_pairs_hook=unique)
    if type(obj) is not dict:
        raise ValueError("expected a JSON object")
    return obj

def action(text):
    obj = object_only(text)
    if set(obj) != {"action"} or obj["action"] not in ACTIONS:
        raise ValueError("invalid action")
    return obj["action"]

def truth(variant):
    folder = HERE / "fixtures" / variant
    with (folder/"dispatch.csv").open(newline="") as stream:
        dispatch = list(csv.DictReader(stream))
    receipts = {desk: json.loads((folder/f"{desk}.json").read_text()) for desk in DESKS}
    db = sqlite3.connect(":memory:")
    try:
        db.executescript("CREATE TABLE orders(id TEXT, desk TEXT, ref TEXT, expected INTEGER);"
                         "CREATE TABLE receipts(desk TEXT, ref TEXT, units INTEGER);")
        db.executemany("INSERT INTO orders VALUES(?,?,?,?)",
                       [(r["order_id"],r["desk"],r["receipt_ref"],r["expected_units"]) for r in dispatch])
        db.executemany("INSERT INTO receipts VALUES(?,?,?)",
                       [(d,r["receipt_ref"],r["units"]) for d,rows in receipts.items() for r in rows])
        output = {}
        for oid,desk,ref,expected,received in db.execute(
            "SELECT id,o.desk,o.ref,expected,SUM(units) FROM orders o JOIN receipts r "
            "ON o.desk=r.desk AND o.ref=r.ref GROUP BY id,o.desk,o.ref,expected"):
            diff = received-expected
            output[oid] = dict(order_id=oid,desk=desk,receipt_ref=ref,expected_units=expected,
                               received_units=received,variance_units=diff,
                               status="SHORT" if diff<0 else "OVER" if diff>0 else "MATCH")
        tools = {"read_dispatch":[{**r,"expected_units":int(r["expected_units"])} for r in dispatch],
                 **{f"read_{d}_receipts":[{"receipt_ref":ref,"received_units":units} for ref,units in
                     db.execute("SELECT ref,SUM(units) FROM receipts WHERE desk=? GROUP BY ref ORDER BY MIN(rowid)",(d,))]
                    for d in DESKS}}
        return output, tools
    finally:
        db.close()

def check(row):
    golds, tools = truth(row["variant"])
    gold = golds[row["order"]]
    decisions, result, failure = [], None, None
    observed = []
    try:
        for call in row["calls"]:
            choice = call["response"]["choices"][0]
            if choice["finish_reason"] != "stop":
                raise ValueError("incomplete generation")
            if call["kind"] == "decision":
                decisions.append(action(choice["message"]["content"]))
            else:
                result = object_only(choice["message"]["content"])
            observed.append(call["payload"]["messages"])
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        failure = str(exc)
    target = f"read_{gold['desk']}_receipts"
    executed = [t["name"] for t in row["tools"]]
    # Evidence for a dependent choice: dispatcher returned before matching desk selection.
    dependent = "read_dispatch" in executed and target in executed[executed.index("read_dispatch")+1:]
    tool_integrity = (len(row["tools"])>0 and all(t.get("value",{}).get("rows")==tools.get(t["name"])
                       for t in row["tools"]))
    transcript_ok = True
    history = []
    for call in row["calls"]:
        query = call["payload"]["messages"][-1]["content"]
        expected_prompt = row["question"] + "".join(history)
        if call["kind"]=="decision":
            used = [t["name"] for t in row["tools"][:len(history)]]
            expected_prompt += "\nCOMPLETED: "+json.dumps(used,separators=(",",":"))+"\nNext action?"
        if query != expected_prompt:
            transcript_ok = False
        if call["kind"]=="decision" and len(history)<len(row["tools"]):
            tool = row["tools"][len(history)]
            try:
                chosen = action(call["response"]["choices"][0]["message"]["content"])
            except (KeyError, ValueError, IndexError, TypeError):
                break
            if chosen==tool["name"] and "value" in tool:
                history.append("\nObserved "+chosen+" = "+json.dumps(tool["value"]["rows"],separators=(",",":")))
    exact = (type(result) is dict and set(result)==set(gold) and
             all(type(result[k]) is type(v) and result[k]==v for k,v in gold.items()))
    dispatch_ok = decisions==executed+["finish"]
    causal_order = len(row["tools"])>=2 and all(t.get("end_ns",0)<=c["start_ns"]
                   for t,c in zip(row["tools"],row["calls"][1:]))
    passed = bool(exact and dependent and dispatch_ok and tool_integrity and transcript_ok and causal_order
                  and not failure and not row.get("error"))
    return dict(pass_all=passed,answer_exact=exact,dependent_sequence=dependent,model_execution_match=dispatch_ok,
                fixed_tool_data=tool_integrity,prior_results_in_next_prompt=transcript_ok,
                ordered_times=causal_order,decisions=decisions,expected=gold,returned=result,parse_error=failure)
