# GitHub → AWS CodePipeline の3環境テンプレート

GitHubの `main` へのpushで、ToolsアカウントのCodePipelineが起動します。基盤とLambdaにそれぞれ1本のパイプラインを用意し、CodeBuildで作った成果物を別アカウントのDev、Staging、Prodへ順に配布します。Dev・Stagingは自動配布と配布後テスト、Prodは差分確認・手動承認・配布・疎通テストの順です。配信基盤はCloudFormation・CDK（TypeScript）・Terraformのいずれかで構築します。

[AWSへのデプロイ](#awsへのデプロイ) ・ [後片付け（destroy）](#後片付けdestroy)

> [!WARNING]
> 検証専用です。Toolsスタックを削除すると、成果物バケットの全バージョン・削除マーカーと専用ログを削除し、`customer-managed` で作成したKMSキーの削除を予約します。共有データは置かないでください。

![AWSによるPRテスト・Dev検証・本番リリース](assets/release-flow.png)

[リリースフローの編集用draw.io](assets/release-flow.drawio?raw=true)

[編集用のdraw.ioファイルをダウンロード（3ページ）](assets/architecture.drawio?raw=true) · [アカウント構成PNG](assets/architecture.png) · [IaC 3方式の比較PNG](assets/architecture-iac.png)

## 設計資料

| 資料 | 内容 |
|---|---|
| [要件定義](docs/REQUIREMENTS.md) | 運用で求める操作、テストゲート、停止・復旧条件 |
| [方式設計](docs/ARCHITECTURE.md) ・ [現行構成](docs/SPEC.md) | アカウント・リポジトリ・パイプラインの分け方、3方式と暗号化の比較 |
| [詳細設計](docs/DETAILED-DESIGN.md) | 要件と実装ファイルの対応、IAM、差分、再試行 |
| [初期構築](#awsへのデプロイ) ・ [配布フロー](docs/DEPLOYMENT.md) ・ [削除](#後片付けdestroy) | GitHub接続、方式別の構築、実行順、削除手順 |
| [運用設計](docs/OPERATIONS.md) | Devでの手動確認、PR、承認、障害対応と本番運用への拡張 |
| [テスト仕様](docs/TEST-SPEC.md) ・ [実機検証結果](#awsでの実機検証) | 各ゲートの合格条件、実AWSで確認した範囲、本番運用に向けた受け入れ条件 |

Preview環境、定期掃除、外部PRの隔離、本番での監視と復旧の自動化は、採用時に検討する拡張です。現行の操作は[運用設計のLab手順](docs/OPERATIONS.md#現行labの運用手順)を参照してください。

## まずAWS利用料ゼロで試す

このフォルダでPython 3.9以上を使う。AWS認証・ネットワーク・追加パッケージ不要。

```sh
python3 -B tests/test_local.py
```

アプリと基盤の単体テスト、Dev・Staging・Prodの配布後チェック、Change Setの判定、削除時の対象確認を実行します。AWS APIの応答はモックで再現します。[テスト設計と費用](docs/SPEC.md#テストの実行場所と停止条件)

### AWS Emulatorで確認できる範囲

[公式ガイド](https://docs.aws.amazon.com/emulator/latest/userguide/what-is-service.html)によると、AWS Emulatorは1インスタンスにつき1アカウント・1リージョンが前提。同じインスタンスに対してアカウントIDだけを変えても環境は分離されません。

複数のプロセスを別ポートで起動すると独立した環境を用意できます。ただし実際のOrganizations、アカウント間のAssumeRole、S3・KMSのポリシー評価を再現できるわけではありません。本サンプルの test_local.py はAWS CLIの呼び出しをモックに差し替え、テスト対象の選択と合否判定を検査します。エミュレーターを起動する処理は含みません。

## ディレクトリの読み方

```text
aws-multi-account-cicd-lab/
├── README.md             入口・検証手順
├── assets/               編集用構成図とプレビュー画像
├── docs/                 要件・方式・詳細・運用・テスト仕様・現行の構成と手順
├── example.json          架空の設定例
├── cloudformation/
│   ├── tools.yaml        ToolsのS3・KMS・CodeBuild・IAM
│   ├── target.yaml       各環境のアクション・CloudFormation・Lambda用ロール
│   ├── pipeline.yaml     CloudFormation版のパイプライン
│   └── pr-check.yaml     3方式共通のPR用CodeBuild
├── cdk/                  CDK TypeScriptの実装・依存関係
├── terraform/            Terraformのリソース・変数・provider設定
├── sample/
│   ├── infra/            基盤repoの中身。ログ基盤と単体テスト
│   └── app/              アプリrepoの中身。関数、テンプレート、単体テスト
├── scripts/              Dev手動配布、検証環境の削除、構造検査
└── tests/                AWSを使わないテスト
```

このリポジトリは配布基盤と2系統のソースをまとめた見本。実際には各sample配下の**中身**をそれぞれのrepo直下に置く。CodeBuildはルートのtemplate.jsonを読むので、このリポジトリ全体はソースに指定しない。cdkとterraformは共通のcloudformationフォルダを相対参照するため、配布基盤側ではこの位置関係を維持する。

## テンプレートの選び方

3方式は代替案。同じ環境に重ねて適用しない。パイプラインは3方式で個別に記述し、IAM・KMS・S3・CodeBuildは差異を減らすため [tools.yaml](cloudformation/tools.yaml) と [target.yaml](cloudformation/target.yaml) を共用した。まずはCloudFormation版が処理順を追いやすい。

| 方式 | 入口 | 設定・構築単位 |
|---|---|---|
| CloudFormation | [pipeline.yaml](cloudformation/pipeline.yaml) | Kindをinfra、appの順に指定。各回Toolsでtools.yaml → 3環境でtarget.yaml → Toolsでpipeline.yaml |
| CDK TypeScript | [app.ts](cdk/app.ts) | CfnIncludeとCfnPipeline。設定JSONを引数に取り、各系統5スタックを合成 |
| Terraform | [main.tf](terraform/main.tf) | aws_codepipeline と aws_cloudformation_stack。4つのprovider aliasで2系統を管理。IAMなどはCloudFormation管理 |

[設定例](example.json)は架空値。Terraformの場合はこのJSON全体を settings キーの値に置き、delivery-tools、delivery-dev、delivery-staging、delivery-prod のAWSプロファイルを使う。実値やstateはGit管理外で保護する。

### 成果物の暗号化と配布の設定

| `settings.local.json` の `artifact_encryption` | 仕組み |
|---|---|
| `aws-managed`（省略時） | AWS管理キー `aws/s3`。ToolsのCodeBuildが成果物を読み、対象環境のロールでCloudFormationにテンプレート本文を渡す。本文の上限は51,200バイト。 |
| `customer-managed` | Toolsに基盤用とアプリ用のCMKを作成。DevではクロスアカウントのCloudFormationアクションを使う。StagingとProdは既定モードと共通のCodeBuildでChange Setを処理する。 |

両方とも4アカウント構成、Dev・Stagingの自動検証、本番の手動承認を使います。設定は作成前に選びます。検証環境でモードを切り替えるときは、現在のモードでdestroyを完了してから再作成してください。[設計書](docs/SPEC.md#kmsの選択肢)

CloudFormationではToolsの出力 KeyArn を各targetに渡し、RoleArn・ArtifactBucket・KeyArn をpipelineに渡す。Repositoryは owner/repo。IAMの名前指定があるため CAPABILITY_NAMED_IAM が必要。CDKでも各targetの KeyArn は同系統のTools出力を手動で渡す。CDK利用時は各環境のbootstrapが前提。CDKとTerraformでは、[初回の順序](docs/SPEC.md#5-権限と初回の順序)に注意する。

## IaCを含むローカル検証

このディレクトリから実行。Sは専用の作業出力先。Node.js・uv・Terraformが必要。インストールにはネットワークを使う。AWS認証・デプロイは不要。

```sh
set -eu
S="$PWD/.local-check"
mkdir -p "$S"
cp cdk/package.json "$S/"
npm install --prefix "$S" --no-audit --no-fund
uv venv --allow-existing "$S/.venv"
uv pip install --python "$S/.venv/bin/python" cfn-lint==1.63.0
NODE_PATH="$S/node_modules" CDK_OUTDIR="$S/final" "$S/node_modules/.bin/tsx" cdk/app.ts example.json
"$S/.venv/bin/python" scripts/verify.py "$S"
"$S/.venv/bin/cfn-lint" cloudformation/*.yaml "$S"/infra/release.json "$S"/app/release.json
"$S/.venv/bin/cfn-lint" --ignore-checks W1028 W8003 -- "$S"/final/*.template.json
export TF_DATA_DIR="$S/.terraform"
terraform -chdir=terraform init -backend=false -lockfile=readonly
terraform fmt -check terraform
terraform -chdir=terraform validate
```

[検証スクリプト](scripts/verify.py)は同梱サンプルのコードを実行する。未レビューの外部コードでは実行しない。

| 確認項目 | 結果 |
|---|---|
| CDK 2.279.0で合成 | 2系統×5スタック |
| cfn-lint 1.63.0 | 手書きテンプレート、CDK合成テンプレート、生成成果物を検査。CDK合成済みテンプレートの暗号化条件は設定値が固定されるため、到達不能な分岐に関する警告2種を除外 |
| Terraform 1.5.7 / AWS provider 6.75.0 | fmt -check、validate成功 |
| Python標準ライブラリのみ | サンプルの単体テスト、配布前後の判定、削除処理が成功 |
| CodeBuildのbuildコマンドをローカル実行 | 2系統でrelease.json生成。組み込んだLambdaは200と Hello from Lambda を返した |
| 手書き・CDK版の構造テスト | ステージ順、Dev・Staging・ProdのVerify、成果物の共用、Prodの承認順、ロール分離を確認 |

### IaCパラメータの単体テスト

テスト用の4アカウント、リージョン、接続ARN、2リポジトリを[共通のダミー設定](tests/fixtures/iac-settings.json)で指定し、CloudFormationテンプレート、CDKの実際の合成結果、Terraformのモックplanをそれぞれ期待値と照合します。共通のブランチは `main`。暗号化は既定の `aws-managed`（明示的な成果物キーなし）と `customer-managed` の両方を検査します。

ローカルでは Node.js 24、Python 3、Terraform 1.11.4（単体テスト用）を用意します。依存関係とプロバイダーのダウンロードにはネットワークを使いますが、AWS認証・実行用のAWSプロファイル・デプロイは不要です。デプロイに必要なTerraformバージョンは変えていません。

```sh
npm ci --prefix cdk --no-audit --no-fund
python3 -m pip install PyYAML==6.0.3  # 必要に応じてvenv内で実行
bash tests/test_iac_parameters.sh
```

テンプレートrepoのPR用CodeBuildは同じコマンドを実行します。Dev・Staging・Prodの配布後テスト、本番承認の順序、成果物の受け渡しも検査します。Terraformでは、初回に基盤パイプラインだけを作る設定も検査します。CloudFormationではテンプレート内の参照や条件式をダミー入力で評価します。CDKではCloud Assemblyのアカウント・リージョンも確認します。Terraformでは隔離ディレクトリ内でAWSプロバイダーをモックし、配布パイプラインとCloudFormationスタックに渡る値を検査します。

## AWSでの実機検証

2026年12月19日、Tools・Dev・Staging・Lab Prodの4アカウントで、既定の `aws-managed`（カスタマーマネージドキーなし）を使いました。各方式で、基盤用とアプリ用の非公開リポジトリから `main` へのpushで起動しました。

| IaC | push・単体テスト | Dev・Staging配布後テスト | Prod差分・手動承認・配布後テスト | destroy |
|---|---|---|---|---|
| CloudFormation | 成功 | 成功 | 成功 | 確認済み |
| CDK（TypeScript） | 成功 | 成功 | 成功 | 確認済み |
| Terraform | 成功 | 成功 | 成功 | 確認済み |

ProdではChange Setを確認し、承認待ちの間は配布が始まらないことを確認しました。承認後に配布し、基盤はCloudFormationの出力・Export、アプリはLambdaの同期呼び出しと応答を検証しました。削除後は対象のCodePipeline、CloudFormationスタック、CodeBuildプロジェクト、成果物バケットが消えたことを確認しました。CDKの検証専用bootstrapも削除しました。`customer-managed` の確認範囲はローカルです。

PRでは、許可した開発者と検証ブランチに絞ってToolsのCodeBuildを起動しました。基盤の成功と、アプリの単体テストを意図的に失敗させた場合の失敗、修正後の成功が、それぞれGitHubの対象コミットに返ることを確認しました。必須チェックによるマージ制限と外部PRの隔離は検証範囲外です。

Terraformの初回は、基盤とアプリを同時作成するとアプリが基盤のExportより先に起動する場合があります。基盤の配布と検証の完了後にアプリを有効化する手順を実機で確認しました。

IaCで管理するのはパイプラインと配布に使うリソースです。AWSアカウント、GitHub接続・リポジトリ、承認者は事前に用意します。

## AWSへのデプロイ

**検証専用の4アカウントで、A・B・Cのどれか1方式だけを使います。** 初めてなら、追加のIaCツールが不要で基盤を先に作れるAが簡単です。実行すると課金対象のリソースができます。動作確認をローカルだけで済ませる場合は上のテストで終了してください。

### 1. 準備

- Bash、AWS CLI v2、jqを用意し、以降はリポジトリのルートから同じBashセッションで実行します。各コマンドが失敗したらそこで止めてください。
- GitHubに基盤用とアプリ用の2リポジトリを用意します。最初に `sample/infra/` の中身を基盤側のmain直下へ置きます。アプリ側の初回pushは基盤の本番承認が終わるまで待ちます。両方ともテストファイルを含めてください。
- 本番承認者にはToolsで対象の承認アクションへの `codepipeline:PutApprovalResult` と閲覧権限が必要です。GitHub接続はアカウント確認後に作成します。
- 管理用のAWS CLIプロファイルを4つ用意します。下の設定ファイルにはアカウントID、リージョン、接続ARN、各リポジトリの `owner/repo` を記入します。アクセスキーは書きません。

```bash
# 初回だけ。コピー後に実値を設定
if [[ ! -e settings.local.json ]]; then cp example.json settings.local.json; fi
```

#### AWS CLIのプロファイルを準備する

4アカウントに直接アクセスできるプロファイルがあれば、以下の `delivery-tools`、`delivery-dev`、`delivery-staging`、`delivery-prod` に対応させます。AWS OrganizationsでLabを作成し、管理アカウントのSSOから各Labの既存ロールを引き受ける場合は、次の設定を使えます。ロール名はOrganizationsの作成時に選んだ名前に合わせます。

```bash
# 管理アカウント用の既存SSOプロファイルに置き換える
SSO_PROFILE=admin-sso
aws sso login --profile "$SSO_PROFILE"
# 同じCLIに対してスマホで承認する場合は、上の代わりに次を実行
# aws sso login --profile "$SSO_PROFILE" --use-device-code --no-browser

# settings.local.json に実値を設定してから実行
(
  set -euo pipefail
  region=$(jq -er .region settings.local.json)
  identity=$(aws --profile "$SSO_PROFILE" sts get-caller-identity --query Arn --output text)
  partition=$(cut -d: -f2 <<< "$identity")
  for env in tools dev staging prod; do
    account=$(jq -er --arg env "$env" '.[$env] | select(test("^[0-9]{12}$"))' settings.local.json)
    profile="delivery-$env"
    aws configure set role_arn "arn:$partition:iam::$account:role/OrganizationAccountAccessRole" --profile "$profile"
    aws configure set source_profile "$SSO_PROFILE" --profile "$profile"
    aws configure set region "$region" --profile "$profile"
  done
)
```

この操作はローカルのAWS CLI設定に書き込みます。同名のプロファイルを既に使用している場合は上書きを避け、設定を確認してください。実アカウントID、接続ARN、プロファイル設定をリポジトリにコミットしないでください。

以下は削除時にも使う共通設定です。既存の同名リソースがある場合は作業を中止し、所有者を確認してください。

```bash
CFG=settings.local.json
export AWS_REGION="$(jq -er .region "$CFG")"
export AWS_PAGER=""
lab_aws() {
  aws --profile "delivery-$1" --region "$AWS_REGION" "${@:2}"
}
lab_check_accounts() {
  local env expected actual
  jq -e '[.tools,.dev,.staging,.prod] | unique | length == 4' "$CFG" >/dev/null || return 1
  for env in tools dev staging prod; do
    expected=$(jq -er --arg env "$env" '.[$env]' "$CFG") || return 1
    actual=$(lab_aws "$env" sts get-caller-identity --query Account --output text) || return 1
    [[ "$actual" == "$expected" ]] || { echo "接続先不一致: $env"; return 1; }
    echo "$env OK"
  done
}
lab_output() {
  local value
  value=$(lab_aws tools cloudformation describe-stacks --stack-name "Delivery-$1-Tools" \
    --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue | [0]" --output text) || return 1
  [[ -n "$value" && "$value" != None ]] || return 1
  echo "$value"
}
lab_check_accounts
```

4件のOKを確認してから進みます。検証中は設定ファイルとTerraformのstateを保持してください。

### GitHub接続の初期構築

Toolsで利用する接続を確認します。既存の接続を使う場合は所有者、対象リポジトリ、リージョンを確認してARNを控えてください。接続がなければ以下で作成します。再実行すると別の接続が作られるため、先に一覧を確認します。

```bash
lab_aws tools codeconnections list-connections --provider-type-filter GitHub \
  --query 'Connections[].{Name:ConnectionName,Status:ConnectionStatus,Arn:ConnectionArn}' \
  --output table

# 新規作成するときのみ実行し、表示されたARNを控える
lab_aws tools codeconnections create-connection --provider-type GitHub \
  --connection-name cicd-lab-github --query ConnectionArn --output text
```

CLIで作成した接続は `PENDING` です。Toolsアカウント・同じリージョンのAWSコンソールで **Developer Tools → 設定 → 接続** を開き、対象接続を選んで「保留中の接続を更新」します。GitHubにサインインしてGitHub Appのインストールまたは既存インストールを選択し、基盤用とアプリ用の2リポジトリにアクセスできるよう設定します。既存のインストールに他のリポジトリが許可されている場合は、その設定を変更する前に影響を確認してください。GitHubとの接続承認を完了します。画面の詳細は[AWS公式手順](https://docs.aws.amazon.com/dtconsole/latest/userguide/connections-create-github.html)を参照してください。

`settings.local.json` の `connection` を控えたARNに設定し、Toolsのアカウントとリージョンに一致することを確認してから状態を照会します。

```bash
connection_arn=$(jq -er .connection "$CFG")
lab_aws tools codeconnections get-connection --connection-arn "$connection_arn" \
  --query 'Connection.{Name:ConnectionName,Status:ConnectionStatus,Arn:ConnectionArn}' --output table
status=$(lab_aws tools codeconnections get-connection --connection-arn "$connection_arn" \
  --query 'Connection.ConnectionStatus' --output text)
if [[ "$status" == AVAILABLE ]]; then
  echo "接続を利用できます"
else
  echo "接続の承認が未完了です: $status" >&2
fi
```

`PENDING` の間は、CloudFormation方式では後述の `lab_cfn_deploy infra prerequisites` でToolsと対象環境のスタックまで作成できます。PR用CodeBuildとCodePipelineの作成は、GitHub Appの承認後に `AVAILABLE` を確認して再開します。途中で作ったスタックがある場合は、同じ設定で対象を確認し、CloudFormation方式の手順を再実行できます。CLIのSSOデバイス認証はAWS CLIへのサインインに使い、GitHub Appの接続承認はコンソールの接続画面で完了します。

`AVAILABLE` の接続でも、GitHub Appの対象外にある非公開リポジトリはCodePipelineから取得できず、Sourceで `No Branch [main] found` と表示される場合があります。対象リポジトリに `main` があることと、接続が使うAWS Connector for GitHubの `Repository access` に対象リポジトリが含まれることを確認します。検証のため一時的にアクセス範囲を変更する場合は、元の一覧を控えて終了後に復元します。[GitHub接続のリポジトリ選択](https://docs.aws.amazon.com/codepipeline/latest/userguide/connections-github.html)

`AVAILABLE` を確認して各方式の構築へ進みます。接続はパイプラインとは別に管理されます。検証後に接続も削除する場合は、他のパイプラインが使っていないことを確認し、対象ARNを指定して `lab_aws tools codeconnections delete-connection --connection-arn "$connection_arn"` を実行します。GitHub Appのインストール設定は別途確認します。


### PRテストとDev手動配布

PR用CodeBuildは、3方式共通のCloudFormationテンプレートでToolsに追加します。GitHub接続は対象repoの読み取りとチェック結果の書き込みが可能なものを指定します。以下の例ではログイン済みのGitHub CLIで許可ユーザーのIDを取得します。`infra` は基盤repo、`iac` はこのテンプレートrepoを指定します。

PRのテストコードは、GitHub接続を使うCodeBuildの実行環境で動きます。このサンプルは、作業ブランチに書き込める開発者を信頼できる非公開リポジトリ向けです。接続を必要なリポジトリに絞り、`AllowedActorIds` にWebhookイベントの送信者として許可するGitHubユーザーの数値IDを `|` 区切りで渡します。`HeadRefPattern` で対象の作業ブランチを絞れます。フォークのPRは別途承認を求める設定です。外部からのPRを扱う場合は、接続と結果送信を行う処理からテスト実行を分離し、テスト側に接続権限を付与しない構成にします。[GitHub App接続のIAM権限](https://docs.aws.amazon.com/codebuild/latest/userguide/connections-github-app.html) · [Webhookのフィルター](https://docs.aws.amazon.com/codebuild/latest/userguide/github-webhook.html)

```bash
pr_actor_ids=$(gh api user --jq .id) # 検証時はログイン中の自分だけを許可
lab_aws tools cloudformation deploy --stack-name Delivery-PR-app \
  --template-file cloudformation/pr-check.yaml --capabilities CAPABILITY_IAM \
  --parameter-overrides Suite=app "Repository=$(jq -er .repositories.app "$CFG")" \
    "ConnectionArn=$(jq -er .connection "$CFG")" "AllowedActorIds=$pr_actor_ids"
```

各repoの `main` ルールセットで、最初に表示されたCodeBuildのチェック `codebuild/delivery-pr-<suite>` を必須にします。GitHubはPRとチェック結果を管理し、テストコマンドはAWS上で実行します。

Devへ手動配布するときは、DevのCloudShellで対象repoの作業ディレクトリを開き、配布スクリプトと設定ファイルへのパス、対象コミットの40桁SHAを渡します。実行者にはDevスタックの変更セット作成・実行と実行ロールを渡す権限が必要です。同じDevスタックをマージ後のパイプラインも使うため、手動更新が重ならないようにします。

```bash
bash /path/to/template/scripts/deploy-dev.sh app /path/to/settings.local.json COMMIT_SHA
```

### 2A. CloudFormation

Toolsの出力を各環境へ渡し、最後にToolsにパイプラインを作ります。初回は `infra` だけ実行します。

```bash
lab_cfn_deploy() (
  set -eu
  kind=$1
  mode=${2:-all}
  [[ "$kind" == infra || "$kind" == app ]] || exit 1
  [[ "$mode" == all || "$mode" == prerequisites ]] || exit 1
  lab_check_accounts
  if [[ "$mode" == all ]]; then
    state=$(lab_aws tools codeconnections get-connection --connection-arn "$(jq -er .connection "$CFG")" \
      --query 'Connection.ConnectionStatus' --output text)
    [[ "$state" == AVAILABLE ]] || { echo "接続の承認が未完了です: $state" >&2; exit 1; }
  fi
  common=("Kind=$kind" "DevAccount=$(jq -r .dev "$CFG")" "StagingAccount=$(jq -r .staging "$CFG")"
          "ProdAccount=$(jq -r .prod "$CFG")" "ConnectionArn=$(jq -r .connection "$CFG")")
  lab_aws tools cloudformation deploy --stack-name "Delivery-$kind-Tools" \
    --template-file cloudformation/tools.yaml --capabilities CAPABILITY_NAMED_IAM \
    --parameter-overrides "${common[@]}" "ArtifactEncryption=$(jq -r '.artifact_encryption // "aws-managed"' "$CFG")" \
    --no-fail-on-empty-changeset
  key=$(lab_output "$kind" KeyArn)
  role=$(lab_output "$kind" RoleArn)
  bucket=$(lab_output "$kind" ArtifactBucket)
  for stage in Dev Staging Prod; do
    env=$(echo "$stage" | tr '[:upper:]' '[:lower:]')
    lab_aws "$env" cloudformation deploy --stack-name "Delivery-$kind-$stage" \
      --template-file cloudformation/target.yaml --capabilities CAPABILITY_NAMED_IAM \
      --parameter-overrides "Kind=$kind" "Environment=$env" "KeyArn=$key" \
        "ToolsAccount=$(jq -r .tools "$CFG")" --no-fail-on-empty-changeset
  done
  [[ "$mode" == prerequisites ]] && exit 0
  lab_aws tools cloudformation deploy --stack-name "Delivery-$kind-Pipeline" \
    --template-file cloudformation/pipeline.yaml --no-fail-on-empty-changeset \
    --parameter-overrides "Kind=$kind" "DevAccount=$(jq -r .dev "$CFG")" \
      "ConnectionArn=$(jq -r .connection "$CFG")" "KeyArn=$key" "RoleArn=$role" \
      "ArtifactBucket=$bucket" "Repository=$(jq -r ".repositories.$kind" "$CFG")"
)
# 接続が PENDING の間に前提リソースだけ作成する場合
# lab_cfn_deploy infra prerequisites
# 接続が AVAILABLE になってから実行
lab_cfn_deploy infra
```

次は「3. 動作確認」へ進みます。アプリ側は同じ関数で `lab_cfn_deploy app` を実行します。

### 2B. CDK

Node.js、npm、CDK v2 CLIを用意します。各環境が未bootstrapの場合のみ、各プロファイルで `cdk bootstrap aws://ACCOUNT_ID/REGION --profile delivery-dev` のように対象を置き換えて実行します。既存の共有bootstrapは変更しません。

```bash
npm install --prefix cdk
CDK_APP="./cdk/node_modules/.bin/tsx cdk/app.ts $CFG"
cdk list --app "$CDK_APP"
lab_cdk_deploy() (
  set -eu
  kind=$1
  [[ "$kind" == infra || "$kind" == app ]] || exit 1
  lab_check_accounts
  cdk deploy --app "$CDK_APP" --profile delivery-tools --exclusively "Delivery-$kind-Tools"
  key=$(lab_output "$kind" KeyArn)
  for stage in Dev Staging Prod; do
    env=$(echo "$stage" | tr '[:upper:]' '[:lower:]')
    cdk deploy --app "$CDK_APP" --profile "delivery-$env" --exclusively \
      "Delivery-$kind-$stage" --parameters "Delivery-$kind-$stage:KeyArn=$key"
  done
  cdk deploy --app "$CDK_APP" --profile delivery-tools --exclusively "Delivery-$kind-Pipeline"
)
lab_cdk_deploy infra
```

各スタックの差分とIAM変更を確認します。次は「3. 動作確認」へ進み、アプリ側では `lab_cdk_deploy app` を実行します。

### 2C. Terraform

Terraform 1.5以上を使います。ローカル検証で設定した一時的なTF_DATA_DIRを解除します。初回はローカルstateを使用する例です。既存のstateや別のworkspaceがある場合は混在させないでください。

```bash
unset TF_DATA_DIR
lab_check_accounts
jq '{settings: .}' "$CFG" > terraform/lab.auto.tfvars.json
terraform -chdir=terraform init
terraform -chdir=terraform plan -var='enable_app_pipeline=false' -out=deploy.tfplan
# 4アカウントの対象と変更内容を確認してから適用
terraform -chdir=terraform apply deploy.tfplan
```

初回は基盤パイプラインと、アプリ用も含む共通の配布リソースを作ります。まず「3. 動作確認」の手順1〜2を完了し、3環境で基盤の `DeliveryLogGroup` 出力が存在することを確認します。次に次のplanでアプリパイプラインを有効にします。

```bash
terraform -chdir=terraform plan -var='enable_app_pipeline=true' -out=app-pipeline.tfplan
# アプリのパイプラインが追加されることを確認してから適用
terraform -chdir=terraform apply app-pipeline.tfplan
```

CodePipelineはパイプライン作成時に初回実行を開始する場合があります。基盤より先にアプリが実行されると、ログ基盤のExportが存在せずLambdaのデプロイは失敗します。既存環境を更新するときは、現在の有効化状態に対応する値でplanを作り、意図しないパイプライン削除がないことを確認します。

### 3. 動作確認

1. ToolsのCodePipelineで `delivery-infra` を開き、Source → Build → Dev → Staging の成功を確認。Dev・StagingではPublishの後にVerifyが走ります。
2. ProdのPlanログとChange Set、コミット、Stagingのテスト結果を確認してApproveを承認します。ProdのPublishとVerifyが成功し、3環境で `delivery-infra` の出力に `DeliveryLogGroup` があることを確認します。
3. 基盤完了後にアプリパイプラインを準備します。A・Bでは上記のapp用コマンドを実行し、Cではアプリパイプラインを有効にします。その後、`sample/app/` の中身をアプリrepoのmain直下へpushして起動を確認します。
4. `delivery-app` のDevとStagingでLambdaの確認が成功し、Prodで承認待ちになることを確認します。承認後、ProdのPublishとVerifyが成功することを確認します。却下の試験ではProdを更新せずに停止します。

```bash
for kind in infra app; do
  lab_aws tools codepipeline get-pipeline-state --name "delivery-$kind" \
    --query 'stageStates[].[stageName,latestExecution.status]' --output table
done
```

## 後片付け（destroy）

**この手順は検証データを削除します。** サンプル専用の環境だけが対象です。共有リソース、AWSアカウント、OUは対象外です。別セッションでは「1. 準備」の共通設定を再実行し、CDKではCDK_APPも再設定します。

PR用スタックを作った場合は、PR用ビルドの完了を確認し、ToolsのCloudFormationで作成した `Delivery-PR-app`、`Delivery-PR-infra`、`Delivery-PR-iac` を削除します。PR用スタックは別管理です。

### 一括で片付ける場合（推奨）

[cleanup.py](scripts/cleanup.py) はPython 3.9以上とAWS CLI v2を使います。リポジトリ直下の `settings.local.json` とデプロイ時の4プロファイルを用意します。両方のrepoへのpushを止め、実行中の処理が終わるまで待ち、承認待ちは却下してください。消したくないログや成果物は先に退避します。

構築した方式に合う方を1つだけ実行してください。最初は読み取り専用で、接続先、スタックID、バケット名、KMSキーIDなどを表示します。

```sh
# CloudFormation または CDK
python3 scripts/cleanup.py stacks

# Terraform の場合はこちら
python3 scripts/cleanup.py terraform
```

配布基盤を残して、各環境のLambdaとログ基盤だけ消す場合は `--workloads-only` を追加します。次にパイプラインを実行すると再作成されます。配布基盤の継続費用は利用状況に応じて発生します。

一覧を確認して削除する場合だけ、同じコマンドに `--execute` を付けます。例は `python3 scripts/cleanup.py stacks --execute` です。表示された `DELETE <ToolsアカウントID>` を入力するまで削除は始まりません。

- **CloudFormation / CDK** は両方式ともCloudFormation APIで対象のスタックIDを指定して削除します。CDKToolkitは対象外です。
- **Terraform** は適用時のstate・変数ファイル・初期化済みの作業ディレクトリを使います。TF_DATA_DIRを解除してください。実行モードでは確認前に削除計画を生成し、対象ARNと操作が一致した場合のみ承認後に適用します。計画は一時ファイルです。
- アプリ → ログ基盤 → 配布基盤の順に片付けます。成功したら手順4に進みます。**手順1〜3の重複実行は不要です。**
- 旧テンプレート、想定外のリソース、接続先の不一致、処理中のパイプラインなどを検出すると停止します。削除途中の失敗は元に戻りません。スタックイベントと残存リソースを確認し、必要に応じて以下の手動手順を使います。実行中に新たなpushが入らないようにしてください。

スクリプト自体のテストは `python3 -B tests/test_cleanup.py` で実行できます。AWSに接続せず、疑似応答で対象の照合と削除順序を確認します。

### 1. 手動の場合は更新を止め、削除対象を記録

両repoへのpushを止め、Toolsで両パイプラインの実行中・待機中の処理がないことを確認します。承認待ちは却下し、進行中のCloudFormation更新は完了を待ちます。必要なログや成果物を事前に退避し、次の出力を安全な場所に控えます。初回作成のChange Setが承認前に止まると、対象スタックが `REVIEW_IN_PROGRESS` になる場合があります。自動削除が所有リソースを照合できず停止したときは、Change Set名とアカウントを照合して手動手順で消します。

```bash
lab_check_accounts
for kind in app infra; do
  lab_output "$kind" ArtifactBucket
  lab_output "$kind" KeyArn
done
```

### 2. 各環境のアプリ → ログ基盤を削除（全方式共通）

パイプラインが作ったスタックはCDKやTerraformの管理対象外です。Lambdaがログ基盤のExportを参照しているのでアプリから消します。スタックが存在しない場合は該当行を省きます。アクセス拒否や削除失敗は解決してから続けてください。

```bash
lab_delete_stack() {
  lab_aws "$1" cloudformation delete-stack --stack-name "$2" &&
    lab_aws "$1" cloudformation wait stack-delete-complete --stack-name "$2"
}
# devで確認後、staging、prodでも対象を確認して繰り返す
env=dev
lab_aws "$env" cloudformation describe-stacks --stack-name delivery-app
lab_delete_stack "$env" delivery-app
lab_delete_stack "$env" delivery-infra
```

### 3. 配布基盤を削除（構築した方式だけ）

各環境で上記の削除が完了してから進みます。実行ロールを先に消すと、ワークロードの削除に失敗する場合があります。

**A. CloudFormation** — 手順2の関数を使います。

```bash
kind=app  # 完了後に infra に変更して同じ順で実行
lab_delete_stack tools "Delivery-$kind-Pipeline"
lab_delete_stack dev "Delivery-$kind-Dev"
lab_delete_stack staging "Delivery-$kind-Staging"
lab_delete_stack prod "Delivery-$kind-Prod"
lab_delete_stack tools "Delivery-$kind-Tools"
```

**B. CDK** — パイプラインを先に削除し、Toolsの出力への参照を解除します。確認画面でアカウントと対象名を照合してください。

```bash
kind=app  # 完了後に infra に変更して同じ順で実行
cdk destroy --app "$CDK_APP" --profile delivery-tools --exclusively "Delivery-$kind-Pipeline"
cdk destroy --app "$CDK_APP" --profile delivery-dev --exclusively "Delivery-$kind-Dev"
cdk destroy --app "$CDK_APP" --profile delivery-staging --exclusively "Delivery-$kind-Staging"
cdk destroy --app "$CDK_APP" --profile delivery-prod --exclusively "Delivery-$kind-Prod"
cdk destroy --app "$CDK_APP" --profile delivery-tools --exclusively "Delivery-$kind-Tools"
```

**C. Terraform** — 適用時のstate・プロファイル・変数ファイルを使います。削除対象がこの検証のものだけであることを確認します。

```bash
terraform -chdir=terraform state list
terraform -chdir=terraform plan -destroy -out=destroy.tfplan
# 削除計画を確認し、問題がなければその計画を実行
terraform -chdir=terraform apply destroy.tfplan
terraform -chdir=terraform state list
```

### 4. 自動削除の結果を確認

3方式とも [Toolsテンプレート](cloudformation/tools.yaml) を共有します。手順2のワークロード削除は引き続き必要です。

| 対象 | Toolsスタック削除時の動作 | 確認先 |
|---|---|---|
| 成果物S3 | 専用Lambdaが現行・過去バージョンと削除マーカーを空にし、CloudFormationがバケットを削除 | ToolsのS3で控えたバケット名がないこと |
| KMS（customer-managed） | [PendingWindowInDays](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-kms-key.html) を7日に設定。削除待ち中は復号不可 | ToolsのKMSで控えたキーが PendingDeletion になり、削除予定日が表示されること |
| ビルド・テスト・配布・削除処理のログ | 専用ロググループも削除。稼働中の保持期間は7日 | ToolsのCloudWatch Logs |

**削除失敗時** はスタックイベントと削除用Lambdaのログを確認します。停止中の書き込みが再開していないか、権限不足やオブジェクトロックがないかを確認し、原因を解消してから削除を再試行します。大量のバージョンがあり処理時間を超えた場合も、残った分から再試行できます。KMSの削除予約にはスタック操作主体の `kms:ScheduleKeyDeletion` 権限が必要です。

**旧版からの移行** では、旧テンプレートで作ったスタックをそのまま削除すると従来のRetain設定が適用されます。新しい設定を使うには先にToolsスタックを更新してください。既存のCodeBuildロググループと名前が衝突する場合は、必要なログを退避し、検証専用であることを確認してから整理してください。既にスタックから切り離されたバケットや鍵は自動削除されません。

CodeConnections、GitHubリポジトリ、共有のCDKToolkit、アカウント、OUは削除対象外です。手元のplan・state・変数ファイルには実値が入るため公開しないでください。
