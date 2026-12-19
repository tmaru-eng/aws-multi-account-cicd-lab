"""Run from the task directory with a scratch path containing CDK output in final/."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import yaml

class Loader(yaml.SafeLoader):
    pass


Loader.add_multi_constructor('!', lambda loader, tag, node: loader.construct_scalar(node)
                             if isinstance(node, yaml.ScalarNode) else loader.construct_sequence(node))


def resources(filename):
    return yaml.load(Path(filename).read_text(), Loader=Loader)['Resources']


def check(props, customer_managed):
    assert props['ExecutionMode'] == 'QUEUED'
    stages = props['Stages']
    assert [s['Name'] for s in stages] == ['Source', 'Build', 'Dev', 'Staging', 'Prod']
    source, build, dev, staging, prod = [
        [a[1 if customer_managed else 2] if isinstance(a, list) else a for a in s['Actions']]
        for s in stages
    ]
    assert source[0]['Configuration']['BranchName'] == 'main'
    assert build[0]['OutputArtifacts'] == [{'Name': 'Release'}]
    assert [(a['Name'], a['RunOrder']) for a in dev] == [('Publish', 1), ('Verify', 2)]
    assert [(a['Name'], a['RunOrder']) for a in staging] == [('Plan', 1), ('Publish', 2), ('Verify', 3)]
    assert [(a['Name'], a['RunOrder']) for a in prod] == [('Plan', 1), ('Approve', 2), ('Publish', 3), ('Verify', 4)]
    assert prod[1]['ActionTypeId']['Provider'] == 'Manual'
    for stage, actions in [('dev', dev), ('staging', staging), ('prod', prod)]:
        for action in actions:
            name = action['Name']
            if name == 'Approve':
                continue
            assert action['InputArtifacts'] == [{'Name': 'Release'}]
            if customer_managed and stage == 'dev' and name == 'Publish':
                assert action['ActionTypeId']['Provider'] == 'CloudFormation'
                assert action['Configuration']['TemplatePath'] == 'Release::release.json'
                assert action['RoleArn'] != action['Configuration']['RoleArn']
                continue
            assert action['ActionTypeId']['Provider'] == 'CodeBuild'
            assert 'RoleArn' not in action
            env = {item['name']: item['value'] for item in
                   json.loads(action['Configuration']['EnvironmentVariables'])}
            assert env['STAGE'] == stage
            if name == 'Verify':
                assert action['ActionTypeId']['Category'] == 'Test'
            elif stage != 'dev':
                assert env['OPERATION'] == ('plan' if name == 'Plan' else 'apply')
                assert env['EXECUTION_ID'] == '#{codepipeline.PipelineExecutionId}'


def check_cleanup(items):
    for name in ('Artifacts', 'Key'):
        assert items[name]['DeletionPolicy'] == items[name]['UpdateReplacePolicy'] == 'Delete'
    assert items['Key']['Properties']['PendingWindowInDays'] == 7
    assert items['EmptyArtifacts']['Properties']['Bucket'] in ('Artifacts', {'Ref': 'Artifacts'})
    assert items['CleanupFunction']['Properties']['Timeout'] < items['EmptyArtifacts']['Properties']['ServiceTimeout']
    for name in ('BuildLogs', 'CheckLogs', 'CleanupLogs'):
        assert items[name].get('DeletionPolicy', 'Delete') == 'Delete'


def main(scratch):
    templates = scratch / "final"
    assert len(list(templates.glob("*.template.json"))) == 10
    check_cleanup(resources('cloudformation/tools.yaml'))
    for customer_managed in (False, True):
        check(resources('cloudformation/pipeline.yaml')['Pipeline']['Properties'], customer_managed)
    spec = resources('cloudformation/tools.yaml')['Build']['Properties']['Source']['BuildSpec']
    command, = yaml.safe_load(spec)['phases']['build']['commands']
    for kind in ('infra', 'app'):
        props = resources(templates / f'Delivery-{kind}-Pipeline.template.json')['Pipeline']['Properties']
        check(props, 'EncryptionKey' in props['ArtifactStore'])
        check_cleanup(resources(templates / f'Delivery-{kind}-Tools.template.json'))
        directory = scratch / kind
        shutil.copytree(Path('sample') / kind, directory, dirs_exist_ok=True)
        subprocess.run(['sh', '-ec', command], cwd=directory, env=dict(os.environ, KIND=kind), check=True)
        release = json.loads((directory / 'release.json').read_text())
        if kind == 'app':
            namespace = {}
            exec(release['Resources']['Hello']['Properties']['Code']['ZipFile'], namespace)
            assert namespace['handler']({}, None) == {'statusCode': 200, 'body': 'Hello from Lambda'}
        else:
            assert release['Outputs']['LogGroup']['Export']['Name'] == 'DeliveryLogGroup'
        print(kind, 'OK')


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
