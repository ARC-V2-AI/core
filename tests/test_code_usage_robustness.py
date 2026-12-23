from types import SimpleNamespace

from arc.code.app import CodingAgentApp


def test_capture_usage_ignores_malformed_provider_token_metrics():
    class FakeApp:
        _usage_totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        def call_from_thread(self, *_args):
            pass

        def _update_usage(self, *_args):
            pass

    event = SimpleNamespace(data={"usage": {
        "prompt_tokens": "not-a-number",
        "completion_tokens": None,
        "total_tokens": float("inf"),
    }})
    CodingAgentApp._capture_usage(FakeApp(), "MAIN", event)
    assert FakeApp._usage_totals == {
        "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0
    }
