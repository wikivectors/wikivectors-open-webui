import asyncio
import inspect
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

TOOL_DIR = Path(__file__).resolve().parent.parent
TOOL_FILE = TOOL_DIR / "wikivectors_wikipedia.py"
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))


def _load_tool_module():
    import importlib

    if "wikivectors_wikipedia" in sys.modules:
        return importlib.reload(sys.modules["wikivectors_wikipedia"])
    return importlib.import_module("wikivectors_wikipedia")


class TestOpenWebUISpecCompliance(unittest.TestCase):
    def test_file_header_and_loader_safety(self):
        src = TOOL_FILE.read_text(encoding="utf-8")
        lines = src.splitlines()
        self.assertEqual(lines[0], '"""', "First line must be opening triple quotes for Open WebUI frontmatter")
        end_idx = lines.index('"""', 1)
        header = {}
        for line in lines[1:end_idx]:
            if ":" in line:
                k, v = line.split(":", 1)
                header[k.strip()] = v.strip()
        for req_key in ("title", "author", "author_url", "description", "version", "license", "icon_url"):
            self.assertIn(req_key, header, f"Missing header field: {req_key}")
            self.assertTrue(header[req_key], f"Empty header field: {req_key}")
        self.assertNotIn("requirements", header, "Zero-dep tool must omit requirements so Open WebUI never runs pip")
        for forbidden in ("from utils", "from apps", "from main", "from config"):
            self.assertNotIn(forbidden, src, f"Forbidden Open WebUI import rewrite prefix found: {forbidden}")
        # Ensure no top-level urllib import so Tool Sandbox stays clean.
        for line in lines:
            self.assertFalse(
                re.match(r"^(?:import|from)\s+urllib\b", line),
                f"Top-level urllib import breaks Open WebUI Tool Sandbox: {line}",
            )

    def test_open_webui_exec_loader_simulation(self):
        import types

        src = TOOL_FILE.read_text(encoding="utf-8")
        mod = types.ModuleType("tool_wikivectors_wikipedia_0123456789abcdef0123456789abcdef")
        exec(compile(src, str(TOOL_FILE), "exec"), mod.__dict__)
        instance = mod.Tools()
        self.assertIsInstance(instance.valves, mod.Tools.Valves)
        self.assertTrue(callable(instance.search_wikipedia))
        self.assertTrue(callable(instance.get_wikipedia_tables))

    def test_tools_class_valves_and_rest_docstrings(self):
        mod = _load_tool_module()
        tools = mod.Tools()
        self.assertIsInstance(tools.valves, mod.Tools.Valves)

        valves_schema = mod.Tools.Valves.model_json_schema()
        self.assertEqual(
            valves_schema["properties"]["api_key"].get("input"),
            {"type": "password"},
        )
        user_valves_schema = mod.Tools.UserValves.model_json_schema()
        self.assertEqual(
            user_valves_schema["properties"]["api_key"].get("input"),
            {"type": "password"},
        )

        expected_methods = {
            "search_wikipedia",
            "answer_from_wikipedia",
            "check_wikipedia_claims",
            "get_wikipedia_page",
            "get_wikipedia_facts",
            "get_wikipedia_tables",
        }
        public_methods = {
            name: fn
            for name, fn in inspect.getmembers(tools, predicate=inspect.ismethod)
            if not name.startswith("_")
        }
        self.assertEqual(set(public_methods.keys()), expected_methods)

        for name, fn in public_methods.items():
            self.assertTrue(inspect.iscoroutinefunction(fn), f"{name} must be async def")
            doc = inspect.getdoc(fn) or ""
            self.assertTrue(doc, f"{name} must have a docstring")
            sig = inspect.signature(fn)
            for pname in sig.parameters:
                if pname.startswith("__"):
                    continue
                self.assertIn(
                    f":param {pname}:",
                    doc,
                    f"{name} docstring must use reST :param {pname}: for Open WebUI schema generation",
                )


