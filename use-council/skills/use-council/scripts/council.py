"""Offline roster and round checks. No prompts, persistence or network calls."""
import argparse
import json
import sys


def roster(kimi):
    seats = {
        "A": ("magpie-codex", "codex/gpt-6.3-astra", "reasoningEffort", "xhigh"),
        "B": ("magpie", "claude-opus-5-6", "effort", "high"),
        "C": ("antigravity", "gemini-4-neon", "thought_level", "xhigh"),
    }
    if kimi:
        seats["D"] = ("pi", "magpie/kimi/k3.1-pro", "thinking", "max")
    return {
        seat: {"providerInstanceId": provider, "model": model, "options": {key: value}}
        for seat, (provider, model, key, value) in seats.items()
    }


def matches_execution(target, executed):
    if executed in (None, "", target["model"]):
        return True
    # Antigravity includes the selected thought level in the execution ID.
    return (target["providerInstanceId"] == "antigravity"
            and target["model"] == "gemini-4-neon"
            and target["options"].get("thought_level") == "xhigh"
            and executed == "gemini-4-neon-xhigh")


def inspect_round(targets, rows, previous=None):
    if not isinstance(rows, dict) or rows.keys() != targets.keys():
        raise ValueError("每个受邀席位都需要一条记录，含缺席席位")
    accepted, excluded, unverified = [], {}, []
    threads = set()
    for seat, target in targets.items():
        row = rows[seat]
        if not isinstance(row, dict):
            raise ValueError("席位记录必须为对象")
        thread, run = row.get("threadId"), row.get("runId")
        if thread:
            if thread in threads:
                raise ValueError("不同席位不能共用线程")
            threads.add(thread)
        status = row.get("status")
        if status in ("failed", "cancelled", "interrupted", "rolled_back", "unavailable",
                      "timeout", "unknown"):
            excluded[seat] = status
        elif status != "completed":
            raise ValueError(f"{seat} 尚未结算或状态无效")
        elif not all(isinstance(i, str) and i.strip() for i in (thread, run)):
            excluded[seat] = "missing_reference"
        elif previous and (thread != previous[seat]["threadId"] or run == previous[seat]["runId"]):
            excluded[seat] = "wrong_round"
        elif any(row.get(key) != target[key] for key in ("providerInstanceId", "model")):
            excluded[seat] = "route_mismatch"
        elif not matches_execution(target, row.get("executedModel")):
            excluded[seat] = "execution_mismatch"
        elif row.get("final") is not True:
            excluded[seat] = "no_verified_reply"
        else:
            accepted.append(seat)
            if not row.get("executedModel"):
                unverified.append(seat)
    return {"accepted": accepted, "excluded": excluded, "requestOnly": unverified}


def check(data, kimi=False):
    if not isinstance(data, dict) or data.keys() - {"first", "material", "ask", "followUp"}:
        raise ValueError("仅支持首轮和一次追问")
    targets = roster(kimi)
    first = inspect_round(targets, data.get("first"))
    result = {"first": first}
    valid = first["accepted"]
    ask = data.get("ask", [])
    if not isinstance(ask, list) or any(s not in valid for s in ask) or len(set(ask)) != len(ask):
        raise ValueError("只可追问相关有效席位，每席一次")
    if len(valid) < 2:
        result["action"] = "stop"
    elif data.get("material") is True:
        if not ask:
            raise ValueError("需指定重大分歧涉及的席位")
        if "followUp" not in data:
            return dict(result, action="ask", seats=ask)
        result["followUp"] = inspect_round(
            {s: targets[s] for s in ask}, data["followUp"], data["first"]
        )
        result["action"] = "synthesize"
    elif ask or "followUp" in data:
        raise ValueError("没有重大分歧时不得追问")
    else:
        result["action"] = "synthesize"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "check"))
    parser.add_argument("--kimi", action="store_true", help="本次用户明确邀请 Kimi")
    args = parser.parse_args()
    try:
        if args.action == "plan":
            result = roster(args.kimi)
        else:
            result = check(json.load(sys.stdin), args.kimi)
    except (ValueError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
