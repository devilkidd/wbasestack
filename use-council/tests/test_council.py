import json
from pathlib import Path
import subprocess
import sys
import unittest

SKILL = Path(__file__).resolve().parents[1] / "skills" / "use-council"
sys.path.insert(0, str(SKILL / "scripts"))
from council import check, roster


def replies(kimi=False, host="t3"):
    result = {}
    for seat, target in roster(kimi, host).items():
        result[seat] = dict(threadId="t" + seat, runId="r" + seat, status="completed",
                            providerInstanceId=target["providerInstanceId"],
                            model=target["model"], executedModel=target["model"], final=True)
        if target["providerInstanceId"] == "native":
            result[seat].update(target["options"])
    return result


class CouncilTests(unittest.TestCase):
    def test_plan(self):
        self.assertEqual(list(roster(False)), ["A", "B", "C"])
        targets = roster(True)
        self.assertEqual([(key, t["providerInstanceId"], t["model"], t["options"])
                          for key, t in targets.items()], [
            ("A", "magpie-codex", "codex/gpt-6.3-astra", {"reasoningEffort": "xhigh"}),
            ("B", "magpie", "claude-opus-5-6", {"effort": "high"}),
            ("C", "antigravity", "gemini-4-neon", {"thought_level": "xhigh"}),
            ("D", "pi", "magpie/kimi/k3.1-pro", {"thinking": "max"}),
        ])

    def test_external_changes_only_c(self):
        expected = roster(True)
        expected["C"] = {"providerInstanceId": "native", "model": "minimax-cn/MiniMax-M4",
                         "options": {"reasoning_effort": "max"}}
        self.assertEqual(roster(True, "external"), expected)
        for host in ("external", "native"):
            self.assertEqual(roster(False, host)["C"], expected["C"])
            self.assertNotIn("D", roster(False, host))
            first = replies(host=host)
            first["B"] = {"status": "unavailable"}
            del first["C"]["executedModel"]
            result = check({"first": first}, host=host)
            self.assertEqual(result["action"], "synthesize")
            self.assertEqual(result["first"]["requestOnly"], ["C"])
            first["C"]["reasoning_effort"] = "xhigh"
            result = check({"first": first}, host=host)
            self.assertEqual(result["first"]["excluded"]["C"], "effort_mismatch")
            self.assertEqual(result["action"], "stop")

    def test_no_cross_host_substitution_even_on_follow_up(self):
        for host, other in (("t3", "external"), ("external", "t3")):
            first = replies(host=host)
            follow = {"C": dict(replies(host=other)["C"], runId="second")}
            result = check(dict(first=first, material=True, ask=["C"], followUp=follow), host=host)
            self.assertEqual(result["followUp"]["excluded"], {"C": "route_mismatch"})
            first["C"] = {"status": "failed"}
            self.assertEqual(check({"first": first}, host=host)["first"]["accepted"], ["A", "B"])

    def test_native_plan_and_check_cli(self):
        cmd = [sys.executable, "-B", "scripts/council.py"]
        flags = ["--host", "native", "--kimi"]
        plan = json.loads(subprocess.check_output(cmd + ["plan"] + flags, cwd=SKILL))
        self.assertEqual([t["model"] for t in plan.values()],
                         ["gpt-6.3-astra", "claude-opus-5-6", "minimax-cn/MiniMax-M4", "kimi/k3.1-pro"])
        self.assertEqual(plan["B"]["options"], {"reasoning_effort": "high"})
        data = {"first": replies(True, "native")}
        result = json.loads(subprocess.check_output(cmd + ["check"] + flags, cwd=SKILL,
                                                    input=json.dumps(data), text=True))
        self.assertEqual(result["first"]["accepted"], list("ABCD"))

    def test_kimi_must_be_invited(self):
        data = {"first": replies(True)}
        with self.assertRaises(ValueError):
            check(data)
        result = check(data, kimi=True)
        self.assertEqual(result["first"]["accepted"], list("ABCD"))
        self.assertEqual(result["action"], "synthesize")

    def test_only_relevant_seats_and_one_round(self):
        first = replies()
        data = dict(first=first, material=True, ask=["A", "C"])
        result = check(data)
        self.assertEqual((result["action"], result["seats"]), ("ask", ["A", "C"]))
        data["followUp"] = {"A": dict(first["A"], runId="new"), "C": {"status": "timeout"}}
        result = check(data)
        self.assertEqual(result["action"], "synthesize")
        self.assertEqual(result["first"]["accepted"], list("ABC"))
        self.assertEqual(result["followUp"]["accepted"], ["A"])
        with self.assertRaises(ValueError):
            check(dict(data, secondFollowUp={}))
        with self.assertRaises(ValueError):
            check(dict(data, material=False))

    def test_wrong_round(self):
        first = replies()
        follow = {"A": first["A"], "B": dict(first["B"], threadId="other", runId="new")}
        result = check(dict(first=first, material=True, ask=["A", "B"], followUp=follow))
        self.assertEqual(result["followUp"]["excluded"], {"A": "wrong_round", "B": "wrong_round"})
        self.assertEqual(result["action"], "synthesize")

    def test_ambiguous_identity_and_invalid_results(self):
        first = replies()
        del first["A"]["executedModel"]
        first["B"]["executedModel"] = first["A"]["model"]
        first["C"]["final"] = False
        result = check({"first": first})
        self.assertEqual(result["action"], "stop")
        self.assertEqual(result["first"]["requestOnly"], ["A"])
        self.assertEqual(result["first"]["excluded"],
                         {"B": "execution_mismatch", "C": "no_verified_reply"})

    def test_partial_and_unknown(self):
        first = replies()
        first["A"] = {"status": "unknown"}
        result = check({"first": first})
        self.assertEqual(result["action"], "synthesize")
        self.assertEqual(result["first"]["excluded"], {"A": "unknown"})
        with self.assertRaises(ValueError):
            check(dict(first=first, material=True, ask=["A"]))
        first["B"]["providerInstanceId"] = "other"
        self.assertEqual(check({"first": first})["action"], "stop")

    def test_rejects_duplicate_unsettled_or_missing(self):
        for change in ({"threadId": "tB"}, {"status": "running"}):
            first = replies()
            first["A"].update(change)
            with self.assertRaises(ValueError):
                check({"first": first})
        with self.assertRaises(ValueError):
            check({"first": {}})

    def test_documented_example(self):
        doc = (SKILL / "references/t3.md").read_text(encoding="utf-8")
        example = doc.split("<<'JSON'\n", 1)[1].split("\nJSON\n", 1)[0]
        run = subprocess.run([sys.executable, "-B", "scripts/council.py", "check"],
                             input=example, cwd=SKILL, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(run.stdout)["action"], "ask")


if __name__ == "__main__":
    unittest.main()
