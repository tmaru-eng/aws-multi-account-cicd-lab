import * as cdk from 'aws-cdk-lib';
import { CfnInclude } from 'aws-cdk-lib/cloudformation-include';
import { CfnPipeline } from 'aws-cdk-lib/aws-codepipeline';
import { CfnRole } from 'aws-cdk-lib/aws-iam';
import { CfnKey } from 'aws-cdk-lib/aws-kms';
import * as path from 'node:path';
import { readFileSync } from 'node:fs';

interface Settings {
  region: string;
  tools: string;
  dev: string;
  staging: string;
  prod: string;
  connection: string;
  repositories: Record<'infra' | 'app', string>;
  artifact_encryption?: 'aws-managed' | 'customer-managed';
}
type Action = CfnPipeline.ActionDeclarationProperty;
type Stage = CfnPipeline.StageDeclarationProperty;
const config: Settings = JSON.parse(readFileSync(path.resolve(process.argv[2]), 'utf8'));
const { region, tools, connection, repositories, dev, staging, prod } = config;
const artifactEncryption = config.artifact_encryption ?? 'aws-managed';
if (!['aws-managed', 'customer-managed'].includes(artifactEncryption))
  throw new Error('Invalid artifact_encryption');
const customerManaged = artifactEncryption === 'customer-managed';
const accounts = { dev, staging, prod };
const ids = [tools, ...Object.values(accounts)];
if (new Set(ids).size !== 4 || ids.some(id => !/^\d{12}$/.test(id)))
  throw new Error('Expected four different account IDs');
const app = new cdk.App();
function stack(name: string, account: string) {
  return new cdk.Stack(app, name, { env: { account, region } });
}
function include(scope: cdk.Stack, name: string, parameters: Record<string, string>) {
  const template = new CfnInclude(scope, 'Base', {
    templateFile: path.join(__dirname, '../cloudformation', name + '.yaml'), parameters
  });
  const kind = template.getParameter('Kind');
  kind.default = scope.stackName.split('-')[1];
  kind.allowedPattern = kind.default;
  return template;
}
for (const kind of ['infra', 'app'] as const) {
  if (!repositories[kind]) throw new Error('Missing repository ' + kind);
  delivery(kind, repositories[kind]);
}

function delivery(kind: string, repository: string) {
  const base = stack('Delivery-' + kind + '-Tools', tools);
  const resources = include(base, 'tools', {
    ConnectionArn: connection, ArtifactEncryption: artifactEncryption, DevAccount: dev, StagingAccount: staging, ProdAccount: prod
  });
  const pipeline = stack('Delivery-' + kind + '-Pipeline', tools);
  pipeline.addStackDependency(base);
  function action(name: string, category: string, provider: string, configuration: Record<string, string>, props: Partial<Action> = {}): Action {
    return { name, actionTypeId: { category, provider, owner: 'AWS', version: '1' },
      configuration, runOrder: 1, ...props };
  }
  const stages: Stage[] = [
    { name: 'Source', actions: [action('GitHub', 'Source', 'CodeStarSourceConnection',
      { ConnectionArn: connection, FullRepositoryId: repository, BranchName: 'main', DetectChanges: 'true' },
      { namespace: 'Git', outputArtifacts: [{ name: 'Src' }] })] },
    { name: 'Build', actions: [action('Package', 'Build', 'CodeBuild',
      { ProjectName: `delivery-${kind}-build` },
      { inputArtifacts: [{ name: 'Src' }], outputArtifacts: [{ name: 'Release' }] })] }
  ];
  for (const [env, account] of Object.entries(accounts)) {
    const name = env[0].toUpperCase() + env.slice(1);
    const target = stack('Delivery-' + kind + '-' + name, account);
    // Supply the tools output at provisioning time. No cross-account Fn::ImportValue.
    const targetTemplate = include(target, 'target', { ToolsAccount: tools });
    const environment = targetTemplate.getParameter('Environment');
    environment.default = env;
    environment.allowedPattern = env;
    target.addStackDependency(base);
    pipeline.addStackDependency(target);
    const actions: Action[] = [];
    const release = [{ name: 'Release' }];
    const publishProject = `delivery-${kind}-publish`;
    function changeSetAction(name: string, operation: 'plan' | 'apply', runOrder: number): Action {
      return action(name, 'Build', 'CodeBuild', {
        ProjectName: publishProject,
        EnvironmentVariables: JSON.stringify([
          { name: 'STAGE', value: env, type: 'PLAINTEXT' },
          { name: 'OPERATION', value: operation, type: 'PLAINTEXT' },
          { name: 'EXECUTION_ID', value: '#{codepipeline.PipelineExecutionId}', type: 'PLAINTEXT' },
        ]),
      }, { inputArtifacts: release, runOrder });
    }
    if (env === 'dev') {
      actions.push(customerManaged ? action('Publish', 'Deploy', 'CloudFormation',
        { ActionMode: 'CREATE_UPDATE', StackName: `delivery-${kind}`,
          TemplatePath: 'Release::release.json',
          RoleArn: `arn:aws:iam::${account}:role/delivery-${kind}-cfn-${region}` },
        { roleArn: `arn:aws:iam::${account}:role/delivery-${kind}-dev-${region}`, inputArtifacts: release })
        : action('Publish', 'Build', 'CodeBuild', {
          ProjectName: publishProject,
          EnvironmentVariables: JSON.stringify([{ name: 'STAGE', value: env, type: 'PLAINTEXT' }]),
        }, { inputArtifacts: release }));
    } else {
      actions.push(changeSetAction('Plan', 'plan', 1));
      if (env === 'prod') actions.push(action('Approve', 'Approval', 'Manual', {
        CustomData: 'Review staging and the Prod Plan logs for #{Git.CommitId}. Change set release-#{codepipeline.PipelineExecutionId}.',
      }, { runOrder: 2 }));
      actions.push(changeSetAction('Publish', 'apply', env === 'prod' ? 3 : 2));
    }
    if (env !== 'prod') {
      actions.push(action('Verify', 'Test', 'CodeBuild', {
        ProjectName: `delivery-${kind}-check`,
        EnvironmentVariables: JSON.stringify([{ name: 'STAGE', value: env, type: 'PLAINTEXT' }])
      }, { inputArtifacts: [{ name: 'Release' }], runOrder: env === 'dev' ? 2 : 3 }));
    }
    stages.push({ name, actions });
  }
  new CfnPipeline(pipeline, 'Pipeline', {
    name: `delivery-${kind}`, pipelineType: 'V2', executionMode: 'QUEUED', stages,
    roleArn: (resources.getResource('PipelineRole') as CfnRole).attrArn,
    artifactStore: { type: 'S3', location: resources.getResource('Artifacts').ref,
      ...(customerManaged && { encryptionKey: { type: 'KMS', id: (resources.getResource('Key') as CfnKey).attrArn } }) }
  });
}
app.synth();
