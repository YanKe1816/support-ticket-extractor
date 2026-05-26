import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import urlparse

APP_NAME = "Support Ticket Extractor"
TOOL_NAME = "extract_support_ticket"
BASE_DIR = Path(__file__).resolve().parent
HTML_ROUTES = {
    "/": "index.html",
    "/privacy": "privacy.html",
    "/terms": "terms.html",
    "/support": "support.html",
}

ERROR_CODES = {"missing_field", "invalid_value", "out_of_scope", "internal_error"}

OUTPUT_FIELDS = {
    "issue_type",
    "urgency_label",
    "customer_request",
    "order_id",
    "product_or_service",
    "problem_summary",
    "missing_fields",
    "source_text",
    "errors",
}

INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ticket_text": {
            "type": "string",
            "description": "Raw support ticket text or customer issue message to extract fields from.",
        }
    },
    "required": ["ticket_text"],
    "additionalProperties": False,
}

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "issue_type": {"type": "string"},
        "urgency_label": {"type": "string"},
        "customer_request": {"type": "string"},
        "order_id": {"type": "string"},
        "product_or_service": {"type": "string"},
        "problem_summary": {"type": "string"},
        "missing_fields": {"type": "array", "items": {"type": "string"}},
        "source_text": {"type": "string"},
        "errors": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "message": {"type": "string"},
                },
                "required": ["code", "message"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "issue_type",
        "urgency_label",
        "customer_request",
        "order_id",
        "product_or_service",
        "problem_summary",
        "missing_fields",
        "source_text",
        "errors",
    ],
    "additionalProperties": False,
}

TOOL_CONTRACT = {
    "name": TOOL_NAME,
    "title": APP_NAME,
    "description": (
        "Use this tool when the user provides raw customer support text, a support ticket message, "
        "or customer issue text and wants structured ticket fields extracted. The tool extracts only "
        "explicitly stated information into fixed fields. Do not use it to reply to customers, "
        "resolve tickets, prioritize tickets subjectively, submit tickets, update support systems, "
        "or provide support advice."
    ),
    "inputSchema": INPUT_SCHEMA,
    "outputSchema": OUTPUT_SCHEMA,
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
}

OUT_OF_SCOPE_PATTERNS = [
    re.compile(r"\b(reply|respond|write back)\s+(?:to\s+)?(?:the\s+)?customer\b", re.IGNORECASE),
    re.compile(r"\b(write|draft)\s+(?:an?\s+)?(?:apology|response|reply)\b", re.IGNORECASE),
    re.compile(r"\b(solve|resolve|fix)\s+(?:this\s+)?(?:ticket|issue|problem)\b", re.IGNORECASE),
    re.compile(r"\bprioriti[sz]e\s+(?:this\s+)?(?:ticket|issue)\b", re.IGNORECASE),
    re.compile(r"\bsubmit\s+(?:a\s+|the\s+|this\s+)?ticket\b", re.IGNORECASE),
    re.compile(r"\b(update|edit)\s+(?:a\s+|the\s+)?(?:ticket|support system)\b", re.IGNORECASE),
    re.compile(r"\bwhat\s+should\s+(?:i|we|the support team)\s+do\b", re.IGNORECASE),
    re.compile(r"\bprovide\s+(?:customer\s+)?support advice\b", re.IGNORECASE),
    re.compile(r"\bsummarize\s+unrelated\s+text\b", re.IGNORECASE),
]


def _error(code: str, message: str) -> Dict[str, str]:
    return {"code": code, "message": message}


def _empty_output(source_text: str = "") -> Dict[str, Any]:
    return {
        "issue_type": "",
        "urgency_label": "",
        "customer_request": "",
        "order_id": "",
        "product_or_service": "",
        "problem_summary": "",
        "missing_fields": [],
        "source_text": source_text,
        "errors": [],
    }


def _error_output(code: str, message: str, source_text: str = "") -> Dict[str, Any]:
    output = _empty_output(source_text)
    output["errors"] = [_error(code, message)]
    return output


def _missing_field_output() -> Dict[str, Any]:
    output = _error_output("missing_field", "ticket_text is required.", "")
    output["missing_fields"] = ["ticket_text"]
    return output


def _invalid_value_output() -> Dict[str, Any]:
    return _error_output("invalid_value", "ticket_text must be a non-empty string.", "")


def _out_of_scope_output(source_text: str) -> Dict[str, Any]:
    return _error_output(
        "out_of_scope",
        "Input is out of scope for Support Ticket Extractor. This tool only extracts explicitly stated fields from support ticket text.",
        source_text,
    )


