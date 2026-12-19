#!/usr/bin/env bash
# Run from AWS CloudShell in Dev or with the lab's delivery-dev profile.
set -euo pipefail
if [[ $# != 3 || ! "$1" =~ ^(app|infra)$ || ! "$3" =~ ^[[:xdigit:]]{40}$ ]]; then
  echo "Usage: bash scripts/deploy-dev.sh app|infra SETTINGS_JSON COMMIT_SHA" >&2
  exit 2
fi
kind=$1
settings=$2
revision=$3
region=$(jq -er '.region' "$settings")
dev=$(jq -er '.dev' "$settings")
account=$(aws sts get-caller-identity --region "$region" --query Account --output text)
if [[ "$account" != "$dev" ]]; then
  echo 'Run this command using Dev account credentials.' >&2
  exit 1
fi
partition=$(aws sts get-caller-identity --region "$region" --query Arn --output text | cut -d: -f2)
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
git archive "$revision" | tar -xf - -C "$scratch"
python3 - "$kind" "$scratch" <<'PY'
import json
import sys
from pathlib import Path

kind, directory = sys.argv[1:]
source = Path(directory)
template = json.loads((source / "template.json").read_text())
if kind == "app":
    code = (source / "index.py").read_text()
    compile(code, "index.py", "exec")
    template["Resources"]["Hello"]["Properties"]["Code"]["ZipFile"] = code
(source / "release.json").write_text(json.dumps(template))
PY
aws cloudformation deploy --region "$region" --stack-name "delivery-$kind" \
  --role-arn "arn:$partition:iam::$dev:role/delivery-$kind-cfn-$region" \
  --template-file "$scratch/release.json" --no-fail-on-empty-changeset
