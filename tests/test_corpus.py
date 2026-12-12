import re

import pytest


@pytest.fixture
def client():
    from httpx import ASGITransport, AsyncClient
    from testapps.server import create_corpus_app

    app = create_corpus_app()
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://corpus")


@pytest.mark.asyncio
async def test_validation_empty_quantity_is_422(client):
    async with client as http:
        response = await http.post("/validation/", data={"item": "Widget A", "quantity": ""})
    assert response.status_code == 422
    assert 'role="alert"' in response.text
    assert "quantity is required" in response.text


@pytest.mark.asyncio
async def test_stale_post_hides_the_row_until_get(client):
    async with client as http:
        posted = await http.post("/stale/orders", data={"item": "Widget A", "quantity": "3"})
        listed = await http.get("/stale/")
    assert "Widget A" not in posted.text
    assert "Widget A" in listed.text


@pytest.mark.asyncio
async def test_clean_user_b_does_not_see_user_a_order(client):
    async with client as http:
        await http.post(
            "/clean/login",
            data={"email": "user_a@example.test", "password": "password-a"},
        )
        await http.post("/clean/orders", data={"item": "Widget A", "quantity": "3"})
        await http.post(
            "/clean/login",
            data={"email": "user_b@example.test", "password": "password-b"},
        )
        seen = await http.get("/clean/orders")
    assert "Widget A" not in seen.text


@pytest.mark.asyncio
async def test_empty_user_sees_no_orders_and_no_save(client):
    async with client as http:
        await http.post(
            "/empty/login",
            data={"email": "empty@example.test", "password": "password-empty"},
        )
        seen = await http.get("/empty/")
    assert "No orders yet" in seen.text
    assert ">Save<" not in seen.text


@pytest.mark.asyncio
async def test_closed_shadow_button_is_not_in_light_dom(client):
    async with client as http:
        response = await http.get("/web/closed")
    assert "<order-pad>" in response.text
    light = re.sub(
        r"<script\b[^>]*>.*?</script>",
        "",
        response.text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert "<button>New order</button>" not in light
    assert "<button" not in light.lower()


@pytest.mark.asyncio
async def test_open_shadow_uses_open_mode(client):
    async with client as http:
        response = await http.get("/web/open")
    assert 'mode: "open"' in response.text or "mode:'open'" in response.text


@pytest.mark.asyncio
async def test_dead_page_has_both_buttons(client):
    async with client as http:
        response = await http.get("/dead/")
    assert ">One<" in response.text
    assert ">Two<" in response.text


@pytest.mark.asyncio
async def test_validation_both_fields_returns_item_without_save(client):
    async with client as http:
        response = await http.post(
            "/validation/",
            data={"item": "Widget A", "quantity": "3"},
        )
    assert response.status_code == 200
    assert "Widget A" in response.text
    assert ">Save<" not in response.text


@pytest.mark.asyncio
async def test_unknown_password_is_401_with_invalid_alert(client):
    async with client as http:
        response = await http.post(
            "/clean/login",
            data={"email": "user_a@example.test", "password": "nope"},
        )
    assert response.status_code == 401
    assert 'role="alert"' in response.text
    assert "invalid password" in response.text
    assert 'action="/clean/login"' in response.text


@pytest.mark.asyncio
async def test_clean_user_a_sees_their_order(client):
    async with client as http:
        await http.post(
            "/clean/login",
            data={"email": "user_a@example.test", "password": "password-a"},
        )
        await http.post("/clean/orders", data={"item": "Widget A", "quantity": "3"})
        seen = await http.get("/clean/orders")
    assert "Widget A" in seen.text
