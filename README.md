# GitHub → AWS CodePipeline の3環境テンプレート

GitHubのmainから1回だけビルドし、Dev・Stagingで自動検証した成果物を手動承認後にProdへ配布するサンプルです。CloudFormation・CDK・Terraformの3方式を比較できます。AWSへのデプロイは未検証です。

![アカウント構成と成果物の経路](architecture.svg)

**[設計書を読む（構成図・比較表・承認と障害時の流れ）](SPEC.md)**

基盤とLambdaを独立してリリースする例。2リポジトリのmainを起点に、同型のパイプラインを2本作る。各パイプラインは1回ビルドし、DevとStagingへ自動配布、本番のみ手動承認。次に決めるのは、基盤とアプリを別々に承認したいかどうか。常に同時なら設計書のA案で簡略化できる。

[pushから各環境へのデプロイとIAMロールを図で追う](DEPLOYMENT.md)

[4アカウントの構成図](architecture.svg) ・ [KMSの選択肢とアカウント名](SPEC.md#名前の付け方)

## まずAWS利用料ゼロで試す

このフォルダでPython 3.9以上を使う。AWS認証・ネットワーク・追加パッケージ不要。

```sh
python3 -B test_local.py
```

アプリ2件と基盤1件の単体テスト、デプロイ後の判定7件を実行する。3つのテスト群がすべてOKなら成功。後者は本番指定の拒否、異常応答による停止も確認する。実際のAWS呼び出しはモックに置き換えるため、IAMや実環境の疎通確認にはならない。[テスト設計と費用](SPEC.md#テストの実行場所と停止条件)を参照。

### AWS Emulatorで確認できる範囲

[公式ガイド](https://docs.aws.amazon.com/emulator/latest/userguide/what-is-service.html)によると、AWS Emulatorは1インスタンスにつき1アカウント・1リージョンが前提。同じインスタンスに対してアカウントIDだけを変えても環境は分離されません。

複数のプロセスを別ポートで起動すると独立した環境を用意できます。ただし実際のOrganizations、アカウント間のAssumeRole、S3・KMSのポリシー評価を再現できるわけではありません。本サンプルの test_local.py はAWS CLIの呼び出しをモックに差し替え、テスト対象の選択と合否判定を検査します。エミュレーターを起動する処理は含みません。

## ディレクトリの読み方

```text
aws-multi-account-cicd-lab/
├── README.md             入口・検証手順
├── architecture.svg      アカウントと成果物の経路
├── SPEC.md               構成比較と設計判断
├── DEPLOYMENT.md         実行順・クロスアカウント権限・テスト範囲
├── example.json          架空の設定例
├── cloudformation/
│   ├── tools.yaml        ToolsのS3・KMS・CodeBuild・IAM
│   ├── target.yaml       各環境のアクション・CloudFormation・Lambda用ロール
│   └── pipeline.yaml     CloudFormation版のパイプライン
├── cdk/                  CDK版のapp.jsとpackage.json
├── terraform/            Terraform版のmain.tfとproviderロックファイル
├── sample/
│   ├── infra/            基盤repoの中身。ログ基盤と単体テスト
│   └── app/              アプリrepoの中身。関数、テンプレート、単体テスト
├── test_local.py         AWSを使わないテスト
└── verify.py             ローカルの構造検査とサンプル実行
```

このリポジトリは配布基盤と2系統のソースをまとめた見本。実際には各sample配下の**中身**をそれぞれのrepo直下に置く。CodeBuildはルートのtemplate.jsonを読むので、このリポジトリ全体はソースに指定しない。cdkとterraformは共通のcloudformationフォルダを相対参照するため、配布基盤側ではこの位置関係を維持する。

## テンプレートの選び方

3方式は代替案。同じ環境に重ねて適用しない。パイプラインは3方式で個別に記述し、IAM・KMS・S3・CodeBuildは差異を減らすため [tools.yaml](cloudformation/tools.yaml) と [target.yaml](cloudformation/target.yaml) を共用した。まずはCloudFormation版が処理順を追いやすい。

| 方式 | 入口 | 設定・構築単位 |
|---|---|---|
| CloudFormation | [pipeline.yaml](cloudformation/pipeline.yaml) | Kindをinfra、appの順に指定。各回Toolsでtools.yaml → 3環境でtarget.yaml → Toolsでpipeline.yaml |
| CDK JavaScript | [app.js](cdk/app.js) | CfnIncludeとCfnPipeline。設定JSONを引数に取り、各系統5スタックを合成 |
| Terraform | [main.tf](terraform/main.tf) | aws_codepipeline と aws_cloudformation_stack。4つのprovider aliasで2系統を管理。IAMなどはCloudFormation管理 |

[設定例](example.json)は架空値。Terraformの場合はこのJSON全体を settings キーの値に置き、delivery-tools、delivery-dev、delivery-staging、delivery-prod のAWSプロファイルを使う。実値やstateはGit管理外で保護する。

CloudFormationではToolsの出力 KeyArn を各targetに渡し、RoleArn・ArtifactBucket・KeyArn をpipelineに渡す。Repositoryは owner/repo。IAMの名前指定があるため CAPABILITY_NAMED_IAM が必要。CDKでも各targetの KeyArn は同系統のTools出力を手動で渡す。CDK利用時は各環境のbootstrapが前提。CDKとTerraformは両系統の定義を同時に作るため、[初回の順序](SPEC.md#5-権限と初回の順序)に注意する。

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
NODE_PATH="$S/node_modules" CDK_OUTDIR="$S/final" node cdk/app.js example.json
"$S/.venv/bin/python" verify.py "$S"
"$S/.venv/bin/cfn-lint" cloudformation/*.yaml "$S"/final/*.template.json "$S"/infra/release.json "$S"/app/release.json
export TF_DATA_DIR="$S/.terraform"
terraform -chdir=terraform init -backend=false -lockfile=readonly
terraform fmt -check terraform
terraform -chdir=terraform validate
```

[検証スクリプト](verify.py)は同梱サンプルのコードを実行する。未レビューの外部コードでは実行しない。

| 確認項目 | 結果 |
|---|---|
| CDK 2.279.0で合成 | 2系統×5スタック |
| cfn-lint 1.63.0 | 手書き3、合成10、生成成果物2が通過 |
| Terraform 1.5.7 / AWS provider 6.75.0 | fmt -check、validate成功 |
| Python標準ライブラリのみ | 単体3件・デプロイ後の判定7件が成功 |
| CodeBuildのbuildコマンドをローカル実行 | 2系統でrelease.json生成。組み込んだLambdaは200と Hello from Lambda を返した |
| 手書き・CDK版の構造テスト | ステージ順、Dev・StagingのVerify、成果物の共用、Prodの承認順、ロール分離を確認 |

Terraformのplan・apply、GitHub接続、AWS上のビルド・権限・実際の承認と更新は未検証。IaCにアカウントや接続、GitHubリポジトリ、承認者の作成は含まない。
