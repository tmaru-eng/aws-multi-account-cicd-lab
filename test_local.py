"""Offline tests. Run from the template root with python3 -B test_local.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent
# Run exactly the Python embedded in the trusted Tools project, with no AWS calls.
source = (ROOT / "cloudformation/tools.yaml").read_text()
script = source.split("python3 -I - <<'CHECK'\n", 1)[1].split("\n                  CHECK\n", 1)[0]
namespace = {"__name__": "offline"}
exec(textwrap.dedent(script), namespace)
check = namespace["check"]


class PostDeploy(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"AWS_REGION": "ap-northeast-1",
                         "DEV_ACCOUNT": "222222222222", "STAGING_ACCOUNT": "333333333333"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.api = Mock()
        self.credentials = {"Credentials": {"AccessKeyId": "fake", "SecretAccessKey": "fake",
                                             "SessionToken": "temporary"}}

    def run_check(self, kind, stage, metadata, body=None):
        self.api.reset_mock()
        self.api.side_effect = [self.credentials, metadata]
        with patch.object(Path, "read_text", return_value=json.dumps(body)):
            check(kind, stage, self.api)
        assume, request = self.api.call_args_list
        account = os.environ[stage.upper() + "_ACCOUNT"]
        self.assertEqual(assume.args[:4], ("sts", "assume-role", "--role-arn",
            f"arn:aws:iam::{account}:role/delivery-{kind}-check-{stage}-ap-northeast-1"))
        self.assertEqual(request.kwargs["env"]["AWS_SESSION_TOKEN"], "temporary")
        self.assertEqual(request.args[:2], ("lambda", "invoke") if kind == "app"
                         else ("cloudformation", "describe-stacks"))

    def test_app_both_environments(self):
        for stage in ("dev", "staging"):
            self.run_check("app", stage, {"StatusCode": 200},
                           {"statusCode": 200, "body": "Hello from Lambda"})

    def test_infra_both_environments(self):
        output = {"OutputKey": "LogGroup", "OutputValue": "/delivery/hello", "ExportName": "DeliveryLogGroup"}
        for stage in ("dev", "staging"):
            self.run_check("infra", stage, {"Stacks": [{"Outputs": [output]}]})

    def test_missing_export_stops_pipeline(self):
        with self.assertRaises(RuntimeError):
            self.run_check("infra", "dev", {"Stacks": [{"Outputs": []}]})

    def test_function_error_even_when_http_ok(self):
        with self.assertRaises(RuntimeError):
            self.run_check("app", "dev", {"StatusCode": 200, "FunctionError": "Unhandled"},
                           {"statusCode": 200, "body": "Hello from Lambda"})

    def test_bad_status(self):
        with self.assertRaises(RuntimeError):
            self.run_check("app", "dev", {"StatusCode": 200}, {"statusCode": 500, "body": "error"})

    def test_staging_contract(self):
        with self.assertRaises(RuntimeError):
            self.run_check("app", "staging", {"StatusCode": 200}, {"statusCode": 200, "body": "wrong"})

    def test_prod_refused_before_sts(self):
        with self.assertRaises(ValueError):
            check("app", "prod", self.api)
        self.api.assert_not_called()


if __name__ == "__main__":
    for sample in ("app", "infra"):
        subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-v"],
                       cwd=ROOT / "sample" / sample, check=True)
    unittest.main(verbosity=2)
