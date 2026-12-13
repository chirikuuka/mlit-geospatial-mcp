"""OWASP boundary & stdio JSON-RPC purity tests for mlit-geospatial-mcp."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from request_processor.handler import handle_request  # noqa: E402
from request_processor.models.api_models import RequestModel  # noqa: E402
import server  # noqa: E402


class TestOwaspMcpBoundary(unittest.TestCase):
    def test_tool_schemas_enforce_strictness_and_backward_compatibility(self) -> None:
        tools = asyncio.run(server.handle_list_tools())
        by_name = {t.name: t for t in tools}

        self.assertEqual(
            set(by_name.keys()),
            {"lookup_tokyo_spatial", "lookup_station_or_address_ranking", "get_multi_api"},
        )

        # Preserve required fields cleanly
        self.assertEqual(by_name["lookup_tokyo_spatial"].inputSchema["required"], ["lat", "lon"])
        self.assertEqual(by_name["lookup_station_or_address_ranking"].inputSchema["required"], ["query"])
        self.assertEqual(
            by_name["get_multi_api"].inputSchema["required"],
            ["lat", "lon", "target_apis"],
        )

        # Integer parity check (P2-04)
        multi_props = by_name["get_multi_api"].inputSchema["properties"]
        self.assertEqual(multi_props["target_apis"]["items"]["type"], "integer")
        self.assertEqual(multi_props["year"]["type"], "integer")
        self.assertEqual(multi_props["quarter"]["type"], "integer")

        for name, tool in by_name.items():
            schema = tool.inputSchema
            self.assertIs(schema.get("additionalProperties"), False, f"{name} must set additionalProperties=False")
            props = schema.get("properties", {})
            for prop_name, prop_schema in props.items():
                prop_type = prop_schema.get("type")
                if prop_type == "string":
                    self.assertIn("maxLength", prop_schema, f"{name}.{prop_name} needs maxLength")
                elif prop_type in ("number", "integer"):
                    self.assertIn("minimum", prop_schema, f"{name}.{prop_name} needs minimum")
                    self.assertIn("maximum", prop_schema, f"{name}.{prop_name} needs maximum")
                elif prop_type == "array":
                    self.assertIn("maxItems", prop_schema, f"{name}.{prop_name} needs maxItems")

    def test_adversarial_inputs_fail_closed_before_backend_with_zero_stdout(self) -> None:
        adversarial_invocations: list[tuple[str, object]] = [
            ("unknown_tool_xyz", {"lat": 35.68, "lon": 139.76}),
            ("lookup_tokyo_spatial", "not-a-dict"),
            ("lookup_tokyo_spatial", {"lat": float("nan"), "lon": 139.76}),
            ("lookup_tokyo_spatial", {"lat": float("inf"), "lon": 139.76}),
            ("lookup_tokyo_spatial", {"lat": 91.0, "lon": 139.76}),
            ("lookup_tokyo_spatial", {"lat": 35.68, "lon": -181.0}),
            ("lookup_tokyo_spatial", {"lat": True, "lon": 139.76}),
            ("lookup_tokyo_spatial", {"lat": 35.68, "lon": 139.76, "extra_field": "evil"}),
            ("lookup_station_or_address_ranking", {"query": ""}),
            ("lookup_station_or_address_ranking", {"query": "x" * 201}),
            ("lookup_station_or_address_ranking", {"query": "渋谷\x00admin"}),
            ("lookup_station_or_address_ranking", {"query": "恵比寿", "limit": 999}),
            ("lookup_station_or_address_ranking", {"query": "恵比寿", "limit": True}),
            ("lookup_station_or_address_ranking", {"query": "$(id); cat /etc/passwd", "extra": 1}),
            ("get_multi_api", {"lat": 35.68, "lon": 139.76, "target_apis": [3.5]}),
            ("get_multi_api", {"lat": 35.68, "lon": 139.76, "target_apis": [True]}),
            ("get_multi_api", {"lat": 35.68, "lon": 139.76, "target_apis": [3], "year": 2024.5}),
            ("get_multi_api", {"lat": 35.68, "lon": 139.76, "target_apis": [3], "quarter": True}),
            ("get_multi_api", {"lat": 35.68, "lon": 139.76, "target_apis": [3], "output_dir": "/tmp/mlit_out"}),
            (
                "get_multi_api",
                {
                    "lat": 35.68,
                    "lon": 139.76,
                    "target_apis": [3],
                    "output_dir": "../../etc/passwd",
                },
            ),
            (
                "get_multi_api",
                {
                    "lat": 35.68,
                    "lon": 139.76,
                    "target_apis": [3],
                    "output_dir": "http://169.254.169.254/latest/meta-data/",
                },
            ),
            (
                "get_multi_api",
                {
                    "lat": 35.68,
                    "lon": 139.76,
                    "target_apis": [3],
                    "output_dir": "a" * 600,
                },
            ),
            (
                "get_multi_api",
                {
                    "lat": "35.68; DROP TABLE deals",
                    "lon": 139.76,
                    "target_apis": [3],
                },
            ),
            (
                "get_multi_api",
                {
                    "lat": 35.68,
                    "lon": 139.76,
                    "target_apis": [3],
                    "unknown_param": "injected",
                },
            ),
        ]

        mock_db = MagicMock()
        mock_db.lookup_carte_7layers.return_value = {"status": "ok"}
        mock_db.lookup_station_or_address_ranking.return_value = {"status": "ok", "ranked_locations": []}

        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with (
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
            patch("spatial_query.TokyoSpatialDB", return_value=mock_db) as mock_db_cls,
            patch("server.handle_request", new_callable=AsyncMock) as mock_hr,
        ):
            # P1-04: Mock returns distinct success so invalid inputs can only return error if validation rejected early
            mock_hr.return_value = {"status": "success", "data": "unexpected_backend_execution"}
            for tool_name, bad_args in adversarial_invocations:
                mock_db_cls.reset_mock()
                mock_hr.reset_mock()
                res = asyncio.run(server.handle_call_tool(tool_name, bad_args))  # type: ignore[arg-type]
                self.assertEqual(len(res), 1)
                text = res[0].text
                self.assertNotIn("Traceback", text)
                parsed = json.loads(text)
                self.assertEqual(parsed.get("status"), "error", f"Expected error status for {(tool_name, bad_args)}")
                mock_hr.assert_not_awaited()
                mock_db_cls.assert_not_called()

            # Verify valid calls execute cleanly and write nothing to stdout
            ok_res = asyncio.run(server.handle_call_tool("lookup_tokyo_spatial", {"lat": 35.662846, "lon": 139.718817}))
            self.assertEqual(json.loads(ok_res[0].text)["status"], "ok")
            mock_db_cls.assert_called_once()

            ok_multi = asyncio.run(
                server.handle_call_tool(
                    "get_multi_api",
                    {"lat": 35.68, "lon": 139.76, "target_apis": [3], "year": 2024.0, "output_dir": "reports/tokyo"},
                )
            )
            self.assertEqual(json.loads(ok_multi[0].text)["status"], "success")
            mock_hr.assert_awaited_once()

            # P2-05: Synthetic internal traceback/path markers returned by backend error dicts are scrubbed
            mock_hr.reset_mock()
            mock_hr.return_value = {
                "status": "error",
                "data": "Traceback (most recent call last): /Users/secret/file.py",
            }
            scrubbed = asyncio.run(
                server.handle_call_tool("get_multi_api", {"lat": 35.68, "lon": 139.76, "target_apis": [3]})
            )
            self.assertEqual(json.loads(scrubbed[0].text), {"status": "error", "data": "Tool execution failed"})

        self.assertEqual(stdout_buf.getvalue(), "", f"MCP server wrote unexpected stdout: {stdout_buf.getvalue()!r}")

    def test_request_model_and_handler_sanitization(self) -> None:
        with self.assertRaises(Exception):
            RequestModel(coordinates=[{"lat": 95.0, "lon": 139.7}], target_apis=[3])
        with self.assertRaises(Exception):
            RequestModel(coordinates=[{"lat": 35.6, "lon": 185.0}], target_apis=[3])
        with self.assertRaises(Exception):
            RequestModel(coordinates=[{"lat": float("nan"), "lon": 139.7}], target_apis=[3])
        with self.assertRaises(Exception):
            RequestModel(coordinates=[{"lat": 35.6, "lon": 139.7}], target_apis=[3.5])  # type: ignore[list-item]
        with self.assertRaises(Exception):
            RequestModel(coordinates=[{"lat": 35.6, "lon": 139.7}], target_apis=[True])
        with self.assertRaises(Exception):
            RequestModel(coordinates=[{"lat": 35.6, "lon": 139.7}], target_apis=[3], year=2024.5)  # type: ignore[arg-type]
        for bad_dir in (
            "/tmp/mlit_out",
            "C:\\temp\\out",
            "../../etc/passwd",
            "..\\..\\win",
            "ok\x00dir",
            "http://169.254.169.254/",
            "x" * 513,
        ):
            with self.assertRaises(Exception, msg=f"Expected rejection for output_dir={bad_dir!r}"):
                RequestModel(coordinates=[{"lat": 35.6, "lon": 139.7}], target_apis=[3], output_dir=bad_dir)

        valid = RequestModel(
            coordinates=[{"lat": 35.68, "lon": 139.76}],
            target_apis=[3],
            year=2024.0,  # type: ignore[arg-type]
            quarter=2,
            output_dir="reports/tokyo",
        )
        self.assertEqual(valid.output_dir, "reports/tokyo")
        self.assertEqual(valid.year, 2024)

        # P2-05: handler.handle_request never leaks internal exception text
        sentinel = "INTERNAL_DB_SECRET_DSN_XYZ"
        with patch("request_processor.handler.GeospatialService") as mock_svc_cls:
            mock_svc_cls.return_value.process_request = AsyncMock(side_effect=RuntimeError(sentinel))
            err_res = asyncio.run(handle_request({"coordinates": [{"lat": 35.68, "lon": 139.76}], "target_apis": [3]}))
        self.assertEqual(err_res["status"], "error")
        self.assertEqual(err_res["data"], "Tool execution failed")
        self.assertNotIn(sentinel, json.dumps(err_res))

    def test_subprocess_import_through_execution_produces_zero_stdout(self) -> None:
        script = "\n".join(
            [
                "import asyncio, json, sys",
                "from unittest.mock import AsyncMock, patch",
                f"sys.path.insert(0, {str(_SRC_DIR)!r})",
                "import server",
                "bad = asyncio.run(server.handle_call_tool('lookup_tokyo_spatial', {'lat': 999, 'lon': 139.7}))",
                "assert json.loads(bad[0].text)['status'] == 'error'",
                "with patch('server.handle_request', new_callable=AsyncMock) as mh:",
                "    mh.return_value = {'status': 'success', 'data': {}}",
                "    ok = asyncio.run(server.handle_call_tool('get_multi_api', {'lat': 35.68, 'lon': 139.76, 'target_apis': [3]}))",
                "    assert json.loads(ok[0].text)['status'] == 'success'",
            ]
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "", f"Import/execution leaked to stdout: {proc.stdout!r}")

    def test_static_ast_forbids_stdout_and_print_in_src(self) -> None:
        offenders: list[str] = []
        for py_file in sorted(_SRC_DIR.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            rel = str(py_file.relative_to(_REPO_ROOT))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name) and node.func.id == "print":
                        stderr_kw = any(
                            kw.arg == "file"
                            and isinstance(kw.value, ast.Attribute)
                            and isinstance(kw.value.value, ast.Name)
                            and kw.value.value.id == "sys"
                            and kw.value.attr == "stderr"
                            for kw in node.keywords
                        )
                        if not stderr_kw:
                            offenders.append(f"{rel}:{node.lineno}:print()")
                    elif (
                        isinstance(node.func, ast.Attribute)
                        and node.func.attr == "write"
                        and isinstance(node.func.value, ast.Attribute)
                        and isinstance(node.func.value.value, ast.Name)
                        and node.func.value.value.id == "sys"
                        and node.func.value.attr == "stdout"
                    ):
                        offenders.append(f"{rel}:{node.lineno}:sys.stdout.write()")
        self.assertEqual(offenders, [], f"Forbidden stdout/print calls in MCP src: {offenders}")


if __name__ == "__main__":
    unittest.main()
