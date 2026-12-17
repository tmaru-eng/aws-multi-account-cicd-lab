import json
from pathlib import Path
import unittest


class TemplateTest(unittest.TestCase):
    def test_log_contract(self):
        template = json.loads(Path("template.json").read_text())
        resource = template["Resources"]["Logs"]
        self.assertEqual(resource["Type"], "AWS::Logs::LogGroup")
        self.assertEqual(resource["Properties"]["LogGroupName"], "/delivery/hello")
        self.assertEqual(resource["Properties"]["RetentionInDays"], 14)
        self.assertEqual(template["Outputs"]["LogGroup"], {
            "Value": {"Ref": "Logs"}, "Export": {"Name": "DeliveryLogGroup"}
        })
