"""Per-answer counters: AI calls through the client, tool calls, and the one log line per answer."""
import io
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from unittest.mock import patch

import httpx

from server import answer_stats, api_server
from server.agent import KGChatSession
from server.api_server import ChatRequest, ChatResponse


class CounterTests(unittest.TestCase):
    def test_counts_only_inside_an_answer(self):
        result = {}

        def outside():
            answer_stats.count("llm_calls")          # no answer started in this thread: ignored
            result["outside"] = True

        thread = threading.Thread(target=outside)
        thread.start()
        thread.join()
        stats = answer_stats.start()
        answer_stats.count("llm_calls")
        answer_stats.count("patch_files", 3)
        self.assertEqual(stats, {"llm_calls": 1, "tool_calls": 0, "github_items": 0, "patch_files": 3})

    def test_pool_threads_count_into_the_callers_answer(self):
        stats = answer_stats.start()
        with ThreadPoolExecutor(2) as pool:
            for future in [pool.submit(answer_stats.in_context(answer_stats.count), "llm_calls") for _ in range(4)]:
                future.result()
        self.assertEqual(stats["llm_calls"], 4)

    def test_every_gateway_request_is_counted(self):
        from server import llm_client
        with patch.dict(os.environ, {"CERN_API_BASE": "http://gateway.invalid/v1", "CERN_API_KEY": "test"}):
            client = llm_client.get_client()
        stats = answer_stats.start()
        transport = httpx.MockTransport(lambda request: httpx.Response(500))
        client._client._transport = transport
        with self.assertRaises(Exception):
            client.chat.completions.create(model="m", messages=[{"role": "user", "content": "q"}])
        self.assertEqual(stats["llm_calls"], 1)

    def test_agent_tool_calls_are_counted(self):
        stats = answer_stats.start()
        session = KGChatSession(openai_client=None, model="m", tools_registry={"t": lambda: 1}, system_prompt="s")
        session._execute_tool("t", {})
        session._execute_tool("unknown", {})
        self.assertEqual(stats["tool_calls"], 2)


class LogLineTests(unittest.TestCase):
    def test_one_line_per_answer(self):
        def answer(req):
            answer_stats.count("llm_calls", 2)
            return ChatResponse(answer="a", session_id="s", route="deterministic:x", citations=[])

        out = io.StringIO()
        with patch.object(api_server, "AI_SUPERVISOR_ENABLED", False), patch.object(api_server, "_chat", answer), redirect_stdout(out):
            api_server.chat(ChatRequest(question="q", session_id="stats-1"))
        line = next(l for l in out.getvalue().splitlines() if l.startswith("answer stats:"))
        self.assertIn("deterministic:x", line)
        self.assertIn("llm_calls=2, tool_calls=0, github_items=0, patch_files=0", line)


if __name__ == "__main__":
    unittest.main()