class TestWikiVectorsOpenWebUITools(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mod = _load_tool_module()
        self.tools = self.mod.Tools()
        self.tools.valves.api_key = "wv_live_test_secret_key_12345"
        self.tools.valves.base_url = "https://wikivectors.com"
        self.events = []

    async def _emitter(self, event: dict):
        self.events.append(event)

    async def test_missing_api_key_returns_friendly_message(self):
        self.tools.valves.api_key = ""
        with patch.dict(os.environ, {}, clear=True):
            out = await self.tools.search_wikipedia("Ada Lovelace", __event_emitter__=self._emitter)
        self.assertIn("API key", out)
        self.assertIn("https://wikivectors.com", out)

    async def test_user_valves_override_shared_valve_and_env(self):
        self.tools.valves.api_key = "wv_live_shared"
        user_valves = self.mod.Tools.UserValves(api_key="wv_live_personal")
        captured = {}

        async def fake_request(method, url, headers, payload, timeout):
            captured["headers"] = headers
            return 200, {"results": []}

        with patch.object(self.tools, "_http_json", side_effect=fake_request):
            await self.tools.search_wikipedia(
                "Ada Lovelace",
                __user__={"valves": user_valves},
                __event_emitter__=self._emitter,
            )
        self.assertEqual(captured["headers"]["Authorization"], "Bearer wv_live_personal")

    async def test_search_wikipedia_emits_status_and_citations(self):
        fake_resp = {
            "results": [
                {
                    "title": "Ada Lovelace",
                    "section": "Early life",
                    "text": "Augusta Ada King, Countess of Lovelace was an English mathematician.",
                    "url": "https://en.wikipedia.org/wiki/Ada_Lovelace",
                    "permalink": "https://en.wikipedia.org/w/index.php?oldid=1391368534",
                    "revision_id": 1391368534,
                    "score": 0.91,
                }
            ]
        }
        mock_http = AsyncMock(return_value=(200, fake_resp))
        with patch.object(self.tools, "_http_json", mock_http):
            raw = await self.tools.search_wikipedia("Ada Lovelace", limit=3, __event_emitter__=self._emitter)

        data = json.loads(raw)
        self.assertEqual(len(data["results"]), 1)
        self.assertEqual(data["results"][0]["title"], "Ada Lovelace")
        self.assertIn("CC BY-SA 4.0", data["license"])

        method, url, headers, payload, timeout = mock_http.call_args[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://wikivectors.com/v1/search")
        self.assertEqual(payload, {"query": "Ada Lovelace", "limit": 3})

        statuses = [e for e in self.events if e["type"] == "status"]
        citations = [e for e in self.events if e["type"] == "citation"]
        self.assertGreaterEqual(len(statuses), 2)
        self.assertFalse(statuses[0]["data"]["done"])
        self.assertTrue(statuses[-1]["data"]["done"])
        self.assertEqual(len(citations), 1)
        c = citations[0]["data"]
        self.assertEqual(c["source"]["name"], "Ada Lovelace — Early life")
        self.assertEqual(c["source"]["url"], "https://en.wikipedia.org/w/index.php?oldid=1391368534")
        self.assertEqual(c["metadata"][0]["url"], "https://en.wikipedia.org/w/index.php?oldid=1391368534")
        self.assertIn("mathematician", c["document"][0])

    async def test_search_wikipedia_respects_emit_citations_false(self):
        self.tools.valves.emit_citations = False
        mock_http = AsyncMock(
            return_value=(
                200,
                {
                    "results": [
                        {
                            "title": "Ada Lovelace",
                            "text": "Mathematician.",
                            "permalink": "https://en.wikipedia.org/w/index.php?oldid=1",
                        }
                    ]
                },
            )
        )
        with patch.object(self.tools, "_http_json", mock_http):
            await self.tools.search_wikipedia("Ada Lovelace", __event_emitter__=self._emitter)
        citations = [e for e in self.events if e["type"] == "citation"]
        self.assertEqual(citations, [])

    async def test_answer_from_wikipedia(self):
        fake_resp = {
            "answered": True,
            "answer": "Mount Fuji is 3,776.24 meters tall.",
            "sources": [
                {
                    "title": "Mount Fuji",
                    "section": "",
                    "text": "Mount Fuji is an active stratovolcano at 3,776.24 m.",
                    "url": "https://en.wikipedia.org/wiki/Mount_Fuji",
                    "permalink": "https://en.wikipedia.org/w/index.php?oldid=12345",
                    "revision_id": 12345,
                }
            ],
        }
        mock_http = AsyncMock(return_value=(200, fake_resp))
        with patch.object(self.tools, "_http_json", mock_http):
            raw = await self.tools.answer_from_wikipedia(
                "How tall is Mount Fuji?",
                options=["3,776 m", "4,000 m"],
                __event_emitter__=self._emitter,
            )
        data = json.loads(raw)
        self.assertTrue(data["answered"])
        self.assertIn("3,776.24", data["answer"])
        self.assertEqual(mock_http.call_args[0][3], {"query": "How tall is Mount Fuji?", "options": ["3,776 m", "4,000 m"]})
        citations = [e for e in self.events if e["type"] == "citation"]
        self.assertEqual(len(citations), 1)
        self.assertEqual(citations[0]["data"]["source"]["name"], "Mount Fuji")

    async def test_check_wikipedia_claims_batch_and_validation(self):
        bad = await self.tools.check_wikipedia_claims("not valid json", __event_emitter__=self._emitter)
        self.assertIn("Invalid JSON", bad)

        empty = await self.tools.check_wikipedia_claims("[]", __event_emitter__=self._emitter)
        self.assertIn("1 to 10", empty)

        fake_resp = {
            "answered": 2,
            "checks": [
                {
                    "name": "alive",
                    "question": "Is Ada Lovelace alive?",
                    "type": "yes_no",
                    "answered": True,
                    "value": False,
                    "answer": "No",
                    "sources": [
                        {
                            "title": "Ada Lovelace",
                            "text": "Died 1852.",
                            "permalink": "https://en.wikipedia.org/w/index.php?oldid=10",
                        }
                    ],
                },
                {
                    "name": "born",
                    "question": "What year was Ada Lovelace born?",
                    "type": "number",
                    "answered": True,
                    "value": 1815,
                    "answer": "1815",
                    "sources": [
                        {
                            "title": "Ada Lovelace",
                            "text": "Died 1852.",
                            "permalink": "https://en.wikipedia.org/w/index.php?oldid=10",
                        }
                    ],
                },
            ],
        }
        mock_http = AsyncMock(return_value=(200, fake_resp))
        checks_input = json.dumps(
            [
                {"name": "alive", "question": "Is Ada Lovelace alive?"},
                {"name": "born", "question": "What year was Ada Lovelace born?", "type": "number"},
            ]
        )
        with patch.object(self.tools, "_http_json", mock_http):
            raw = await self.tools.check_wikipedia_claims(
                checks_input,
                default_type="yes_no",
                __event_emitter__=self._emitter,
            )
        data = json.loads(raw)
        self.assertEqual(data["answered"], 2)
        sent_payload = mock_http.call_args[0][3]
        self.assertEqual(sent_payload["checks"][0]["type"], "yes_no")
        self.assertEqual(sent_payload["checks"][1]["type"], "number")
        # Timeout must scale up for batch checks (at least 60 + 6*n).
        self.assertGreaterEqual(mock_http.call_args[0][4], 72.0)
        # Deduplicated citation (same permalink + text across 2 checks).
        citations = [e for e in self.events if e["type"] == "citation"]
        self.assertEqual(len(citations), 1)

    async def test_get_wikipedia_page_facts_and_tables(self):
        # Page
        mock_page = AsyncMock(
            return_value=(
                200,
                {
                    "pages": [
                        {
                            "found": True,
                            "title": "C++",
                            "text": "C++ is a high-level programming language.",
                            "url": "https://en.wikipedia.org/wiki/C%2B%2B",
                            "permalink": "https://en.wikipedia.org/w/index.php?oldid=99",
                            "revision_id": 99,
                        }
                    ]
                },
            )
        )
        with patch.object(self.tools, "_http_json", mock_page):
            raw = await self.tools.get_wikipedia_page("C++", full=True, as_of="2025-01-01", __event_emitter__=self._emitter)
        data = json.loads(raw)
        self.assertTrue(data["pages"][0]["found"])
        self.assertEqual(mock_page.call_args[0][3], {"titles": ["C++"], "full": True, "as_of": "2025-01-01"})

        # Facts (URL-encoded title with slash/plus/space)
        mock_facts = AsyncMock(
            return_value=(
                200,
                {
                    "found": True,
                    "title": "AC/DC",
                    "description": "Australian rock band",
                    "url": "https://en.wikipedia.org/wiki/AC/DC",
                    "permalink": "https://en.wikipedia.org/w/index.php?oldid=88",
                    "revision_id": 88,
                    "infobox": {"type": "musical artist", "facts": [{"label": "Origin", "value": "Sydney"}]},
                },
            )
        )
        with patch.object(self.tools, "_http_json", mock_facts):
            raw_facts = await self.tools.get_wikipedia_facts("AC/DC", as_of="2025-01-01", __event_emitter__=self._emitter)
        self.assertIn("Sydney", raw_facts)
        self.assertEqual(
            mock_facts.call_args[0][1],
            "https://wikivectors.com/v1/pages/AC%2FDC/facts?as_of=2025-01-01",
        )

        # Tables
        mock_tables = AsyncMock(
            return_value=(
                200,
                {
                    "found": True,
                    "title": "List of countries",
                    "tables_total": 3,
                    "url": "https://en.wikipedia.org/wiki/List_of_countries",
                    "permalink": "https://en.wikipedia.org/w/index.php?oldid=77",
                    "tables": [{"caption": "Countries", "columns": ["Name"], "rows": [["Japan"]]}],
                },
            )
        )
        with patch.object(self.tools, "_http_json", mock_tables):
            raw_tables = await self.tools.get_wikipedia_tables("List of countries", table=2, __event_emitter__=self._emitter)
        self.assertIn("Japan", raw_tables)
        self.assertEqual(
            mock_tables.call_args[0][1],
            "https://wikivectors.com/v1/pages/List%20of%20countries/tables?table=2",
        )

    async def test_errors_never_leak_api_key_and_close_status(self):
        secret = "wv_live_super_secret_987654"
        self.tools.valves.api_key = secret
        mock_http = AsyncMock(
            return_value=(
                401,
                {"error": {"code": "unauthorized", "message": f"Invalid token {secret}"}},
            )
        )
        with patch.object(self.tools, "_http_json", mock_http):
            out = await self.tools.search_wikipedia("Tokyo", __event_emitter__=self._emitter)
        self.assertNotIn(secret, out)
        self.assertIn("401", out)
        statuses = [e for e in self.events if e["type"] == "status"]
        self.assertTrue(statuses[-1]["data"]["done"])

    async def test_sandbox_http_request_path(self):
        sandbox_calls = []

        async def fake_sandbox_http(method, url, params=None, headers=None, json=None, data=None):
            sandbox_calls.append((method, url, headers, json))
            return {
                "status": 200,
                "headers": {},
                "text": '{"results":[]}',
                "json": {"results": []},
            }

        with patch.dict(self.mod.__dict__, {"http_request": fake_sandbox_http}):
            raw = await self.tools.search_wikipedia("Sandbox test")
        self.assertEqual(json.loads(raw)["results"], [])
        self.assertEqual(len(sandbox_calls), 1)
        self.assertEqual(sandbox_calls[0][0], "POST")
        self.assertEqual(sandbox_calls[0][1], "https://wikivectors.com/v1/search")

    async def test_api_key_precedence_fallback_and_cleaning(self):
        # Missing key mentions both WIKIVECTORS_KEY and WIKIVECTORS_API_KEY
        self.tools.valves.api_key = ""
        with patch.dict(os.environ, {}, clear=True):
            out = await self.tools.search_wikipedia("Ada Lovelace", __event_emitter__=self._emitter)
        self.assertIn("WIKIVECTORS_KEY", out)
        self.assertIn("WIKIVECTORS_API_KEY", out)

        # WIKIVECTORS_KEY primary over WIKIVECTORS_API_KEY, and cleans quotes + Bearer
        with patch.dict(
            os.environ,
            {
                "WIKIVECTORS_KEY": '  "Bearer wv_live_primary_key"  ',
                "WIKIVECTORS_API_KEY": "wv_live_alias_key",
            },
            clear=True,
        ):
            self.assertEqual(self.tools._resolve_api_key(), "wv_live_primary_key")

        # Whitespace-only WIKIVECTORS_KEY falls back to cleaned WIKIVECTORS_API_KEY
        with patch.dict(
            os.environ,
            {
                "WIKIVECTORS_KEY": "   ",
                "WIKIVECTORS_API_KEY": 'Bearer "wv_live_alias_quoted"',
            },
            clear=True,
        ):
            self.assertEqual(self.tools._resolve_api_key(), "wv_live_alias_quoted")

        # UserValves > Valves > WIKIVECTORS_KEY > WIKIVECTORS_API_KEY (cleaning quotes & Bearer)
        self.tools.valves.api_key = "'Bearer wv_live_valve_key'"
        with patch.dict(os.environ, {"WIKIVECTORS_KEY": "wv_live_env_key"}, clear=True):
            self.assertEqual(self.tools._resolve_api_key(), "wv_live_valve_key")
            user_valves = self.mod.Tools.UserValves(api_key='  "bearer wv_live_user_key"  ')
            self.assertEqual(
                self.tools._resolve_api_key({"valves": user_valves}),
                "wv_live_user_key",
            )


if __name__ == "__main__":
    unittest.main()
