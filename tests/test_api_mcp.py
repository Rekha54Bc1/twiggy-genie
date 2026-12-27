MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def rpc(client, headers, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", json=body, headers={**MCP_HEADERS, **headers})


def test_eval_token_works_on_mcp(client):
    profile = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
    token = client.post("/api/eval/token", json=profile).json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    tools = rpc(client, auth, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["search_restaurants", "get_menu", "add_to_cart", "view_cart",
                                          "preview_order", "place_order", "track_order", "cancel_order"]
    assert all(t["inputSchema"] and t["outputSchema"] for t in tools)
    menu = rpc(client, auth, "tools/call", {"name": "get_menu", "arguments": {"restaurant_id": "R001"}}).json()
    assert all("peanut" not in d["allergens"] and d["veg_type"] == "veg"
               for d in menu["result"]["structuredContent"]["dishes"])
    bad = rpc(client, auth, "tools/call", {"name": "place_order", "arguments": {"confirmation_id": "x"}}).json()
    assert bad["result"]["isError"]


def test_mcp_needs_a_token(client):
    assert rpc(client, {}, "tools/list").status_code == 401
    assert rpc(client, {"Authorization": "Bearer nope"}, "tools/list").status_code == 401


def test_signup_login_and_bad_input(client):
    body = {"email": "A@b.co", "password": "long-enough", "name": "A", "city": "pune", "allergens": ["nuts"]}
    assert client.post("/api/auth/signup", json=body).status_code == 201
    assert client.post("/api/auth/signup", json=body).status_code == 409
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"email": "a@b.co", "password": "wrong-pass"}).status_code == 401
    token = client.post("/api/auth/login", json={"email": "a@b.co", "password": "long-enough"}).json()["token"]
    me = client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["city"] == "Pune" and me["allergens"] == ["peanut", "tree_nut"]
    client.cookies.clear()
    assert client.get("/api/cart").status_code == 401
    assert client.post("/api/eval/token", json={"allergens": ["sesame"]}).status_code == 422
    assert client.post("/api/eval/token", json={"city": "Goa"}).status_code == 400
