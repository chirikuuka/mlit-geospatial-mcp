"""
MCPサーバーのエントリポイント。
ツールのリスト取得やツール呼び出しのハンドラを提供する。
"""

import json
import logging
import math
import re
import sys
import uuid
from pathlib import Path
from typing import Any

import anyio
import mcp.types as types
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server

# Ensure src directory is in sys.path for local module resolution
_SRC_DIR = str(Path(__file__).resolve().parent)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from tools import API_SPECS, TOOLS  # noqa: E402
from utils.payload import build_payload  # noqa: E402


def __getattr__(name: str) -> Any:
    if name == "handle_request":
        from request_processor.handler import handle_request as _hr
        globals()["handle_request"] = _hr
        return _hr
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# ロガー設定
logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger(__name__)


def _error_text_content(message: str) -> list[types.TextContent]:
    return [
        types.TextContent(
            type="text",
            text=json.dumps({"status": "error", "error": message}, ensure_ascii=False),
        )
    ]


def _parse_bounded_float(value: Any, name: str, min_val: float, max_val: float) -> float:
    if isinstance(value, bool) or isinstance(value, (list, dict, tuple, set)) or value is None:
        raise ValueError(f"Invalid {name}: expected finite number")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {name}: expected finite number") from exc
    if not math.isfinite(parsed) or parsed < min_val or parsed > max_val:
        raise ValueError(f"Invalid {name}: must be between {min_val} and {max_val}")
    return parsed


def _parse_bounded_int(value: Any, name: str, min_val: int, max_val: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"Invalid {name}: expected integer between {min_val} and {max_val}")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        parsed = int(value)
    else:
        raise ValueError(f"Invalid {name}: expected integer between {min_val} and {max_val}")
    if parsed < min_val or parsed > max_val:
        raise ValueError(f"Invalid {name}: must be between {min_val} and {max_val}")
    return parsed


def _is_safe_output_dir(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    if "\x00" in value or len(value) > 512 or "://" in value:
        return False
    stripped = value.strip()
    if stripped.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", stripped):
        return False
    parts = [part for part in stripped.replace("\\", "/").split("/") if part]
    return ".." not in parts


def _sanitize_backend_result(result: Any) -> Any:
    if isinstance(result, dict) and result.get("status") == "error":
        raw_detail = str(result.get("data", ""))
        if any(marker in raw_detail for marker in ("Traceback", "/Users/", "/home/", "C:\\")):
            return {"status": "error", "data": "Tool execution failed"}
    return result


server = Server("mlit-geospatial-mcp")


LOOKUP_TOKYO_SPATIAL_TOOL = types.Tool(
    name="lookup_tokyo_spatial",
    description=(
        "【超高速ローカル空間検索】外部API通信ゼロ（所要時間1〜4ミリ秒）。\n"
        "東京都の指定座標 (lat, lon) から、物件カルテ・SorAi 物件診断に必要な公的オープンデータ（7系統または全13系統）と独自指標「Sorai Index」を一撃で判定して即答します。\n"
        "1. 用途地域（建蔽率・容積率）\n"
        "2. 地価公示標準地価格（最新相場・前年比変動率・駅距離）\n"
        "3. 小学校区・中学校区（学校名・所在地・自治体）\n"
        "4. 洪水浸水想定区域（最大浸水深ランク・河川名）\n"
        "5. 土砂災害警戒区域（急傾斜等・イエロー/レッド区域判定）\n"
        "6. 近傍医療機関（半径1.2km・標榜科目・救急指定）\n"
        "7. 近傍保育施設（半径1.0km）\n"
        "※ comprehensive=True 指定時は追加6系統（防火・液状化・盛土・高潮津波・2050年将来人口推計・地区計画）および独自指標「sorai_index」（100点満点総合スコア・4大ピラー内訳・静寂単価効率指数・2050年実需持続性指数・現地内見チェックポイント）も一括返却します。\n"
        "※境界線上や複数用途地域にまたがる場合は ambiguous として複数候補を安全に返却します。"
    ),
    inputSchema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "lat": {
                "type": "number",
                "minimum": -90.0,
                "maximum": 90.0,
                "description": "対象地点の緯度（10進法、小数。例: 35.662846）",
            },
            "lon": {
                "type": "number",
                "minimum": -180.0,
                "maximum": 180.0,
                "description": "対象地点の経度（10進法、小数。例: 139.718817）",
            },
            "comprehensive": {
                "type": "boolean",
                "description": "Trueの場合、追加6系統（防火・液状化・盛土・高潮津波・将来人口推計・地区計画）を含めた全13系統の総合カルテと独自指標「sorai_index」を一括返却します（デフォルト: False）。",
            },
        },
        "required": ["lat", "lon"],
    },
)

