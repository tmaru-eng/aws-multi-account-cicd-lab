"""Run from the task directory with a scratch path containing CDK output in final/."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import yaml

scratch = Path(sys.argv[1]).resolve()
templates = scratch / 'final'
assert len(list(templates.glob('*.template.json'))) == 10


class Loader(yaml.SafeLoader):
    pass


Loader.add_multi_constructor('!', lambda loader, tag, node: loader.construct_scalar(node)
                             if isinstance(node, yaml.ScalarNode) else loader.construct_sequence(node))


def resources(filename):
    return yaml.load(Path(filename).read_text(), Loader=Loader)['Resources']


def check(props):
    assert props['ExecutionMode'] == 'QUEUED'
    stages = props['Stages']
    assert [s['Name'] for s in stages] == ['Source', 'Build', 'Dev', 'Staging', 'Prod']
    source, build, dev, staging, prod = [s['Actions'] for s in stages]
    assert source[0]['Configuration']['BranchName'] == 'main'
    assert build[0]['OutputArtifacts'] == [{'Name': 'Release'}]
    assert len(prod) == 2
    for stage, (publish, test) in [('dev', dev), ('staging', staging)]:
        assert publish['RunOrder'] == 1 and test['RunOrder'] == 2
        assert test['ActionTypeId']['Category'] == 'Test'
        assert test['ActionTypeId']['Provider'] == 'CodeBuild'
        assert json.loads(test['Configuration']['EnvironmentVariables'])[0]['value'] == stage
        assert test['InputArtifacts'] == [{'Name': 'Release'}]
    assert prod[0]['ActionTypeId']['Provider'] == 'Manual'
    assert prod[0]['RunOrder'] == 1 and prod[1]['RunOrder'] == 2
    for action in (dev[0], staging[0], prod[1]):
        assert action['ActionTypeId']['Provider'] == 'CloudFormation'
        assert action['InputArtifacts'] == [{'Name': 'Release'}]
        assert action['Configuration']['TemplatePath'] == 'Release::release.json'
        assert action['RoleArn'] != action['Configuration']['RoleArn']


check(resources('cloudformation/pipeline.yaml')['Pipeline']['Properties'])
spec = resources('cloudformation/tools.yaml')['Build']['Properties']['Source']['BuildSpec']
command, = yaml.safe_load(spec)['phases']['build']['commands']
for kind in ('infra', 'app'):
    props = resources(templates / f'Delivery-{kind}-Pipeline.template.json')['Pipeline']['Properties']
    check(props)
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
