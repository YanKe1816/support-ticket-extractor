import json
import os
import threading
import urllib.request

from server import ERROR_CODES, OUTPUT_FIELDS, OUTPUT_SCHEMA, TOOL_NAME, create_server

server = None
port = None


def setup_module(_module):
    global server, port
    server = create_server("127.0.0.1", 0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()


def teardown_module(_module):
    server.shutdown()
    server.server_close()


def request(method, path, body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req) as resp:
        return resp.status, resp.read().decode("utf-8"), dict(resp.headers)


def rpc(method, params=None, req_id=1):
    payload = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    status, raw, _headers = request("POST", "/mcp", payload)
    return status, json.loads(raw)


def call_tool(arguments, req_id=1):
    return rpc("tools/call", {"name": TOOL_NAME, "arguments": arguments}, req_id)


def structured(data):
    return data["result"]["structuredContent"]


def assert_output_shape(content):
    assert set(content) == OUTPUT_FIELDS
    for field in [
        "issue_type",
        "urgency_label",
        "customer_request",
        "order_id",
        "product_or_service",
        "problem_summary",
        "source_text",
    ]:
        assert isinstance(content[field], str)
    assert isinstance(content["missing_fields"], list)
    assert isinstance(content["errors"], list)
    for error in content["errors"]:
        assert set(error) == {"code", "message"}
        assert error["code"] in ERROR_CODES


def sample_ticket():
    return (
        "Issue type: shipping delay. Urgency: urgent. Customer request: refund the shipping fee. "
        "Order ID: ORD-12345. Product: Premium Coffee Maker. Problem: the order has not arrived after 10 days."
    )


def test_get_home_returns_200():
    status, _body, _headers = request("GET", "/")
    assert status == 200


def test_get_home_is_human_readable_html_not_raw_json():
    _status, body, headers = request("GET", "/")
    assert "text/html" in headers["Content-Type"]
    assert "<html" in body.lower()
    assert not body.strip().startswith("{")


def test_get_home_mentions_support_ticket_extractor():
    _status, body, _headers = request("GET", "/")
    assert "Support Ticket Extractor" in body


def test_get_home_explains_what_the_app_does():
    _status, body, _headers = request("GET", "/")
    assert "Extracts structured support ticket fields from provided customer support text." in body
    assert "Extracts requested action" in body
    assert "Returns a fixed structured JSON result" in body


def test_get_home_explains_what_the_app_does_not_do():
    _status, body, _headers = request("GET", "/")
    assert "Does not reply to customers" in body
    assert "Does not create, submit, or update tickets" in body
    assert "Does not store request data" in body


def test_get_home_contains_review_links():
    _status, body, _headers = request("GET", "/")
    for path in ["/privacy", "/terms", "/support", "/health"]:
        assert path in body


def test_get_privacy_returns_200():
    status, _body, _headers = request("GET", "/privacy")
    assert status == 200


def test_get_privacy_says_submitted_ticket_text_is_not_stored():
    _status, body, _headers = request("GET", "/privacy")
    assert "does not store submitted ticket text" in body
    assert "read-only and stateless" in body


def test_get_privacy_mentions_support_email():
    _status, body, _headers = request("GET", "/privacy")
    assert "sidcraigau@gmail.com" in body


def test_get_terms_returns_200():
    status, _body, _headers = request("GET", "/terms")
    assert status == 200


def test_get_terms_says_app_does_not_create_submit_or_modify_tickets():
    _status, body, _headers = request("GET", "/terms")
    assert "does not create, submit, or modify support tickets" in body


def test_get_terms_mentions_support_email():
    _status, body, _headers = request("GET", "/terms")
    assert "sidcraigau@gmail.com" in body


def test_get_support_returns_200():
    status, _body, _headers = request("GET", "/support")
    assert status == 200


def test_get_support_mentions_support_email():
    _status, body, _headers = request("GET", "/support")
    assert "sidcraigau@gmail.com" in body
    assert "MCP behavior issues" in body
    assert "Unexpected structured output" in body


def test_get_health_returns_status_ok_and_app_name():
    status, body, _headers = request("GET", "/health")
    assert status == 200
    assert json.loads(body) == {"app": "Support Ticket Extractor", "status": "ok"}


def test_get_openai_apps_challenge_returns_env_token(monkeypatch):
    monkeypatch.setenv("OPENAI_APPS_CHALLENGE", "review-token-123")
    status, body, headers = request("GET", "/.well-known/openai-apps-challenge")
    assert status == 200
    assert "text/plain" in headers["Content-Type"]
    assert body == "review-token-123"


def test_post_mcp_still_works():
    status, data = rpc("tools/list")
    assert status == 200
    assert data["jsonrpc"] == "2.0"


def test_initialize_still_works():
    status, data = rpc("initialize")
    assert status == 200
    result = data["result"]
    assert result["protocolVersion"] == "2024-11-05"
    assert result["serverInfo"] == {"name": "Support Ticket Extractor", "version": "1.0.0"}
    assert result["capabilities"] == {"tools": {}}


def test_tools_list_still_returns_extract_support_ticket():
    status, data = rpc("tools/list")
    assert status == 200
    tools = data["result"]["tools"]
    assert len(tools) == 1
    assert tools[0]["name"] == "extract_support_ticket"
    assert tools[0]["title"] == "Support Ticket Extractor"


def test_tools_list_still_includes_input_schema():
    _status, data = rpc("tools/list")
    tool = data["result"]["tools"][0]
    assert tool["inputSchema"] == {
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


def test_tools_list_still_includes_output_schema():
    _status, data = rpc("tools/list")
    assert data["result"]["tools"][0]["outputSchema"] == OUTPUT_SCHEMA


def test_tools_list_still_includes_annotations():
    _status, data = rpc("tools/list")
    assert data["result"]["tools"][0]["annotations"] == {
        "readOnlyHint": True,
        "destructiveHint": False,
        "openWorldHint": False,
    }


def test_tools_call_still_returns_structured_content():
    _status, data = call_tool({"ticket_text": sample_ticket()})
    assert "structuredContent" in data["result"]
    assert set(data["result"]) == {"content", "structuredContent"}


def test_tools_call_output_still_matches_output_schema():
    _status, data = call_tool({"ticket_text": sample_ticket()})
    content = structured(data)
    assert_output_shape(content)
    assert set(content) == set(OUTPUT_SCHEMA["properties"])
    assert set(content) == set(OUTPUT_SCHEMA["required"])


def test_valid_support_ticket_extraction_still_works():
    _status, data = call_tool({"ticket_text": sample_ticket()})
    content = structured(data)
    assert_output_shape(content)
    assert content["issue_type"] == "shipping delay"
    assert content["urgency_label"] == "urgent"
    assert content["customer_request"] == "refund the shipping fee"
    assert content["order_id"] == "ORD-12345"
    assert content["product_or_service"] == "Premium Coffee Maker"
    assert content["problem_summary"] == "the order has not arrived after 10 days"
    assert content["missing_fields"] == []
    assert content["errors"] == []


def test_missing_ticket_text_still_returns_missing_field():
    _status, data = call_tool({})
    content = structured(data)
    assert_output_shape(content)
    assert data["result"]["isError"] is True
    assert content["missing_fields"] == ["ticket_text"]
    assert content["errors"] == [{"code": "missing_field", "message": "ticket_text is required."}]


def test_empty_ticket_text_still_returns_invalid_value():
    for value in ("", "   ", None, 123, []):
        _status, data = call_tool({"ticket_text": value})
        content = structured(data)
        assert_output_shape(content)
        assert data["result"]["isError"] is True
        assert content["errors"] == [{"code": "invalid_value", "message": "ticket_text must be a non-empty string."}]


def test_out_of_scope_advice_or_reply_request_still_returns_out_of_scope():
    for text in [
        "Write an apology to the customer about this delay.",
        "Please solve this ticket and tell the team what to do.",
    ]:
        _status, data = call_tool({"ticket_text": text})
        content = structured(data)
        assert_output_shape(content)
        assert data["result"]["isError"] is True
        assert content["errors"][0]["code"] == "out_of_scope"


def test_repeated_same_input_returns_identical_output():
    params = {"name": TOOL_NAME, "arguments": {"ticket_text": sample_ticket()}}
    _s1, d1 = rpc("tools/call", params, 101)
    _s2, d2 = rpc("tools/call", params, 102)
    _s3, d3 = rpc("tools/call", params, 103)
    assert structured(d1) == structured(d2) == structured(d3)