LOOKUP_STATION_ADDRESS_RANKING_TOOL = types.Tool(
    name="lookup_station_or_address_ranking",
    description=(
        "【SorAi 番地・駅 1秒格付け（アドレス診断）】外部API通信ゼロ（所要時間2〜8ミリ秒）。\n"
        "東京都内の駅名（例: 「恵比寿」「中野」）または住所（例: 「渋谷区恵比寿3丁目」）から、"
        "周辺の地価公示標準地・番地ごとの住環境・地盤・静寂単価効率を13レイヤー空間DBで即時診断し、"
        "100点満点総合スコア（Sorai Index）降順で格付けランキングとエリア要約・推奨番地を出力します。\n"
        "・同じ駅周辺でも用途地域や微地形により生じるスコア差を可視化\n"
        "・隠れ静寂立地（高住環境×適正公示地価水準）の自動判定\n"
        "・上限25地点キャップ（Fail-Closed防護）"
    ),
    inputSchema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "query": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200,
                "description": "検索対象の駅名または住所（例: '恵比寿', '中野', '渋谷区恵比寿3丁目'）。全角・半角・先頭の『東京都』・末尾の『駅』は自動正規化されます。",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20,
                "description": "返却する上位番地ランキング件数（デフォルト: 12、最小: 1、最大: 20）。",
                "default": 12,
            },
        },
        "required": ["query"],
    },
)


@server.list_tools()
async def handle_list_tools():
    """
    利用可能なツール一覧を取得する。

    Returns:
        TOOLS:ツール定義のリスト
    """
    return [LOOKUP_TOKYO_SPATIAL_TOOL, LOOKUP_STATION_ADDRESS_RANKING_TOOL] + TOOLS


