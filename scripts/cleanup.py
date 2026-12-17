"""Preview or destroy this lab. No writes to AWS until interactive confirmation."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("dev", "staging", "prod")
KINDS = ("app", "infra")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(*cmd):
    return subprocess.run(cmd, cwd=ROOT, check=True, text=True, stdout=subprocess.PIPE).stdout


def validate_plan(plan, expected):
    found = set()
    for change in plan["resource_changes"]:
        address = change["address"]
        diff = change["change"]
        require(address in expected and diff["actions"] == ["delete"],
                f"Unexpected Terraform action: {address}")
        before = diff["before"]
        require((before.get("arn") or before["id"]) == expected[address],
                f"Unexpected Terraform resource: {address}")
        found.add(address)
    require(found == set(expected), "Terraform plan and AWS inventory differ")


class Lab:
    def __init__(self, cfg, mode, workloads_only=False):
        self.cfg, self.mode = cfg, mode
        self.workloads_only = workloads_only
        self.region = cfg["region"]
        ids = [cfg[e] for e in ("tools", *TARGETS)]
        require(len(set(ids)) == 4 and all(re.fullmatch(r"[0-9]{12}", x) for x in ids),
                "Expected four different account IDs")
        self.workloads, self.platform, self.expected = [], [], {}
        self.pipelines = []
        self.inventory = {}

    def aws(self, env, *args):
        raw = run("aws", "--profile", "delivery-" + env, "--region", self.region,
                  "--output", "json", "--no-cli-pager", *args)
        return json.loads(raw) if raw.strip() else {}

    def stack(self, env, name, allowed, required):
        if env not in self.inventory:
            self.inventory[env] = self.aws(env, "cloudformation", "list-stacks")["StackSummaries"]
        matches = [s for s in self.inventory[env]
                   if s["StackName"] == name and s["StackStatus"] != "DELETE_COMPLETE"]
        if not matches:
            return None
        stack, = matches
        require(stack["StackStatus"] in {"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE", "DELETE_FAILED"},
                f"Check status of {name} before cleanup")
        stack_id = stack["StackId"]
        prefix = f"arn:aws:cloudformation:{self.region}:{self.cfg[env]}:stack/{name}/"
        require(stack_id.startswith(prefix), f"Unexpected ARN for {name}")
        resources = self.aws(env, "cloudformation", "list-stack-resources", "--stack-name", stack_id)
        ids = {r["LogicalResourceId"]: r.get("PhysicalResourceId") for r in resources["StackResourceSummaries"]}
        require(required <= ids.keys() <= allowed, f"Unexpected or old template: {env}/{name}")
        return stack_id, ids, stack["StackStatus"]

    def inspect(self):
        for env in ("tools", *TARGETS):
            actual = self.aws(env, "sts", "get-caller-identity")["Account"]
            require(actual == self.cfg[env], f"Wrong account: {env}")
            print(f"{env}: {actual} / {self.region}")
        existing = {p["name"] for p in self.aws("tools", "codepipeline", "list-pipelines")["pipelines"]}
        for kind in KINDS:
            name = "delivery-" + kind
            prefix = f"Delivery-{kind}-"
            tools = self.stack("tools", prefix + "Tools",
                {"Artifacts", "Build", "BuildLogs", "BuildRole", "Check", "CheckLogs", "CheckRole",
                 "CleanupFunction", "CleanupLogs", "CleanupRole", "EmptyArtifacts", "Key",
                 "PipelineRole", "Readers", "Publish", "PublishLogs", "PublishRole", "CDKMetadata"},
                {"Artifacts", "EmptyArtifacts", "PipelineRole"})
            pipeline = self.stack("tools", prefix + "Pipeline", {"Pipeline", "CDKMetadata"}, {"Pipeline"})
            if tools and self.mode == "stacks" and not pipeline and tools[2] != "DELETE_FAILED":
                raise RuntimeError(f"No matching Pipeline stack for {name}. Check the IaC mode or use manual cleanup.")
            require(not pipeline or self.mode == "stacks", "Use stacks for CDK/CloudFormation")
            if name in existing:
                require(tools and (pipeline or self.mode == "terraform"), f"Unmanaged pipeline: {name}")
                source = self.aws("tools", "codepipeline", "get-pipeline", "--name", name)["pipeline"]
                repo = source["stages"][0]["actions"][0]["configuration"]["FullRepositoryId"]
                require(repo == self.cfg["repositories"][kind], f"Source mismatch: {name}")
                self.pipelines.append(name)
                if pipeline:
                    require(pipeline[1]["Pipeline"] == name, "Pipeline mismatch")
                    self.platform.append(("tools", pipeline[0]))
                else:
                    self.expected[f'aws_codepipeline.delivery["{kind}"]'] = (
                        f'arn:aws:codepipeline:{self.region}:{self.cfg["tools"]}:{name}')
            else:
                require(not pipeline, f"Missing pipeline: {name}")
            for env in TARGETS:
                target = self.stack(env, prefix + env.title(),
                    {"DeployRole", "Execution", "Runtime", "CheckTarget", "CDKMetadata"},
                    {"DeployRole", "Execution"})
                key, value = ("Hello", "delivery-hello") if kind == "app" else ("Logs", "/delivery/hello")
                workload = self.stack(env, name, {key}, {key})
                if workload:
                    require(tools and target and workload[1][key] == value, f"Wrong workload: {env}/{name}")
                    info = self.aws(env, "cloudformation", "describe-stacks",
                                    "--stack-name", workload[0])["Stacks"][0]
                    role = f'arn:aws:iam::{self.cfg[env]}:role/delivery-{kind}-cfn-{self.region}'
                    require(info.get("RoleARN") == role, f"Wrong execution role: {env}/{name}")
                    self.workloads.append((env, workload[0]))
                if target:
                    self.add_stack(env, kind, target[0])
            if tools:
                bucket = f'delivery-{kind}-artifacts-{self.cfg["tools"]}-{self.region}'
                require(tools[1]["Artifacts"] == bucket, "Unexpected bucket")
                if not self.workloads_only:
                    print(f"Erase all versions: {bucket}")
                    if "Key" in tools[1]:
                        print(f"Schedule KMS deletion: {tools[1]['Key']}")
                self.add_stack("tools", kind, tools[0])
        self.check_idle()
        if self.workloads_only:
            self.platform.clear()
            self.expected.clear()
        for env, arn in self.workloads + self.platform:
            print(f"Delete {env}: {arn}")
        for arn in self.expected.values():
            print(f"Terraform destroy: {arn}")

    def add_stack(self, env, kind, arn):
        if self.mode == "terraform":
            self.expected[f'aws_cloudformation_stack.{env}["{kind}"]'] = arn
        else:
            self.platform.append((env, arn))

    def check_idle(self):
        for name in self.pipelines:
            runs = self.aws("tools", "codepipeline", "list-pipeline-executions", "--pipeline-name", name)
            require(not any(r["status"] in ("InProgress", "Stopping")
                            for r in runs["pipelineExecutionSummaries"]), f"Pipeline busy: {name}")

    def destroy(self):
        if not self.platform and not self.expected and not self.workloads:
            print("No matching resources")
            return
        work = ROOT / ".local-check"
        use_terraform = self.mode == "terraform" and not self.workloads_only
        if use_terraform:
            work.mkdir(exist_ok=True)
        with (tempfile.TemporaryDirectory(dir=work) if use_terraform else nullcontext()) as tmp:
            tf = ["terraform", "-chdir=terraform"]
            if use_terraform:
                plan = str(Path(tmp) / "cleanup.tfplan")
                require(not os.getenv("TF_DATA_DIR"), "Unset TF_DATA_DIR first")
                print(run(*tf, "plan", "-destroy", "-input=false", "-out=" + plan))
                validate_plan(json.loads(run(*tf, "show", "-json", plan)), self.expected)
            phrase = "DELETE " + self.cfg["tools"]
            require(input(f"Type {phrase} to delete this lab: ") == phrase, "Cancelled")
            self.check_idle()
            for env, arn in self.workloads + self.platform:
                print("Deleting", arn, flush=True)
                self.aws(env, "cloudformation", "delete-stack", "--stack-name", arn)
                self.aws(env, "cloudformation", "wait", "stack-delete-complete", "--stack-name", arn)
            if use_terraform:
                subprocess.run([*tf, "apply", "-input=false", plan], cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("stacks", "terraform"))
    parser.add_argument("--workloads-only", action="store_true", help="Delete Lambda and log stacks only")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    lab = Lab(json.loads((ROOT / "settings.local.json").read_text()), args.mode, args.workloads_only)
    lab.inspect()
    if args.execute:
        lab.destroy()
    else:
        print("Preview only. No AWS resources changed.")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, KeyError, OSError, subprocess.CalledProcessError, EOFError) as error:
        sys.exit(f"Stopped: {error}")
