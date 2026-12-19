"""Offline tests. Run from the template root with python3 -B tests/test_local.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
# Run exactly the Python embedded in the trusted Tools project, with no AWS calls.
source = (ROOT / "cloudformation/tools.yaml").read_text()
script = source.split("python3 -I - <<'CHECK'\n", 1)[1].split("\n                  CHECK\n", 1)[0]
namespace = {"__name__": "offline"}
exec(textwrap.dedent(script), namespace)
check = namespace["check"]


class InlinePublishTest(unittest.TestCase):
    class ClientError(Exception):
        def __init__(self, code, message):
            self.response = {"Error": {"Code": code, "Message": message}}

    def setUp(self):
        body = source.split("python3 -I - <<'PUBLISH'\n", 1)[1].split("\n                  PUBLISH\n", 1)[0]
        module = {"__name__": "offline"}
        with patch.dict(sys.modules, boto3=Mock(), **{"botocore.exceptions": Mock(ClientError=self.ClientError)}):
            exec(textwrap.dedent(body), module)
        self.publish = module["publish"]
        self.plan = module["plan"]
        self.apply_change_set = module["apply_change_set"]
        self.cfn = Mock()
        self.args = dict(StackName="delivery-app", TemplateBody="{}", RoleARN="execution")

    def run_publish(self):
        self.publish(self.cfn, "delivery-app", "{}", "execution")

    def test_create_waits_for_stack(self):
        self.cfn.describe_stacks.side_effect = self.ClientError("ValidationError", "Stack does not exist")
        self.cfn.create_stack.return_value = {"StackId": "created"}
        self.run_publish()
        self.cfn.create_stack.assert_called_once_with(**self.args)
        self.cfn.get_waiter.assert_called_once_with("stack_create_complete")
        self.cfn.get_waiter.return_value.wait.assert_called_once_with(StackName="created")

    def test_update_waits_for_stack(self):
        self.cfn.update_stack.return_value = {"StackId": "updated"}
        self.run_publish()
        self.cfn.update_stack.assert_called_once_with(**self.args)
        self.cfn.get_waiter.assert_called_once_with("stack_update_complete")
        self.cfn.get_waiter.return_value.wait.assert_called_once_with(StackName="updated")

    def test_no_changes_succeeds(self):
        self.cfn.update_stack.side_effect = self.ClientError("ValidationError", "No updates are to be performed")
        with patch("builtins.print"):
            self.run_publish()
        self.cfn.get_waiter.assert_not_called()

    def test_access_denied_is_reported(self):
        self.cfn.describe_stacks.side_effect = self.ClientError("AccessDenied", "Denied")
        with self.assertRaises(self.ClientError):
            self.run_publish()
        self.cfn.create_stack.assert_not_called()

    def test_plan_blocks_replacement_on_later_page(self):
        self.cfn.describe_stacks.return_value = {"Stacks": [{"StackStatus": "UPDATE_COMPLETE"}]}
        self.cfn.describe_change_set.return_value = {"Status": "CREATE_COMPLETE"}
        self.cfn.get_paginator.return_value.paginate.return_value = [
            {"Changes": [{"ResourceChange": {"Action": "Add", "LogicalResourceId": "First"}}]},
            {"Changes": [{"ResourceChange": {
                "Action": "Modify", "LogicalResourceId": "Second", "Replacement": "Conditional",
            }}]},
        ]
        with patch("builtins.print"), self.assertRaisesRegex(RuntimeError, "possible replacement"):
            self.plan(self.cfn, "delivery-app", "release-1", "{}", "execution")
        self.cfn.execute_change_set.assert_not_called()

    def test_apply_uses_existing_change_set_for_execution(self):
        self.cfn.describe_change_set.return_value = {
            "Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE",
            "ChangeSetId": "reviewed-change", "StackId": "target-stack",
        }
        self.cfn.describe_stacks.return_value = {"Stacks": [{"StackStatus": "REVIEW_IN_PROGRESS"}]}
        self.apply_change_set(self.cfn, "delivery-app", "release-1")
        self.cfn.describe_change_set.assert_called_once_with(
            StackName="delivery-app", ChangeSetName="release-1")
        self.cfn.execute_change_set.assert_called_once_with(
            ChangeSetName="reviewed-change", StackName="delivery-app", ClientRequestToken="release-1")
        self.cfn.create_change_set.assert_not_called()
        self.cfn.get_waiter.assert_called_once_with("stack_create_complete")

    def test_apply_skips_empty_change_set(self):
        self.cfn.describe_change_set.return_value = {
            "Status": "FAILED", "StatusReason": "The submitted information didn't contain changes.",
        }
        with patch("builtins.print"):
            self.apply_change_set(self.cfn, "delivery-app", "release-1")
        self.cfn.execute_change_set.assert_not_called()


class CleanupTest(unittest.TestCase):
    def setUp(self):
        self.sdk = Mock()
        self.s3 = self.sdk.client.return_value
        self.s3.exceptions.NoSuchBucket = type("NoSuchBucket", (Exception,), {})
        self.response = Mock(SUCCESS="SUCCESS", FAILED="FAILED")
        code = source.split("        ZipFile: |\n", 1)[1].split("\n  EmptyArtifacts:", 1)[0]
        module = {}
        with patch.dict(sys.modules, boto3=self.sdk, cfnresponse=self.response):
            exec(textwrap.dedent(code), module)
        self.handler = module["handler"]
        self.event = dict(StackId="stack", ResourceProperties={"Bucket": "lab"},
                          PhysicalResourceId="lab", RequestType="Delete")
        self.context = Mock()
        self.context.get_remaining_time_in_millis.return_value = 60000
        env = patch.dict(os.environ, BUCKET="lab", OWNER="111111111111", STACK="stack", clear=True)
        env.start()
        self.addCleanup(env.stop)

    def run_handler(self, expected="SUCCESS"):
        self.response.reset_mock()
        with patch("builtins.print"):
            self.handler(self.event, self.context)
        self.response.send.assert_called_once_with(self.event, self.context, expected, {}, "lab")

    def test_no_cleanup_during_create_or_update(self):
        for operation in ("Create", "Update"):
            self.event["RequestType"] = operation
            self.run_handler()
        self.sdk.client.assert_not_called()

    def test_reject_other_target(self):
        for field, value in (("StackId", "other"), ("PhysicalResourceId", "other"),
                             ("ResourceProperties", {"Bucket": "other"})):
            with patch.dict(self.event, {field: value}):
                self.run_handler("FAILED")
        self.sdk.client.assert_not_called()

    def test_versions_markers_and_multiple_batches(self):
        versions = [dict(Key="a", VersionId=str(i)) for i in range(1000)]
        marker = dict(Key="a", VersionId="marker")
        self.s3.list_object_versions.side_effect = [
            {"Versions": versions, "IsTruncated": True}, {"DeleteMarkers": [marker]}, {}]
        self.s3.delete_objects.return_value = {}
        self.run_handler()
        self.assertEqual(self.s3.delete_objects.call_count, 2)
        for call, batch in zip(self.s3.delete_objects.call_args_list, [versions, [marker]]):
            self.assertEqual(call.kwargs, dict(Bucket="lab", ExpectedBucketOwner="111111111111",
                                               Delete=dict(Objects=batch, Quiet=True)))

    def test_partial_failure(self):
        self.s3.list_object_versions.return_value = {"Versions": [dict(Key="a", VersionId="1")]}
        self.s3.delete_objects.return_value = {"Errors": [{"Code": "AccessDenied"}]}
        self.run_handler("FAILED")

    def test_missing_bucket(self):
        self.s3.list_object_versions.side_effect = self.s3.exceptions.NoSuchBucket()
        self.run_handler()
        self.s3.delete_objects.assert_not_called()

    def test_timeout(self):
        self.context.get_remaining_time_in_millis.return_value = 20000
        self.run_handler("FAILED")
        self.s3.delete_objects.assert_not_called()


class PostDeploy(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"AWS_REGION": "ap-northeast-1",
                         "DEV_ACCOUNT": "222222222222", "STAGING_ACCOUNT": "333333333333", "PROD_ACCOUNT": "444444444444"}, clear=True)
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

    def test_prod_runs_read_only_smoke_check(self):
        self.run_check("app", "prod", {"StatusCode": 200},
                       {"statusCode": 200, "body": "Hello from Lambda"})
        output = {"OutputKey": "LogGroup", "OutputValue": "/delivery/hello", "ExportName": "DeliveryLogGroup"}
        self.run_check("infra", "prod", {"Stacks": [{"Outputs": [output]}]})

    def test_unknown_stage_refused_before_sts(self):
        with self.assertRaises(ValueError):
            check("app", "other", self.api)
        self.api.assert_not_called()


if __name__ == "__main__":
    for sample in ("app", "infra"):
        subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-v"],
                       cwd=ROOT / "sample" / sample, check=True)
    unittest.main(verbosity=2)
