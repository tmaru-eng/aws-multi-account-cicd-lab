# CI/CD方式設計

[要件定義](REQUIREMENTS.md) · [詳細設計](DETAILED-DESIGN.md) · [運用設計](OPERATIONS.md) · [テスト仕様](TEST-SPEC.md)

対象はGitHubをソースとしてAWSで実行する、小規模なマルチアカウント配信基盤。現行テンプレートを出発点にした目標構成を示す。[現行の設計とAWSアイコン付き構成図](SPEC.md)

```mermaid
flowchart LR
  feature["GitHub 作業ブランチ"] --> preview["Dev内の一時環境"]
  feature --> pr["PR"]
  pr --> ci["Tools / CodeBuild PR検査"]
  ci --> main["mainへマージ"]
  main --> build["Tools / CodePipeline・CodeBuild"]
  build --> dev["共有Dev / 配布・疎通"]
  dev --> stg["Staging / 差分・配布・システムテスト"]
  stg --> gate["Prod差分・手動承認"]
  gate --> prod["Prod / 配布・疎通・監視"]
  ops["Dev専用ジョブ / 手動・定期"] --> preview
  ops --> dev
```

## 分割する境界

| 観点 | 初期構成 | 選定理由 |
|---|---|---|
| アカウント | Tools、Dev、Staging、Prod | 配布操作・権限・データを隔離し、組織側で環境別の制約を適用できる |
| リポジトリ | 独立更新する基盤とアプリを分ける。小規模で同時変更するなら一つ | 責任者とリリース周期に合わせる |
| ブランチ | 短命の作業ブランチと保護されたmain | PR検査の結果を確認し、マージされたコードからリリースを作る |
| パイプライン | 独立したリリース単位ごとにToolsで1本 | 1回作った成果物を順番に昇格させる |
| ジョブ | PR検査、Dev専用操作、リリースの実行権限を分離 | PRコードとDevの操作から本番へ昇格できる経路を制限する |

CodePipelineは順序・成果物・承認を管理する。CodeBuildはビルド、テスト、差分評価や配布コマンドを実行する。対象アカウントの専用ロールを引き受け、CloudFormationには対象環境の実行ロールを渡す。運用上の設定差は設定値で管理する。成果物の保管と暗号化は[現行の選択肢](SPEC.md#kmsの選択肢)を参照する。

## IaC方式

| 構築方式 | 配信基盤の管理 | サンプルワークロードの配布 |
|---|---|---|
| CloudFormation | YAMLとスタック | CloudFormation |
| CDK | TypeScriptと合成したCloudFormation | CloudFormation |
| Terraform | Terraform stateとAWSリソース。一部で共通CloudFormationテンプレートを利用 | CloudFormation |

ワークロードをTerraformで管理する拡張では、環境別state、排他、保存planの保護と承認済みplanの適用を設計する。パイプライン基盤のTerraformテストと、ワークロードのplan検査はそれぞれ別の確認である。
