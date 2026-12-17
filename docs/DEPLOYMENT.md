# GitHubへのpushから別アカウントのLambda更新まで

[暗号化モード別のdraw.io構成図](../assets/architecture.drawio)

既定の `aws-managed` では、PublishもToolsのCodeBuildで動きます。Tools内で成果物を復号して読み込み、STSで環境別の配布ロールを引き受けた後、対象アカウントのCloudFormationにテンプレート本文を送ります。本文には51,200バイトの上限があります。対象ロールにToolsのS3・KMSの読取許可は不要です。Dev・Stagingの検証専用ロールと、本番の手動承認は両モードで共通です。

以下のシーケンス図と成果物のクロスアカウント読取は、`customer-managed` の場合です。

[設計書](SPEC.md) ／ [ディレクトリと検証手順](../README.md)

**ToolsでCodePipelineが進行を管理し、各環境のCloudFormationがリソースを更新する。** ToolsからDev、Staging、Prodへそれぞれ直接アクセスする。DevからStaging、StagingからProdへのアクセス権は不要。

ここではアプリ用の `delivery-app` を例にする。基盤用の `delivery-infra` も同じ流れで、更新先がロググループになる。初回は各環境で基盤の `DeliveryLogGroup` が必要。[初回構築の順序](SPEC.md#5-権限と初回の順序)を参照。

### CodeDeployを使う場面

今回のLambdaとロググループはCloudFormationで更新する。Lambdaの公開済みバージョン間で本番トラフィックを段階的に切り替える要件がある場合、CodeDeployのカナリアや線形配信を組み合わせる。[AWS CodeDeployのLambda配布](https://docs.aws.amazon.com/codedeploy/latest/userguide/primary-components.html)

## 1. どこで何が動くか

```mermaid
sequenceDiagram
    participant G as GitHub
    participant P as Tools / CodePipeline
    participant B as Tools / ビルド用CodeBuild
    participant V as Tools / テスト用CodeBuild
    participant S as Tools / S3 + KMS
    participant D as Dev / CloudFormation
    participant T as Staging / CloudFormation
    participant H as 承認者
    participant R as Prod / CloudFormation
    G->>P: main更新をCodeConnectionsで検知
    P->>B: 単体テストとパッケージ作成
    B->>S: Release に release.json を格納
    B-->>P: ビルド成功
    P->>D: Devのロールでスタック作成・更新
    D-->>P: 完了
    P->>V: Verify（Dev）
    V->>V: DevロールでLambda呼び出しまたはスタック出力確認
    V-->>P: 成功時のみ次へ
    P->>T: Stagingのロールで同じReleaseを適用
    T-->>P: 完了
    P->>V: Verify（Staging）
    V->>V: Stagingロールで応答またはスタック出力確認
    V-->>P: 成功時のみ承認へ
    P->>P: ProdのApproveで停止
    H->>P: 実行とコミットIDを確認して判断
    alt 承認
        P->>R: Prodのロールで同じReleaseを適用
        R-->>P: 完了
    else 却下または期限切れ
        P->>P: 失敗終了。本番更新なし
    end
```

1. 開発者がpushする先はGitHub。対象repoのmainが更新されると、Toolsの[Sourceアクション](../cloudformation/pipeline.yaml#L25-L35)がソースを取得する。各環境にGitHub接続を用意する必要はない。
2. [CodeBuild](../cloudformation/tools.yaml#L105-L140)は単体テストに合格したらJSONを読み、アプリならPythonを構文検査してLambdaのコードをテンプレート内に埋め込む。基盤ならロググループの種別を検査する。出力はCloudFormationテンプレート1ファイル。ビルド用CodeBuildのロールには各環境へのAssumeRoleを付与していない。
3. **DevとStagingでは、それぞれCodePipelineのDeployアクションがCloudFormationを呼ぶ。** `CREATE_UPDATE` はスタックがなければ作成し、あれば更新する。各環境の `delivery-app` スタックが `delivery-hello` を管理する。Devが失敗したらStagingには進まない。
4. Prodステージ内で承認が先、更新が後。承認者はToolsのCodePipelineで判断する。承認者自身のAWS権限でLambdaを更新する仕組みではない。承認通知は未設定。

**CodeDeployはこの例では使わない。** CodePipelineの「Deploy」は処理の分類で、実際のサービスは `Provider: CloudFormation`。Lambdaの新バージョンへトラフィックを少しずつ流して監視したい場合は、バージョン・エイリアスとCodeDeployの導入を別途検討する。

## 2. 別アカウントに入る仕組み

東京リージョンのアプリ用を例にしたロール名。ToolsのCodePipelineはサービスロール `delivery-app-pipeline-ap-northeast-1` を使う。

| ステージ | 引き受けるアクションロール | CloudFormationに渡す実行ロール | 開始条件 |
|---|---|---|---|
| [Dev](../cloudformation/pipeline.yaml#L43-L54) | Devの delivery-app-dev-ap-northeast-1 | Devの delivery-app-cfn-ap-northeast-1 | Build成功 |
| [Staging](../cloudformation/pipeline.yaml#L62-L80) | Stagingの delivery-app-staging-ap-northeast-1 | Stagingの delivery-app-cfn-ap-northeast-1 | DevのVerify成功 |
| [Prod](../cloudformation/pipeline.yaml#L81-L97) | Prodの delivery-app-prod-ap-northeast-1 | Prodの delivery-app-cfn-ap-northeast-1 | StagingのVerify成功後、手動承認 |

実行ロールは同じ名前でも、ARNのアカウントIDが異なる別のロール。Devの行を分解すると次の順になる。

```mermaid
flowchart TD
  subgraph Tools
    P["CodePipelineのサービスロール"]
    S["成果物S3 / KMSキー"]
  end
  subgraph Dev
    A["DeployRole<br/>アクションのRoleArn"]
    F["CloudFormation"]
    E["Execution<br/>Configuration.RoleArn"]
    L["Lambda関数"]
    R["Runtime<br/>Lambda実行ロール"]
  end
  P -->|"1. sts:AssumeRole"| A
  A -->|"2. 成果物の読取・復号"| S
  A -->|"3. CreateStack / UpdateStack<br/>iam:PassRoleでExecutionを指定"| F
  F -->|"4. sts:AssumeRole"| E
  E -->|"5. 関数を作成・更新しRuntimeを指定"| L
  L -->|"6. 呼び出し時に使用"| R
```

- **1　アカウント境界を越える。** [Toolsの許可](../cloudformation/tools.yaml#L141-L161)と[Devの信頼ポリシー](../cloudformation/target.yaml#L69-L82)の両方が必要。Dev側はToolsのアカウントを指定し、さらに `aws:PrincipalArn` で対象パイプラインロールに限定する。STSの一時認証情報を使うため、Devの長期アクセスキーをToolsに保存しない。
- **2　成果物を読む。** [Dev側のIAM許可](../cloudformation/target.yaml#L84-L94)に加え、[Tools側のバケットポリシーとKMSキーポリシー](../cloudformation/tools.yaml#L12-L78)も確認する。クロスアカウントの読取には両側の設定が関わる。CloudFormationには署名付きURLでテンプレートが渡るため、このテンプレート取得用のS3権限はアクションロールが持つ。
- **3〜4　同じDev内で実行権限を渡す。** `iam:PassRole` はサービスにロールを指定するための許可。アクションロールは自分でExecutionに切り替えず、CloudFormationがExecutionを引き受ける。これが[アクション直下のRoleArnとConfiguration.RoleArn](../cloudformation/pipeline.yaml#L48-L53)を別々に指定する理由。
- **5〜6　関数を更新する権限と動かす権限を分ける。** [Execution](../cloudformation/target.yaml#L34-L67)は関数を更新し、Lambdaに[Runtime](../cloudformation/target.yaml#L15-L33)を渡す。Runtimeはログ出力用。関数を更新しただけではハンドラーは実行されない。

承認はパイプラインの順序を制御する。ToolsのサービスロールにはあらかじめProdのアクションロールを引き受ける許可がある。承認時にIAMポリシーが書き換わるわけではない。承認を迂回させないため、本番採用時はパイプライン編集権限、サービスロールの変更権限、Prodへの直接更新権限を制限する。

## 3. デプロイ後のテスト

[各環境のVerify](../cloudformation/pipeline.yaml#L55-L80)はToolsのCodeBuildをTestアクションとして起動する。入力はRelease。テスト手順は[Toolsの固定buildspec](../cloudformation/tools.yaml#L212-L273)に置き、ソース側のテストコードは権限の違う通常のビルドでのみ実行する。

| ロール | 使う場所 | 権限 |
|---|---|---|
| BuildRole | Toolsのビルド | 単体テスト・成果物作成。環境ロールの引受なし |
| [CheckRole](../cloudformation/tools.yaml#L177-L211) | Toolsのテスト | 成果物読取、復号、ログ出力、同系統のDevとStagingのCheckTarget引受 |
| [CheckTarget](../cloudformation/target.yaml#L102-L129) | DevまたはStaging | appはdelivery-helloのInvokeFunctionのみ。infraはdelivery-infraのDescribeStacksのみ |

例えばアプリのDev確認では、Toolsの delivery-app-check-ap-northeast-1 がDevの delivery-app-check-dev-ap-northeast-1 を引き受ける。Stagingでは対象のアカウントIDとロール名が変わる。専用プロジェクトを共有するので、ToolsのCheckRoleは両方のテスト先にアクセスできる。Prodはロール作成条件、引受許可、テストコードの3か所で対象外にしている。

[Lambdaの同期呼び出し](https://docs.aws.amazon.com/cli/latest/reference/lambda/invoke.html)ではAPIの200だけで成功扱いにせず、FunctionErrorとハンドラーの戻り値も確認する。異常時はCodeBuildが失敗し、以降へ進まない。対象ステージのVerifyからCodeBuildログを確認する。権限エラーならデプロイ用とは別にCheckRoleとCheckTargetの信頼関係を確認する。

## 4. 失敗したときに最初に見る場所

| 症状 | 確認箇所 |
|---|---|
| main更新で起動しない | CodeConnectionsの接続状態、対象repoの許可、ブランチ名 |
| AssumeRoleが拒否される | Tools側の許可と環境側の信頼条件。Kind、アカウントID、リージョンを照合 |
| S3またはKMSで拒否される | アクションロール、バケットポリシー、キーのARNとキーポリシー |
| PassRoleが拒否される | アクションからExecution、またはExecutionからRuntimeのどちらで失敗したか |
| スタック更新が失敗する | 対象アカウントのCloudFormationイベントとDeliveryLogGroupのExport |

公式資料　[AWSのクロスアカウント構成](https://docs.aws.amazon.com/codepipeline/latest/userguide/pipelines-create-cross-account.html) ・ [CloudFormationアクション](https://docs.aws.amazon.com/codepipeline/latest/userguide/action-reference-CloudFormation.html) ・ [PassRoleの仕組み](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_passrole.html)