def _json_rpc_error(request_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _clean(value: str) -> str:
    value = re.sub(r"\s+", " ", value.strip())
    value = re.sub(r"^[\s:;,\-#]+", "", value)
    value = re.sub(r"[\s.;]+$", "", value)
    return value.strip()


def _first_match(text: str, patterns: List[str]) -> str:
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if match:
            return _clean(match.group(1))
    return ""


def _first_sentence(text: str) -> str:
    parts = re.split(r"(?<=[.!?])\s+", text.strip(), maxsplit=1)
    return _clean(parts[0]) if parts else ""


def _is_out_of_scope(text: str) -> bool:
    return any(pattern.search(text) for pattern in OUT_OF_SCOPE_PATTERNS)


def _extract_urgency(text: str) -> str:
    labeled = _first_match(
        text,
        [
            r"\burgency\s*:\s*([^\n\r.;]+)",
            r"\bpriority\s*:\s*([^\n\r.;]+)",
            r"\bseverity\s*:\s*([^\n\r.;]+)",
        ],
    )
    if labeled:
        return labeled

    for explicit in ["urgent", "asap", "immediately", "high priority", "low priority", "medium priority"]:
        if re.search(rf"\b{re.escape(explicit)}\b", text, re.IGNORECASE):
            return explicit
    return ""


def extract_support_ticket(ticket_text: str) -> Dict[str, Any]:
    if _is_out_of_scope(ticket_text):
        return _out_of_scope_output(ticket_text)

    output = _empty_output(ticket_text)
    output["issue_type"] = _first_match(
        ticket_text,
        [
            r"\bissue\s*type\s*:\s*([^\n\r.;]+)",
            r"\bcategory\s*:\s*([^\n\r.;]+)",
            r"\btype\s*:\s*([^\n\r.;]+)",
        ],
    )
    output["urgency_label"] = _extract_urgency(ticket_text)
    output["customer_request"] = _first_match(
        ticket_text,
        [
            r"\bcustomer\s*request\s*:\s*([^\n\r.]+)",
            r"\brequest\s*:\s*([^\n\r.]+)",
            r"\b(?:i|we)\s+(?:need|want|would like|request)\s+([^.!?\n\r]+)",
            r"\bplease\s+([^.!?\n\r]+)",
        ],
    )
    output["order_id"] = _first_match(
        ticket_text,
        [
            r"\border\s*(?:id|number|#)\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9\-_.]*)",
            r"\b(?:order|ord)\s*[:#]\s*([A-Za-z0-9][A-Za-z0-9\-_.]*)",
        ],
    )
    output["product_or_service"] = _first_match(
        ticket_text,
        [
            r"\bproduct(?:\s+or\s+service)?\s*:\s*([^\n\r.;]+)",
            r"\bservice\s*:\s*([^\n\r.;]+)",
            r"\bsubscription\s*:\s*([^\n\r.;]+)",
        ],
    )
    output["problem_summary"] = _first_match(
        ticket_text,
        [
            r"\bproblem\s*(?:summary)?\s*:\s*([^\n\r]+)",
            r"\bissue\s*:\s*([^\n\r]+)",
            r"\bmessage\s*:\s*([^\n\r]+)",
        ],
    )
    if not output["problem_summary"]:
        output["problem_summary"] = _first_sentence(ticket_text)

    extractable_fields = [
        "issue_type",
        "urgency_label",
        "customer_request",
        "order_id",
        "product_or_service",
        "problem_summary",
    ]
    output["missing_fields"] = [field for field in extractable_fields if output[field] == ""]
    return output


def _tool_result(structured: Dict[str, Any]) -> Dict[str, Any]:
    text = "Extracted explicitly stated support ticket fields."
    if structured["errors"]:
        text = "Support ticket extraction failed with a structured error."

    result = {
        "content": [{"type": "text", "text": text}],
        "structuredContent": structured,
    }
    if structured["errors"]:
        result["isError"] = True
    return result


def handle_rpc(payload: Dict[str, Any]) -> Dict[str, Any]:
    request_id = payload.get("id")
    method = payload.get("method")
    params = payload.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": APP_NAME, "version": "1.0.0"},
                "capabilities": {"tools": {}},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": [TOOL_CONTRACT]}}

    if method == "tools/call":
        if params.get("name") != TOOL_NAME:
            return _json_rpc_error(request_id, -32602, "Invalid tool name.")

        arguments = params.get("arguments") or {}
        if "ticket_text" not in arguments:
            return {"jsonrpc": "2.0", "id": request_id, "result": _tool_result(_missing_field_output())}

        ticket_text = arguments.get("ticket_text")
        if not isinstance(ticket_text, str) or ticket_text.strip() == "":
            return {"jsonrpc": "2.0", "id": request_id, "result": _tool_result(_invalid_value_output())}

        try:
            structured = extract_support_ticket(ticket_text)
        except Exception:
            structured = _error_output("internal_error", "An unexpected internal error occurred.", ticket_text)
        return {"jsonrpc": "2.0", "id": request_id, "result": _tool_result(structured)}

    return _json_rpc_error(request_id, -32601, "Method not found.")


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, body: Dict[str, Any]) -> None:
        encoded = json.dumps(body, sort_keys=True).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _send_text(self, code: int, body: str) -> None:
        encoded = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _send_html_file(self, filename: str) -> None:
        body = (BASE_DIR / filename).read_text(encoding="utf-8")
        encoded = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in HTML_ROUTES:
            self._send_html_file(HTML_ROUTES[path])
            return
        if path == "/health":
            self._send_json(200, {"status": "ok", "app": APP_NAME})
            return
        if path == "/.well-known/openai-apps-challenge":
            self._send_text(200, os.getenv("OPENAI_APPS_CHALLENGE", "test"))
            return
        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/mcp":
            self._send_json(404, {"error": "not_found"})
            return

        content_length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(content_length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "invalid_json"})
            return

        self._send_json(200, handle_rpc(payload))


def create_server(host: str = "0.0.0.0", port: int = 8000) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)


def serve() -> Tuple[str, int]:
    port = int(os.getenv("PORT", "8000"))
    host = "0.0.0.0"
    print(f"Server running on {host}:{port}")
    server = create_server(host, port)
    server.serve_forever()
    return host, port


if __name__ == "__main__":
    serve()
