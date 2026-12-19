import unittest
from index import handler


class HandlerTest(unittest.TestCase):
    def test_success(self):
        self.assertEqual(handler({}, None), {"statusCode": 200, "body": "Hello from Lambda"})

    def test_extra_input(self):
        self.assertEqual(handler({"name": "visitor"}, None)["body"], "Hello from Lambda")
