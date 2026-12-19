"""No credentials, AWS calls or real deletes. Exercise the CLI with a simulated lab."""
import json
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.cleanup import Lab, validate_plan
CFG = json.loads((ROOT / "example.json").read_text())


class CleanupGuideTest(unittest.TestCase):
    def setUp(self):
        self.lab = Lab(CFG, "stacks")
        self.lab.aws = self.fake
        self.calls = []
        self.busy = False
        self.stack_status = "CREATE_COMPLETE"
        self.account = CFG["tools"]
        self.repo = CFG["repositories"]["app"]
        self.resources = {"Delivery-app-Tools": {
            "Artifacts": f'delivery-app-artifacts-{CFG["tools"]}-{CFG["region"]}',
            "EmptyArtifacts": "logical", "Key": "fake", "PipelineRole": "role"},
            "Delivery-app-Pipeline": {"Pipeline": "delivery-app"},
            "Delivery-app-Dev": {"DeployRole": "role", "Execution": "role"},
            "delivery-app": {"Hello": "delivery-hello"}}
        self.output = patch("builtins.print")
        self.output.start()
        self.addCleanup(self.output.stop)

    def fake(self, env, service, command, *args):
        self.calls.append((env, command, args))
        if command == "get-caller-identity":
            return {"Account": self.account if env == "tools" else CFG[env]}
        if command == "list-stacks":
            names = {"tools": ["Delivery-app-Tools", "Delivery-app-Pipeline"],
                     "dev": ["Delivery-app-Dev", "delivery-app"]}.get(env, [])
            return {"StackSummaries": [
                {"StackName": name, "StackStatus": self.stack_status,
                 "StackId": f'arn:aws:cloudformation:{CFG["region"]}:{CFG[env]}:stack/{name}/unique'}
                for name in names]}
        if command == "list-stack-resources":
            ids = self.resources[args[-1].split("/")[1]]
            return {"StackResourceSummaries": [
                {"LogicalResourceId": k, "PhysicalResourceId": v} for k, v in ids.items()]}
        if command == "describe-stacks":
            return {"Stacks": [{"RoleARN": f'arn:aws:iam::{CFG[env]}:role/delivery-app-cfn-{CFG["region"]}'}]}
        if command == "list-pipelines":
            return {"pipelines": [{"name": "delivery-app"}]}
        if command == "get-pipeline":
            action = {"configuration": {"FullRepositoryId": self.repo}}
            return {"pipeline": {"stages": [{"actions": [action]}]}}
        if command == "list-pipeline-executions":
            return {"pipelineExecutionSummaries": [{"status": "InProgress"}] if self.busy else []}
        if command not in ("delete-stack", "wait"):
            self.fail(command)

    def deleted(self):
        return [args[-1].split("/")[1] for _, op, args in self.calls if op == "delete-stack"]

    def test_preview_and_confirmed_order(self):
        self.lab.inspect()
        self.assertEqual(self.deleted(), [])
        with patch("builtins.input", return_value="DELETE " + CFG["tools"]):
            self.lab.destroy()
        self.assertEqual(self.deleted(), ["delivery-app", "Delivery-app-Pipeline",
                                          "Delivery-app-Dev", "Delivery-app-Tools"])

    def test_workloads_only_with_aws_managed_key(self):
        self.lab.workloads_only = True
        tools = self.resources["Delivery-app-Tools"]
        del tools["Key"]
        tools["Publish"] = "publish"
        self.lab.inspect()
        with patch("builtins.input", return_value="DELETE " + CFG["tools"]):
            self.lab.destroy()
        self.assertEqual(self.deleted(), ["delivery-app"])

    def test_retry_delete_failed_stack(self):
        self.stack_status = "DELETE_FAILED"
        self.lab.inspect()
        self.assertEqual(self.deleted(), [])

    def test_reject_wrong_account(self):
        self.account = CFG["prod"]
        with self.assertRaises(RuntimeError):
            self.lab.inspect()

    def test_reject_unrelated_repo(self):
        self.repo = "other/repo"
        with self.assertRaises(RuntimeError):
            self.lab.inspect()

    def test_reject_extra_resource(self):
        self.resources["delivery-app"]["Unknown"] = "unexpected"
        with self.assertRaises(RuntimeError):
            self.lab.inspect()

    def test_cancel(self):
        self.lab.inspect()
        with patch("builtins.input", return_value="no"), self.assertRaises(RuntimeError):
            self.lab.destroy()
        self.assertEqual(self.deleted(), [])

    def test_busy_after_confirmation(self):
        self.lab.inspect()
        self.busy = True
        with patch("builtins.input", return_value="DELETE " + CFG["tools"]), self.assertRaises(RuntimeError):
            self.lab.destroy()
        self.assertEqual(self.deleted(), [])

    def test_terraform_plan_must_match_inventory(self):
        change = {"address": "stack", "change": {"actions": ["delete"], "before": {"id": "arn"}}}
        plan = {"resource_changes": [change]}
        validate_plan(plan, {"stack": "arn"})
        for expected in ({}, {"stack": "different"}, {"stack": "arn", "extra": "arn"}):
            with self.assertRaises(RuntimeError):
                validate_plan(plan, expected)
        change["change"]["actions"] = ["update"]
        with self.assertRaises(RuntimeError):
            validate_plan(plan, {"stack": "arn"})


if __name__ == "__main__":
    unittest.main()
