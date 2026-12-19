# Devの手動検証から本番リリースまで

![AWSでのPRテストと本番リリース](../assets/release-flow.png)

[編集用の構成図](../assets/release-flow.drawio?raw=true) · [設計書](SPEC.md) · [構築・削除手順](../README.md)

## マージ前

- 開発者は作業ブランチのコミットSHAを指定し、DevのCloudShellから [Dev専用スクリプト](../scripts/deploy-dev.sh) を実行する。スクリプトは現在のAWSアカウントと設定のDevアカウントを照合し、DevのCloudFormationスタックを更新する。開発者は実環境で機能を操作して確認する。
- `main` 宛てPRの作成・更新・再オープンは、ToolsのCodeBuildでテストを起動する。基盤・アプリは各repo直下の単体テストを実行し、テンプレートrepoはビルド定義からCDKの型チェック、IaC構造テスト、Terraformのモックテストを実行する。結果はGitHubに返る。GitHubのルールセットでCodeBuildのチェックをマージ必須にする。 [PR用テンプレート](../cloudformation/pr-check.yaml) · [テンプレートrepoのbuildspec](../buildspec.yml)
- PR用CodeBuildロールは、接続と専用ログに必要な権限を持つ。配布ロールの権限はリリースパイプラインに付与する。Webhookは明示されたGitHubユーザーIDと対象ブランチを照合し、フォークからのPRにはコメント承認を求める。

## マージ後

| 順序 | ステージ | 処理 |
|---|---|---|
| 1 | Source → Build | Toolsで `main` の更新を受け、マージ済みのコードを単体テストし、`release.json` を成果物として保存する |
| 2 | Dev | Devのスタックを更新し、Lambdaまたはログ基盤を疎通確認する |
| 3 | Staging | Stagingの現行スタックに対するChange Setを作る。削除や置換の可能性がある変更は停止する。通過したChange Setを適用し、配布後に実環境のテストを実行する |
| 4 | Prod Plan | Stagingのテスト成功後、同じ成果物でProdの現行スタックに対するChange Setを作る。Stagingと同じ差分チェックを行う |
| 5 | Prod Approve → Publish | 承認者は対象コミット、Stagingのテスト結果、Prod Planのログを確認する。承認後に、その実行の `release-<PipelineExecutionId>` を適用する |
| 6 | Prod Verify | 配布が成功した後、対象Lambdaの同期呼び出しまたは基盤スタックのExportを確認する |

変更がゼロの場合は適用をスキップし、後続のテストに進む。変更セットは環境ごとのCloudFormationスタックとの差分で、スタック外の変更や実リソースのドリフト検出は別途扱う。削除・置換が意図した変更なら、本番向けの移行手順を別途レビューする。

サンプルのシステムテストは、Stagingへ配布したLambdaの同期呼び出しと応答確認、またはログ基盤のExport確認。APIやDBを持つアプリでは、実際の利用経路を通すテストをStagingのVerifyに追加する。失敗すると後続の本番準備を開始しない。 [検証用CodeBuild](../cloudformation/tools.yaml)

## アカウント間の権限

StagingとProdは両暗号化モードで、Toolsの配布専用CodeBuildがS3の成果物を読み、対象アカウントの配布ロールを引き受ける。CloudFormationには対象環境の実行ロールを渡す。Change Setの作成と適用は別アクションで、実行IDから名前を決める。

Devの `customer-managed` ではCodePipelineのCloudFormationアクションが対象ロールを引き受けて配布する。既定の `aws-managed` ではToolsのCodeBuildからテンプレート本文を渡す。Staging・ProdのChange Setと既定のDev配布は、本文の上限51,200バイトを使う。

テスト用のCodeBuildロールはDev・Staging・Prodのテスト専用ロールを引き受ける。アプリは対象LambdaのInvoke、基盤は対象スタックの照会だけを許可する。Prodで承認する人には、対象承認アクションへの許可とテスト・差分の閲覧権限を付ける。