@server.call_tool()
async def handle_call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    """
    MCPから呼び出されたtoolを実行する。
    """
    rid = uuid.uuid4().hex
    logger.info(f"Tool called: {name} (request_id: {rid})")

    if not isinstance(arguments, dict):
        return _error_text_content("Invalid arguments: expected object")

    if name == "lookup_tokyo_spatial":
        extra_keys = set(arguments.keys()) - {"lat", "lon", "comprehensive"}
        if extra_keys:
            return _error_text_content(f"Unexpected argument(s): {', '.join(sorted(extra_keys))}")
        try:
            lat = _parse_bounded_float(arguments.get("lat"), "lat", -90.0, 90.0)
            lon = _parse_bounded_float(arguments.get("lon"), "lon", -180.0, 180.0)
        except ValueError as exc:
            return _error_text_content(str(exc))
        raw_comp = arguments.get("comprehensive", False)
        if raw_comp is not None and not isinstance(raw_comp, bool):
            return _error_text_content("Invalid comprehensive: expected boolean")
        is_comprehensive = bool(raw_comp) if raw_comp is not None else False

        try:
            from spatial_query import TokyoSpatialDB

            db = TokyoSpatialDB()
            try:
                if is_comprehensive:
                    result = db.lookup_comprehensive_13layers(lat, lon)
                else:
                    result = db.lookup_carte_7layers(lat, lon)
            finally:
                db.close()
        except Exception:
            logger.error(f"lookup_tokyo_spatial failed (request_id: {rid})")
            return _error_text_content("Tool execution failed")

        return [
            types.TextContent(
                type="text",
                text=json.dumps(result, ensure_ascii=False, indent=2),
            )
        ]

    if name == "lookup_station_or_address_ranking":
        extra_keys = set(arguments.keys()) - {"query", "limit"}
        if extra_keys:
            return _error_text_content(f"Unexpected argument(s): {', '.join(sorted(extra_keys))}")
        raw_query = arguments.get("query")
        if not isinstance(raw_query, str) or "\x00" in raw_query:
            return _error_text_content("Invalid query: expected non-empty string")
        query = raw_query.strip()
        if not query or len(query) > 200:
            return _error_text_content("Invalid query: length must be between 1 and 200")
        raw_limit = arguments.get("limit")
        if raw_limit is None:
            limit = 12
        elif isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or raw_limit < 1 or raw_limit > 20:
            return _error_text_content("Invalid limit: expected integer between 1 and 20")
        else:
            limit = raw_limit

        try:
            from spatial_query import TokyoSpatialDB

            db = TokyoSpatialDB()
            try:
                result = db.lookup_station_or_address_ranking(query, limit=limit)
            finally:
                db.close()
        except Exception:
            logger.error(f"lookup_station_or_address_ranking failed (request_id: {rid})")
            return _error_text_content("Tool execution failed")

        return [
            types.TextContent(
                type="text",
                text=json.dumps(result, ensure_ascii=False, indent=2),
            )
        ]

    if name not in API_SPECS:
        return _error_text_content("Unknown tool")

    spec = API_SPECS[name]
    allowed_keys = {"lat", "lon", "target_apis"} | set(spec.allowed_params)
    extra_keys = set(arguments.keys()) - allowed_keys
    if extra_keys:
        return _error_text_content(f"Unexpected argument(s): {', '.join(sorted(extra_keys))}")

    try:
        _parse_bounded_float(arguments.get("lat"), "lat", -90.0, 90.0)
        _parse_bounded_float(arguments.get("lon"), "lon", -180.0, 180.0)
    except ValueError as exc:
        return _error_text_content(str(exc))

    if "target_apis" in arguments and arguments["target_apis"] is not None:
        raw_apis = arguments["target_apis"]
        if not isinstance(raw_apis, list) or len(raw_apis) > 30:
            return _error_text_content("Invalid target_apis: expected array of at most 30 integers (1-30)")
        try:
            for item in raw_apis:
                _parse_bounded_int(item, "target_apis item", 1, 30)
        except ValueError as exc:
            return _error_text_content(str(exc))

    for int_field, lo, hi in (("year", 1995, 2100), ("quarter", 1, 4)):
        if int_field in arguments and arguments[int_field] is not None:
            try:
                _parse_bounded_int(arguments[int_field], int_field, lo, hi)
            except ValueError as exc:
                return _error_text_content(str(exc))

    if "output_dir" in arguments and arguments["output_dir"] is not None:
        if not _is_safe_output_dir(arguments["output_dir"]):
            return _error_text_content("Invalid output_dir: absolute paths, traversal, scheme, or length limit exceeded")

    try:
        payload = build_payload(
            spec=spec,
            args=arguments,
        )
        logger.info(f"payload:{payload}")
        handler = getattr(sys.modules[__name__], "handle_request")
        result = _sanitize_backend_result(await handler(payload))
    except Exception:
        logger.error(f"{name} failed (request_id: {rid})")
        return _error_text_content("Tool execution failed")

    return [
        types.TextContent(
            type="text",
            text=json.dumps(result, ensure_ascii=False, indent=2),
        )
    ]


async def _main() -> None:
    """
    MCPサーバーのメイン処理。
    イベントループを実行する。
    """
    async with stdio_server() as (read, write):
        caps = server.get_capabilities(
            notification_options=NotificationOptions(), experimental_capabilities={}
        )

        init_opts = InitializationOptions(
            server_name="mlit-geospatial-mcp", server_version="0.1.0", capabilities=caps
        )

        logger.info("MCP server starting...")
        await server.run(read, write, init_opts)


if __name__ == "__main__":
    anyio.run(_main)
