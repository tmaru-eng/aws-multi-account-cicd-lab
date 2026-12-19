"""Parameter contract for the authored CloudFormation and synthesized CDK."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import yaml

from scripts.verify import check, check_cleanup, resources


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests/fixtures/iac-settings.json").read_text())
STAGES = {"dev": "Dev", "staging": "Staging", "prod": "Prod"}


class CfnLoader(yaml.SafeLoader):
    """Keep intrinsic functions in the same shape as CDK's JSON."""


def intrinsic(loader, tag, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {tag if tag in ("Ref", "Condition") else f"Fn::{tag}": value}


CfnLoader.add_multi_constructor("!", intrinsic)


def resolve(value, bindings, conditions):
    """Evaluate only the intrinsics used by the fields we assert."""
    if not isinstance(value, (dict, list)):
        return value
    if isinstance(value, list):
        return [resolve(v, bindings, conditions) for v in value]
    if "Ref" in value:
        return bindings[value["Ref"]]
    if "Condition" in value:
        return resolve(conditions[value["Condition"]], bindings, conditions)
    if "Fn::Sub" in value:
        expression = value["Fn::Sub"]
        if isinstance(expression, list):
            expression, extra = expression
            bindings = {**bindings, **resolve(extra, bindings, conditions)}
        return re.sub(r"\$\{([^}]+)\}", lambda match: bindings[match[1]], expression)
    if "Fn::Join" in value:
        separator, parts = value["Fn::Join"]
        return separator.join(resolve(parts, bindings, conditions))
    if "Fn::If" in value:
        condition, yes, no = value["Fn::If"]
        selected = yes if resolve(conditions[condition], bindings, conditions) else no
        return resolve(selected, bindings, conditions)
    if "Fn::Equals" in value:
        left, right = resolve(value["Fn::Equals"], bindings, conditions)
        return left == right
    if "Fn::Not" in value:
        result, = resolve(value["Fn::Not"], bindings, conditions)
        return not result
    return {key: resolve(item, bindings, conditions) for key, item in value.items()}


def context(template, account, overrides):
    defaults = {k: v["Default"] for k, v in template.get("Parameters", {}).items() if "Default" in v}
    values = {
        **defaults, "AWS::Partition": "aws", "AWS::Region": FIXTURE["region"],
        "AWS::AccountId": account, "AWS::NoValue": None, **overrides,
    }
    return lambda value: resolve(value, values, template.get("Conditions", {}))


def resource(template, kind):
    props, = [r["Properties"] for r in template["Resources"].values() if r["Type"] == kind]
    return props


class ParameterContract(unittest.TestCase):
    def expected_source(self, kind):
        return {
            "ConnectionArn": FIXTURE["connection"],
            "FullRepositoryId": FIXTURE["repositories"][kind],
            "BranchName": "main",
            "DetectChanges": "true",
        }

    def assert_pipeline(self, props, resolve_value, kind, custom_key):
        self.assertEqual(resolve_value(props["Name"]), f"delivery-{kind}")
        by_stage = {stage["Name"]: stage["Actions"] for stage in props["Stages"]}
        self.assertEqual(resolve_value(by_stage["Source"][0]["Configuration"]), self.expected_source(kind))
        prod = {a["Name"]: a for a in map(resolve_value, by_stage["Prod"])}
        self.assertEqual({name: action["RunOrder"] for name, action in prod.items()},
                         {"Plan": 1, "Approve": 2, "Publish": 3, "Verify": 4})
        verify = prod["Verify"]
        self.assertEqual(verify["ActionTypeId"]["Category"], "Test")
        self.assertEqual(verify["Configuration"]["ProjectName"], f"delivery-{kind}-check")
        self.assertEqual(json.loads(verify["Configuration"]["EnvironmentVariables"]),
                         [{"name": "STAGE", "value": "prod", "type": "PLAINTEXT"}])
        key = resolve_value(props["ArtifactStore"].get("EncryptionKey"))
        if custom_key:
            self.assertEqual(key["Type"], "KMS")
            self.assertTrue(key["Id"], "KMS key reference is required")
        else:
            self.assertIsNone(key)
        for stage, title in STAGES.items():
            for action in by_stage[title]:
                actual = resolve_value(action)
                if actual["Name"] == "Publish":
                    break
            else:
                self.fail(f"No Publish action in {title}")
            if custom_key and stage == "dev":
                prefix = f"arn:aws:iam::{FIXTURE[stage]}:role/delivery-{kind}-"
                self.assertEqual(actual["RoleArn"], f"{prefix}{stage}-{FIXTURE['region']}")
                self.assertEqual(actual["Configuration"]["RoleArn"], f"{prefix}cfn-{FIXTURE['region']}")
            else:
                environment = json.loads(actual["Configuration"]["EnvironmentVariables"])
                self.assertEqual({item["name"]: item["value"] for item in environment}["STAGE"], stage)

    def assert_tools(self, template, resolve_value, kind, custom_key):
        bucket = resource(template, "AWS::S3::Bucket")
        self.assertEqual(resolve_value(bucket["BucketName"]),
                         f"delivery-{kind}-artifacts-{FIXTURE['tools']}-{FIXTURE['region']}")
        check = template["Resources"]["Check"]["Properties"]["Environment"]["EnvironmentVariables"]
        self.assertEqual({v["Name"]: resolve_value(v["Value"]) for v in check}, {
            "KIND": kind, "DEV_ACCOUNT": FIXTURE["dev"], "STAGING_ACCOUNT": FIXTURE["staging"],
            "PROD_ACCOUNT": FIXTURE["prod"],
        })
        key = template["Resources"]["Key"]
        self.assertEqual(resolve_value({"Condition": key["Condition"]}), custom_key)

    def test_pull_request_check_has_no_deploy_role(self):
        template = yaml.load((ROOT / "cloudformation/pr-check.yaml").read_text(), Loader=CfnLoader)
        actor_parameter = template["Parameters"]["AllowedActorIds"]
        self.assertNotIn("Default", actor_parameter)
        self.assertTrue(re.fullmatch(actor_parameter["AllowedPattern"], "123|456"))
        self.assertIsNone(re.fullmatch(actor_parameter["AllowedPattern"], "123|.*"))
        head_pattern = "^refs/heads/codex/cicd-lab-pr-check$"
        resolve_value = context(template, FIXTURE["tools"], {
            "AllowedActorIds": "123|456", "HeadRefPattern": head_pattern,
        })
        project = resource(template, "AWS::CodeBuild::Project")
        filters, = project["Triggers"]["FilterGroups"]
        self.assertEqual({item["Type"]: resolve_value(item["Pattern"]) for item in filters}, {
            "EVENT": "PULL_REQUEST_CREATED,PULL_REQUEST_UPDATED,PULL_REQUEST_REOPENED",
            "BASE_REF": "^refs/heads/main$",
            "HEAD_REF": head_pattern,
            "ACTOR_ACCOUNT_ID": "^(123|456)$",
        })
        self.assertTrue(project["Source"]["ReportBuildStatus"])
        self.assertEqual(project["Triggers"]["PullRequestBuildPolicy"]["RequiresCommentApproval"],
                         "FORK_PULL_REQUESTS")
        role = resource(template, "AWS::IAM::Role")
        statements = role["Policies"][0]["PolicyDocument"]["Statement"]
        self.assertEqual({action.split(":")[0] for statement in statements for action in statement["Action"]},
                         {"codeconnections", "logs"})

    def test_cloudformation_parameter_contract(self):
        pipeline, tools = (yaml.load(
            (ROOT / "cloudformation" / f"{name}.yaml").read_text(), Loader=CfnLoader
        ) for name in ("pipeline", "tools"))
        check_cleanup(tools["Resources"])
        for custom_key in (False, True):
            check(resources(ROOT / "cloudformation/pipeline.yaml")["Pipeline"]["Properties"], custom_key)
        for kind, repo in FIXTURE["repositories"].items():
            for custom_key in (False, True):
                with self.subTest(kind=kind, custom_key=custom_key):
                    common = {
                        "Kind": kind, "ConnectionArn": FIXTURE["connection"],
                        "DevAccount": FIXTURE["dev"], "StagingAccount": FIXTURE["staging"],
                        "ProdAccount": FIXTURE["prod"],
                    }
                    key_arn = f"arn:aws:kms:{FIXTURE['region']}:{FIXTURE['tools']}:key/fictional-{kind}"
                    parameters = {key: value for key, value in common.items() if key in pipeline["Parameters"]}
                    parameters["Repository"] = repo
                    if custom_key:
                        parameters["KeyArn"] = key_arn
                    get = context(pipeline, FIXTURE["tools"], parameters)
                    props = resource(pipeline, "AWS::CodePipeline::Pipeline")
                    self.assert_pipeline(props, get, kind, custom_key)
                    if custom_key:
                        self.assertEqual(get(props["ArtifactStore"]["EncryptionKey"])["Id"], key_arn)
                    mode = {"ArtifactEncryption": "customer-managed"} if custom_key else {}
                    self.assert_tools(tools, context(tools, FIXTURE["tools"], {**common, **mode}),
                                      kind, custom_key)

    def test_cdk_parameter_contract(self):
        # CDK must see the exact same input, without the encryption field for the default run.
        for custom_key in (False, True):
            with self.subTest(custom_key=custom_key), tempfile.TemporaryDirectory() as scratch:
                out = Path(scratch) / "cdk.out"
                settings = Path(scratch) / "settings.json"
                settings.write_text(json.dumps({
                    **FIXTURE, **({"artifact_encryption": "customer-managed"} if custom_key else {}),
                }))
                subprocess.run(
                    ["node", "--import", str(ROOT / "cdk/node_modules/tsx/dist/loader.mjs"),
                     str(ROOT / "cdk/app.ts"), str(settings)],
                    cwd=ROOT, env={**os.environ, "CDK_OUTDIR": str(out)}, check=True,
                )
                artifacts = json.loads((out / "manifest.json").read_text())["artifacts"]
                for kind in FIXTURE["repositories"]:
                    with self.subTest(kind=kind):
                        for label, env in {"Tools": "tools", "Pipeline": "tools",
                                           **{title: stage for stage, title in STAGES.items()}}.items():
                            stack_id = f"Delivery-{kind}-{label}"
                            self.assertEqual(artifacts[stack_id]["environment"],
                                             f"aws://{FIXTURE[env]}/{FIXTURE['region']}")
                        pipeline = json.loads((out / f"Delivery-{kind}-Pipeline.template.json").read_text())
                        tools = json.loads((out / f"Delivery-{kind}-Tools.template.json").read_text())
                        props = resource(pipeline, "AWS::CodePipeline::Pipeline")
                        check(props, custom_key)
                        check_cleanup(tools["Resources"])
                        self.assert_pipeline(props, context(pipeline, FIXTURE["tools"], {}), kind, custom_key)
                        if custom_key:
                            export, = [
                                entry["Export"]["Name"] for entry in tools["Outputs"].values()
                                if entry["Value"] == {"Fn::GetAtt": ["Key", "Arn"]} and "Export" in entry
                            ]
                            self.assertEqual(props["ArtifactStore"]["EncryptionKey"]["Id"],
                                             {"Fn::ImportValue": export})
                        self.assert_tools(tools, context(tools, FIXTURE["tools"], {}), kind, custom_key)


if __name__ == "__main__":
    unittest.main()
