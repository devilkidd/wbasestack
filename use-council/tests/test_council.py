import json
from pathlib import Path
import subprocess
import sys
import unittest

SKILL = Path(__file__).resolve().parents[1] / "skills" / "use-council"
sys.path.insert(0, str(SKILL / "scripts"))
from council import check, roster


def replies(kimi=False):
    result = {}
    for seat, target in roster(kimi).items():
        result[seat] = dict(threadId="t" + seat, runId="r" + seat, status="completed",
                            providerInstanceId=target["providerInstanceId"],
                            model=target["model"], executedModel=target["model"], final=True)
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

    def test_gemini_execution_id(self):
        first = replies()
        first["C"]["executedModel"] = "gemini-4-neon-xhigh"
        result = check({"first": first})
        self.assertEqual(result["first"]["accepted"], list("ABC"))
        self.assertEqual(result["first"]["requestOnly"], [])
        for model in ("gemini-4-neon-high", "gemini-4-neon-xhigh-other"):
            first["C"]["executedModel"] = model
            result = check({"first": first})
            self.assertEqual(result["first"]["excluded"], {"C": "execution_mismatch"})

    def test_no_substitution_in_either_round(self):
        first = replies()
        other = dict(first["C"], runId="second", providerInstanceId="native",
                     model="minimax-cn/MiniMax-M4", executedModel="minimax-cn/MiniMax-M4")
        result = check(dict(first=first, material=True, ask=["C"], followUp={"C": other}))
        self.assertEqual(result["followUp"]["excluded"], {"C": "route_mismatch"})
        first["C"] = other
        self.assertEqual(check({"first": first})["first"]["excluded"], {"C": "route_mismatch"})

    def test_missing_gemini_and_unavailable_environment(self):
        first = replies()
        first["C"] = {"status": "unavailable"}
        result = check({"first": first})
        self.assertEqual(result["first"]["accepted"], ["A", "B"])
        self.assertEqual(result["action"], "synthesize")
        unavailable = {seat: {"status": "unavailable"} for seat in first}
        self.assertEqual(check({"first": unavailable})["action"], "stop")

    def test_plan_and_check_cli(self):
        cmd = [sys.executable, "-B", "scripts/council.py"]
        for kimi in (False, True):
            flags = ["--kimi"] if kimi else []
            plan = json.loads(subprocess.check_output(cmd + ["plan"] + flags, cwd=SKILL))
            self.assertEqual(plan, roster(kimi))
            data = {"first": replies(kimi)}
            result = json.loads(subprocess.check_output(cmd + ["check"] + flags, cwd=SKILL,
                                                        input=json.dumps(data), text=True))
            self.assertEqual(result["first"]["accepted"], list(plan))

    def test_host_switch_removed(self):
        for action in ("plan", "check"):
            for host in ("external", "native", "t3"):
                cmd = [sys.executable, "-B", "scripts/council.py", action, "--host", host]
                run = subprocess.run(cmd, cwd=SKILL, capture_output=True, text=True,
                                     input=json.dumps({"first": replies()}))
                self.assertEqual(run.returncode, 2)
                self.assertIn("--host", run.stderr)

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
