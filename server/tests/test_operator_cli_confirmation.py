import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import operator_cli


class ApproveOnceCliTest(unittest.TestCase):
    def run_approval(self, responses, answers):
        connection = Mock()
        connection.getresponse.side_effect = [
            SimpleNamespace(status=status, read=lambda body=body: json.dumps(body).encode())
            for status, body in responses
        ]
        args = ["operator_cli", "--port", "18083", "approve-once", "test-task", "8"]
        with (patch("sys.argv", args),
              patch.dict("os.environ", {"AGENTGUARD_ADMIN_TOKEN": "fixture"}, clear=True),
              patch("builtins.input", side_effect=answers) as prompt,
              patch.object(operator_cli.http.client, "HTTPConnection", return_value=connection),
              redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
            result = operator_cli.main()
        submitted = [json.loads(call.args[2]) for call in connection.request.call_args_list
                     if call.args[0] == "POST"]
        return result, prompt.call_count, submitted

    def test_compatibility_hub_requests_operator_without_local_mode(self):
        result, prompts, submitted = self.run_approval([
            (200, {"id": 8}), (422, {"detail": "confirmed_by is required"}), (200, {"ok": True}),
        ], ["confirm", "host-test-operator"])
        self.assertEqual((result, prompts), (0, 2))
        self.assertEqual(submitted, [
            {"action": "confirm", "one_time": True},
            {"action": "confirm", "one_time": True, "confirmed_by": "host-test-operator"},
        ])

    def test_split_hub_does_not_request_operator(self):
        result, prompts, submitted = self.run_approval([
            (200, {"id": 8}), (200, {"ok": True}),
        ], ["confirm"])
        self.assertEqual((result, prompts), (0, 1))
        self.assertEqual(submitted, [{"action": "confirm", "one_time": True}])

    def test_other_validation_errors_are_not_retried(self):
        result, prompts, submitted = self.run_approval([
            (200, {"id": 8}), (422, {"detail": "E_SINGLE_USE_SCOPE_REQUIRED"}),
        ], ["confirm"])
        self.assertEqual((result, prompts, len(submitted)), (1, 1, 1))
