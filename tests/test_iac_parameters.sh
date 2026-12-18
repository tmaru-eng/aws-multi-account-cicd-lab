#!/usr/bin/env bash
# Isolate Terraform from any real .tfvars, backend state and local CLI arguments.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_PROFILE AWS_DEFAULT_PROFILE
unset AWS_ROLE_ARN AWS_WEB_IDENTITY_TOKEN_FILE AWS_CONTAINER_CREDENTIALS_RELATIVE_URI AWS_CONTAINER_CREDENTIALS_FULL_URI
export AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_EC2_METADATA_DISABLED=true
export CHECKPOINT_DISABLE=1

(cd "$root" && python3 -B -m tests.test_iac_parameters -v)

mkdir -p "$scratch/terraform/tests" "$scratch/cloudformation"
cp "$root/terraform/"*.tf "$root/terraform/.terraform.lock.hcl" "$scratch/terraform/"
cp "$root/terraform/tests/parameters.tftest.hcl" "$scratch/terraform/tests/"
cp "$root/cloudformation/"*.yaml "$scratch/cloudformation/"
python3 - "$root/tests/fixtures/iac-settings.json" "$scratch/settings.tfvars.json" <<'PY'
import json
import sys
from pathlib import Path

fixture, destination = map(Path, sys.argv[1:])
destination.write_text(json.dumps({"settings": json.loads(fixture.read_text())}))
PY

export TF_DATA_DIR="$scratch/.terraform" TF_CLI_CONFIG_FILE="$scratch/terraform.rc"
: > "$TF_CLI_CONFIG_FILE"
unset TF_CLI_ARGS TF_CLI_ARGS_init TF_CLI_ARGS_test TF_WORKSPACE TF_VAR_settings TF_VAR_enable_app_pipeline
terraform -chdir="$scratch/terraform" init -backend=false -lockfile=readonly -input=false
terraform -chdir="$scratch/terraform" test -no-color -filter=tests/parameters.tftest.hcl \
  -var-file="$scratch/settings.tfvars.json"
