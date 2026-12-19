# GitHub と AWS CodePipeline による3環境へのリリース設計書

対象は1サービス、1リージョン。[AWSでの実機検証結果](../README.md#awsでの実機検証)

[pushから各環境へのデプロイとIAMロールを図で追う](DEPLOYMENT.md)

## 1. まず決めること

**基盤とアプリを別の日に本番へ出したいか。** これがパイプラインの本数を決める一番の判断材料になる。

同じチームが小さなLambdaとログ設定を毎回まとめて出すなら、1リポジトリ・1パイプラインで十分。基盤変更を保留しながらアプリの修正だけを本番へ出したいなら、2本に分ける。今回は両方の流れを確認できるよう、**2本を同じテンプレートから作る案**を見本にした。環境は各パイプライン内のステージとして扱う。

| 案 | GitHub | CodePipeline | 本番承認の単位 | 向いている状況・注意点 |
|---|---|---|---|---|
| A　最小構成 | 1 repo | 1本 | 基盤とアプリの1リリース | 同じ担当者・同じ周期。まとめて検証しやすい。片方だけの差し戻しは難しい |
| **B　今回の見本** | 基盤用とアプリ用 | 2本 | 基盤またはアプリ | 権限・リリース日を分けられる。初回と依存変更時は順序管理が必要 |
| C　環境別 | 1 repoでも可 | 3本 | 本番用の実行ごと | 環境ごとに運用主体が違う場合。各環境が同じ成果物を受け取る仕組みと追跡が必要 |

3環境を3アカウントに分けても、パイプラインを3本にする必要はない。Aなら各環境のDeployで基盤→アプリを順番に更新する。Cなら最初にビルドした成果物のバージョンとコミットIDを後続に渡す。各環境で main の最新を取り直すと、検証したものと本番の内容が変わり得る。

## 2. 採用案の全体像

[4アカウントへの配布経路とKMSの選択肢（AWSアイコン、編集用draw.io）](../assets/architecture.drawio)

### 名前の付け方

検証用の4アカウントは Root → Lab OU にまとめる。管理アカウントはこの4つに含めない。AWSの表示名とTerraformのローカルプロファイル名は別の設定。プロファイルの接続先はデプロイ前に確認する。

| AWS表示名の例 | Terraformのプロファイル名 | 用途 |
|---|---|---|
| lab-tools | delivery-tools | パイプライン・ビルド・テスト・成果物 |
| lab-dev | delivery-dev | 開発用の自動更新 |
| lab-staging | delivery-staging | 本番前の検証 |
| lab-prod | delivery-prod | 手動承認後の更新を試す本番相当の環境 |

### KMSの選択肢

決め手は**誰がS3の成果物を読むか**。アカウントをまたぐSTSの利用自体にカスタマー管理キーが必要なわけではない。

| 案 | 成果物を読む主体 | キーの基本料金の目安 | 実装状況 |
|---|---|---|---|
| A　標準のクロスアカウントアクション | 各環境のアクションロール | 2本で月約2米ドル | `customer-managed`。3方式共通 |
| B　配布処理をToolsで実行 | Toolsの配布専用CodeBuild | AWS管理キーの保管料なし | `aws-managed`（検証用の既定値）。3方式共通 |
| ローカル | 手元のPython | AWS利用料ゼロ | 実装済み。実際のIAMと疎通は対象外 |

**customer-managed** では [AWSのクロスアカウント手順](https://docs.aws.amazon.com/codepipeline/latest/userguide/pipelines-create-cross-account.html)に従い、Toolsでカスタマー管理キーを使う。既存の2本は基盤とアプリを分離する設計判断。単にEncryptionKeyを消すだけではクロスアカウントの復号は成立しない。短期間だけなら、月額を30日で割った概算で2本・24時間の基本料は約0.07米ドル。他サービスの料金は別。

**aws-managed** では [CodePipelineの標準暗号化](https://docs.aws.amazon.com/codepipeline/latest/userguide/S3-artifact-encryption.html)でAWS管理キーの `aws/s3` を使う。KMSの利用は続く。ToolsでReleaseを読み込んでから、専用の配布処理が環境ごとのロールを引き受けてCloudFormationの[TemplateBody](https://docs.aws.amazon.com/AWSCloudFormation/latest/APIReference/API_CreateStack.html)を渡す。本文は51,200バイトまで。現在のインラインLambdaのような小さな例向け。同一テンプレートの再配布は成功扱いとし、更新失敗はパイプラインに伝える。CloudFormationの完了を待って次へ進む。テスト用と配布用の権限は分離し、ProdのChange Setは承認前に作成し、承認後に適用する。

**KMSを一切使いたくない場合**は、今回のローカルテストが最も簡単。AWSで同じCodePipelineの成果物経路を保ちつつKMSを完全に外す案は採用していない。[KMS料金](https://aws.amazon.com/kms/pricing/)ではAWS管理キーの保管料とAPIリクエスト料金を区別する。

### リリース順序

```mermaid
flowchart TB
  Gi["GitHub / infra / main"] --> I
  Ga["GitHub / app / main"] --> A
  subgraph Tools["Tools アカウント"]
    I["基盤パイプライン<br/>取得 → 単体テスト・パッケージ"]
    A["アプリパイプライン<br/>取得 → 単体テスト・パッケージ"]
  end
  subgraph D["Dev アカウント"]
    ID["ログ基盤を自動更新"]
    AD["Lambda を自動更新"]
  end
  subgraph S["Staging アカウント"]
    IS["ログ基盤を自動更新"]
    AS["Lambda を自動更新"]
  end
  I --> ID -->|ToolsでDev検証成功| IS -->|ToolsでStaging検証成功| IP{"基盤の本番承認"}
  A --> AD -->|ToolsでDev検証成功| AS -->|ToolsでStaging検証成功| AP{"アプリの本番承認"}
  subgraph P["Production アカウント"]
    IL["ログ基盤を更新"]
    AL["Lambda を更新"]
  end
  IP -->|承認| IL
  AP -->|承認| AL
  IP -->|却下・期限切れ| X["該当する実行を停止"]
  AP -->|却下・期限切れ| X
```

この図はアカウントとパイプラインの関係を示す。PRテスト、Devの手動配布、StagingとProdの差分確認を含む実行順は[リリースフロー](DEPLOYMENT.md)を参照。Terraformの初回適用は `enable_app_pipeline=false` で基盤を先に配布し、本番で基盤が完了したあとに `true` でアプリ用を作る。

### アカウントの境界

Tools・Dev・Staging・Prodは個別のAWSアカウント。Lab OUは4アカウントを束ね、組織のポリシーを管理する単位。権限とワークロードの分離は各アカウントで行う。パイプラインが引き受けるロールは配布先と処理に応じた専用ロールで、コンソールに入る人のIAM Identity Centerの割り当ては別に管理する。

基盤とアプリの各パイプラインは、自分のGitHubリポジトリのmainから作った成果物をDev、Staging、Prodへ順に昇格させる。環境差はAWSアカウントと設定値で表現する。本番への昇格は手動承認を条件とする。

| アカウント | 配置するもの | 分ける理由 |
|---|---|---|
| Tools | CodeConnections、CodePipeline、CodeBuild、成果物S3、KMS | 配布権限とビルドを開発環境から隔離する。Organizationsの管理アカウントとは分ける |
| Dev | 開発用Lambda・ログ | 頻繁な更新や失敗の影響を限定 |
| Staging | 本番前の確認用Lambda・ログ | 開発中の手作業と受け入れ確認を分ける |
| Production | 本番用Lambda・ログ | 本番権限、監査、障害の範囲を分ける |

[AWS Organizations の推奨事項](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_best-practices.html)は本番と開発・テストの分離を推奨している。4アカウントは今回の設計判断。小規模ならDevとStagingの同居も候補だが、今回のコードは異なる4アカウントが前提。同居させるなら固定名・Export名の衝突を解消し、権限境界を再設計する。

## 3. GitHubと変更の流し方

| 選択肢 | 利点 | 注意点 |
|---|---|---|
| 1 repo・1 main | 1つのPRで基盤とアプリをレビューできる | 2本に分ける場合はパスフィルターと共通ファイル変更時の起動順が必要 |
| **2 repo・各1 main** | リポジトリ権限と起動条件が単純 | 互換性がない変更は複数PRに分ける |
| dev / staging / prod の長期ブランチ | 環境ごとにソースを固定できる | マージ漏れ・差分の追跡・再ビルドが増える |
| 環境ごとに別repo | 管理者を完全に分離できる | 同じコードを複製する負担が大きい |

見本では各repoで短命な feature ブランチ → PR → main。mainへの直接pushを制限し、レビューとテストを必須にする運用を推奨。GitHub設定そのものは未作成。環境差はアカウントとリージョン、必要に応じてパラメータで表現する。

- **基盤repo** は [sample/infra](../sample/infra) の中身をルートに置く。CloudWatch Logsのロググループと保持期間14日を管理する。14日は見本の値。
- **アプリrepo** は [sample/app](../sample/app) の中身をルートに置く。Lambda関数とPythonコードを管理し、同じ環境の基盤が公開するロググループ名を参照する。外部公開エンドポイントは作らない。
- **配布基盤** はこのフォルダのIaCで初期構築する。アカウントやパイプライン自体を更新する権限をアプリに渡さない。初期構築用の第3のパイプラインは設けない。

## 4. 1回の変更で起きること

| 順序 | 処理 | 成功条件 |
|---|---|---|
| 1 Source | CodeConnectionsで対象repoのmainを取得 | ソースとコミットIDを取得できる |
| 2 Build | ToolsのCodeBuildで単体テストを通してからJSONを読み、基盤のリソース種別またはPython構文を検査。Lambdaはコードをテンプレートに埋め込む | release.json が生成される |
| 3 Dev | CloudFormationでスタックを作成または更新 | 更新後にToolsのVerifyが成功する |
| 4 Staging | Change Setで差分をチェックし、同じReleaseを適用 | 変更が許可範囲内で、配布後のVerifyが成功する |
| 5 Prod・順序1 | 本番のChange Setを作り、削除・置換の可能性を検査 | 差分チェック成功 |
| 6 Prod・順序2 | 人がコミットID、Staging検証結果、本番差分を確認 | 手動承認 |
| 7 Prod・順序3 | 承認された実行と同じChange Setを実行 | 本番スタックの更新が成功する |
| 8 Prod・順序4 | 配布後にToolsのVerifyで同期Invokeまたはスタック出力を検査 | 本番の疎通確認が成功する |

ビルド、配布、テストでCodeBuildプロジェクトとIAMロールを分ける。Prodの配布ロールは配布専用CodeBuildに、Prodのテスト専用ロールはVerify用CodeBuildに許可する。Staging・ProdのChange Setは両モードで配布専用CodeBuildが扱う。Devの `customer-managed` ではCodePipelineのCloudFormationアクションを使用する。今回のLambdaは依存ライブラリなしの小さい例。依存が増えたらZIPのバージョンかコンテナのダイジェストを固定して配布する。

### テストの実行場所と停止条件

本番承認の前にDevとStagingでデプロイ後の疎通テストを実行する。Lambdaの同期呼び出しと基盤出力の確認が対象。公開APIやDBを含む構成に拡張した場合は、StagingのVerifyで実際の利用経路から結合テストやシステムテストを実行できる。

| 順序 | 実行元 | 対象と合格条件 | 失敗した場合 |
|---|---|---|---|
| Build | Toolsの通常のCodeBuild | [アプリ](../sample/app/test_index.py)はハンドラーの戻り値、[基盤](../sample/infra/test_template.py)はログ名・保持期間・Exportをunittestで検査 | パッケージ作成前に終了 |
| DevのPublish直後 | Toolsの専用CodeBuild → Dev | アプリは同期Invoke成功、FunctionErrorなし、戻り値200、本文あり。基盤はスタック出力のログ名とExportを照合 | Stagingへ進まない |
| StagingのPublish直後 | Toolsの同じ専用CodeBuild → Staging | アプリはDevの条件に加えて本文が Hello from Lambda と一致。基盤はDevと同じ出力検査 | 本番承認に進まない |
| ProdのPublish直後 | Toolsの同じ専用CodeBuild → Prod | 承認した候補の配布後、Stagingと同じ条件で疎通を確認 | パイプラインが失敗し、原因を確認する |

各環境でPublishの次にVerifyを実行する。Toolsのテスト用プロジェクトは系統ごとに1つで、`STAGE` に応じて対象環境の専用ロールをSTSで引き受ける。ToolsのAWS CLIがその一時認証情報で対象アカウントのLambdaまたはCloudFormation APIを呼ぶ。[実装と権限の詳細](DEPLOYMENT.md#アカウント間の権限)

テスト失敗時も更新済みの環境はそのまま残る。自動ロールバックは行わない。基盤の確認はCloudFormation出力までで、ログ実着や外部通信の確認は含まない。

### 検証費用を抑える

最初は [ローカル検証](../README.md) だけで進める。Python標準ライブラリで単体テストと疑似応答の判定ができ、AWSの利用料は発生しない。IAMの信頼関係と実際の疎通は別途実機確認が必要。

実機に進む場合は、まず1回の変更を流し、不要なpushを避ける。単体テストはビルドに含める。配布後のVerifyは、1系統の正常な実行につきDev・Staging・Prodで計3回、タイムアウトは各5分。StagingとProdでは差分チェックも実行する。常駐テストサーバーやNAT Gatewayは設けない。

`customer-managed` で使う[カスタマーマネージドKMSキー](https://aws.amazon.com/kms/pricing/)は2本で通常の基本料金が計約2米ドル/月（時間按分、リクエスト・ローテーション分は別）。[CodePipeline V2](https://aws.amazon.com/codepipeline/pricing/)は対象アクション実行分あたり0.002米ドル。[CodeBuild](https://aws.amazon.com/codebuild/pricing/)の実行、S3、ログ、Lambda等の料金も確認する。無料枠は前提にしない。Toolsスタックの削除時に専用Lambdaが成果物バケットの全バージョンと削除マーカーを削除し、CloudFormationが空バケットと専用ログを削除する。作成したCMKは7日の削除待ちに入る。必要な成果物は事前に退避する。

### 承認待ちの扱い

V2の[QUEUED](https://docs.aws.amazon.com/codepipeline/latest/userguide/concepts-how-it-works.html)で同じステージを通る順序を保つ。例えば変更Aが本番承認待ちの時に変更BがStagingまで進むことがある。**今のStagingがAだと思い込まず、AのコミットIDに対応するテスト結果を見る。** 証跡がなければ承認を保留し、対象を再確認する。全変更を順に承認する運用では待ち行列が伸びる。選択した版だけを本番に出すなら本番専用の昇格処理を検討する。

[手動承認](https://docs.aws.amazon.com/codepipeline/latest/userguide/approvals.html)は却下または標準の7日間無応答で失敗。本番更新は開始しない。DevとStagingは元に戻らない。通知先は未設定。承認者は対象の delivery-infra/Prod/Approve または delivery-app/Prod/Approve に限定した PutApprovalResult と閲覧権限を別途付与する。承認者にはパイプライン変更権限を付与しない。

## 5. 権限と初回の順序

`aws-managed` ではToolsの配布専用CodeBuildロールが成果物を読み、対象環境の配布ロールを引き受ける。`customer-managed` でもStaging・Prodは配布用CodeBuildを使う。DevのCloudFormationアクションでは、対象環境のアクションロールが成果物を読み取ってKMSで復号する。どちらのモードでも、CloudFormationは対象環境の実行ロールでリソースを更新する。実行ロールは基盤用ならログ、アプリ用ならLambdaと指定の実行ロールに限定する。Lambda実行ロールはログ出力用。基盤用とアプリ用でS3とロールを分ける。`customer-managed` ではKMSキーも系統ごとに作る。[クロスアカウント構成](https://docs.aws.amazon.com/codepipeline/latest/userguide/pipelines-create-cross-account.html)と[CloudFormationアクション仕様](https://docs.aws.amazon.com/codepipeline/latest/userguide/action-reference-CloudFormation.html)を参照。

1. 4アカウント、同一リージョン、GitHub接続済みのCodeConnections、承認者を準備する。実際の設定値はリポジトリに置かない。
2. 基盤パイプラインを先に作る。パイプライン作成時に初回実行が起こり得るため、アプリパイプラインは3環境の基盤が整ってから作る。Terraformの初回適用では `enable_app_pipeline=false` を指定する。
3. 基盤をDev → Staging → 承認 → Prodまで通し、各環境で DeliveryLogGroup のExportを確認する。
4. アプリパイプラインを作り、アプリを通す。Terraformでは `enable_app_pipeline=true` で有効化する。先行してExport不足で失敗し `ROLLBACK_COMPLETE` が残っている場合は、検証用アプリの失敗スタックを確認して削除し、基盤完成後に再実行する。以降、通常の関数変更はアプリだけで完結する。
5. ロググループ名を変えるなら新しいExport追加 → アプリの参照切替 → 古いExport削除の順。使用中のExportは直接変更しない。

## 6. 本番採用前の確認

- これは見本。承認の対象は2本のパイプラインからの更新。管理者による直接更新や配布基盤の変更まで防ぐには、IAM・SCP・監査ログと緊急時の手順を別途設計する。
- サンプルの応答確認を業務シナリオに拡張し、コミットID別の証跡と承認通知を残す。本番承認ではProd PlanのログとChange Setを参照する。
- 更新失敗時はCloudFormationイベントとロールバック状態を確認。動作不良時は既知の正常版へ戻すPRを作り、再度承認を通す。即時切り戻しが必要ならLambdaのバージョンとエイリアスを導入する。
- 本番採用前に、採用する暗号化モードでの権限、却下時の本番の状態、後続実行との順序を検証する。検証専用の自動削除設定を本番へ転用する前に、証跡・成果物・鍵の保管要件を決める。
