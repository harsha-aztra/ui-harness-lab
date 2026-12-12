import asyncio
import html
import time
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

ACCOUNTS = {
    "user_a@example.test": "password-a",
    "user_b@example.test": "password-b",
    "empty@example.test": "password-empty",
}

# One store for the process. create_corpus_app clears it so each app starts empty.
ORDERS: dict[str, list[dict[str, str]]] = {"clean": [], "stale": []}

_CLOSED_PAD = """<script>
customElements.define("order-pad", class extends HTMLElement {
  constructor() {
    super();
    const root = this.attachShadow({mode: "closed"});
    root.innerHTML = "<button type='button'>New order</button>";
  }
});
</script>
<order-pad></order-pad>"""

_OPEN_PAD = _CLOSED_PAD.replace('{mode: "closed"}', '{mode: "open"}')


def _page(body: str) -> str:
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        "<title>Corpus</title></head><body>"
        f"{body}</body></html>"
    )


def _html(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(_page(body), status_code=status)


def _session(body: str, email: str) -> HTMLResponse:
    response = _html(body)
    response.set_cookie("lab_user", email, path="/")
    return response


def _login_form(action: str, alert: str = "") -> str:
    notice = ""
    if alert:
        notice = f'<p role="alert">{html.escape(alert)}</p>'
    return (
        f"{notice}"
        f'<form method="post" action="{action}">'
        '<label>Email <input name="email" type="email"></label>'
        '<label>Password <input name="password" type="password"></label>'
        '<button type="submit">Sign in</button>'
        "</form>"
    )


def _item_form(action: str, item: str = "", quantity: str = "") -> str:
    item_attr = f' value="{html.escape(item, quote=True)}"' if item else ""
    quantity_attr = f' value="{html.escape(quantity, quote=True)}"' if quantity else ""
    return (
        f'<form method="post" action="{action}">'
        f'<label>Item <input name="item"{item_attr}></label>'
        f'<label>Quantity <input name="quantity"{quantity_attr}></label>'
        '<button type="submit">Save</button>'
        "</form>"
    )


def _rows(bucket: str, owner: str | None = None) -> str:
    chosen = ORDERS[bucket]
    if owner is not None:
        chosen = [row for row in chosen if row["owner"] == owner]
    items = "".join(
        f"<li>{html.escape(row['item'])} {html.escape(row['quantity'])}</li>"
        for row in chosen
    )
    return f"<ul>{items}</ul>"


async def _form(request: Request) -> dict[str, str]:
    raw = (await request.body()).decode("utf-8")
    parsed = parse_qs(raw, keep_blank_values=True)
    return {key: values[0] for key, values in parsed.items() if values}


def _authenticated(form: dict[str, str]) -> str | None:
    email = form.get("email", "")
    if ACCOUNTS.get(email) == form.get("password", ""):
        return email
    return None


def create_corpus_app() -> FastAPI:
    ORDERS["clean"].clear()
    ORDERS["stale"].clear()
    app = FastAPI()

    @app.get("/clean/login")
    async def clean_login_form() -> HTMLResponse:
        return _html(_login_form("/clean/login"))

    @app.post("/clean/login")
    async def clean_login(request: Request) -> HTMLResponse:
        email = _authenticated(await _form(request))
        if email is None:
            form = _login_form("/clean/login", "invalid password")
            return _html(form, status=401)
        body = '<p>Signed in</p><a href="/clean/orders">Orders</a>'
        return _session(body, email)

    @app.get("/clean/orders")
    async def clean_orders(request: Request) -> HTMLResponse:
        owner = request.cookies.get("lab_user", "")
        body = _rows("clean", owner) + _item_form("/clean/orders")
        return _html(body)

    @app.post("/clean/orders")
    async def clean_save(request: Request) -> HTMLResponse:
        form = await _form(request)
        owner = request.cookies.get("lab_user", "")
        ORDERS["clean"].append(
            {
                "item": form.get("item", ""),
                "quantity": form.get("quantity", ""),
                "owner": owner,
            }
        )
        body = _rows("clean", owner) + _item_form("/clean/orders")
        return _html(body)

    @app.get("/validation/")
    async def validation_form() -> HTMLResponse:
        return _html(_item_form("/validation/"))

    @app.post("/validation/")
    async def validation_save(request: Request) -> HTMLResponse:
        form = await _form(request)
        if form.get("quantity", "").strip() == "":
            alert = '<p role="alert" aria-live="assertive">quantity is required</p>'
            form_html = _item_form("/validation/", item=form.get("item", ""))
            return _html(alert + form_html, status=422)
        return _html(f"<p>{html.escape(form.get('item', ''))}</p>")

    @app.get("/empty/")
    async def empty_orders(request: Request) -> HTMLResponse:
        if request.cookies.get("lab_user") != "empty@example.test":
            return _html(_login_form("/empty/login"))
        return _html("<p>No orders yet</p>")

    @app.post("/empty/login")
    async def empty_login(request: Request) -> HTMLResponse:
        email = _authenticated(await _form(request))
        if email is None:
            return _html(_login_form("/empty/login"), status=401)
        body = '<p>Signed in</p><a href="/empty/">Orders</a>'
        return _session(body, email)

    @app.get("/stale/")
    async def stale_list() -> HTMLResponse:
        return _html(_rows("stale") + _item_form("/stale/orders"))

    @app.post("/stale/orders")
    async def stale_save(request: Request) -> HTMLResponse:
        form = await _form(request)
        ORDERS["stale"].append(
            {
                "item": form.get("item", ""),
                "quantity": form.get("quantity", ""),
                "owner": request.cookies.get("lab_user", ""),
            }
        )
        hidden = _rows_except_last("stale")
        button = '<button type="button">Refresh view</button>'
        return _html(hidden + button + _item_form("/stale/orders"))

    @app.get("/web/closed")
    async def web_closed() -> HTMLResponse:
        return _html(_CLOSED_PAD)

    @app.get("/web/open")
    async def web_open() -> HTMLResponse:
        return _html(_OPEN_PAD)

    @app.get("/slow/")
    def slow_page() -> HTMLResponse:
        # Corpus cold start. The sleep stays here, not in runner.py.
        time.sleep(8)
        return _html('<button type="button">Ready</button>')

    @app.get("/federated/login")
    async def federated_login_form() -> HTMLResponse:
        # Federated buttons ABOVE the form, the shape that broke the gate:
        # "Continue with Google" matches the submit-name pattern and comes
        # first in DOM order, so a naive .first clicked it and nothing
        # happened to the password form.
        buttons = (
            '<button type="button">Continue with Google</button>'
            '<button type="button">Continue with Microsoft</button>'
        )
        return _html(buttons + _login_form("/federated/login"))

    @app.post("/federated/login")
    async def federated_login(request: Request) -> HTMLResponse:
        email = _authenticated(await _form(request))
        if email is None:
            form = _login_form("/federated/login", "invalid password")
            return _html(form, status=401)
        return _session('<p>Signed in</p>', email)

    @app.get("/expired/")
    async def expired_start() -> HTMLResponse:
        body = (
            "<p>Signed in</p>"
            '<form method="get" action="/expired/gone">'
            '<button type="submit">Continue</button>'
            "</form>"
        )
        return _html(body)

    @app.get("/expired/gone")
    async def expired_gone() -> HTMLResponse:
        return _html(_login_form("/clean/login"))

    # Two steps, and the identifier is not called "email". Nothing the
    # deterministic gate knows how to drive: there is no password field on
    # the first page and no field matching _EMAIL_FIELD on it either, so
    # this is the shape that has to escalate to the agent.
    @app.get("/stepped/login")
    async def stepped_login_form() -> HTMLResponse:
        body = (
            '<form method="post" action="/stepped/next">'
            '<label>Work email '
            '<input name="identifier" type="text"></label>'
            '<button type="submit">Next</button>'
            "</form>"
        )
        return _html(body)

    @app.post("/stepped/next")
    async def stepped_next(request: Request) -> HTMLResponse:
        form = await _form(request)
        identifier = form.get("identifier", "")
        if identifier not in ACCOUNTS:
            return _html(
                '<p role="alert">unknown account</p>'
                '<form method="post" action="/stepped/next">'
                '<label>Work email '
                '<input name="identifier" type="text"></label>'
                '<button type="submit">Next</button>'
                "</form>",
                status=401,
            )
        return _html(
            f'<p>Signing in as {html.escape(identifier)}</p>'
            '<form method="post" action="/stepped/login">'
            f'<input name="email" type="hidden" '
            f'value="{html.escape(identifier, quote=True)}">'
            '<label>Password <input name="password" type="password"></label>'
            '<button type="submit">Sign in</button>'
            "</form>",
        )

    @app.post("/stepped/login")
    async def stepped_login(request: Request) -> HTMLResponse:
        email = _authenticated(await _form(request))
        if email is None:
            return _html('<p role="alert">invalid password</p>', status=401)
        return _session("<p>Signed in</p>", email)

    # Optimistic UI: the row appears the instant you click Save, a spinner
    # runs while the write is in flight, and the server then rejects it and
    # the row goes away again. During that window the page shows a success
    # that never happened -- which is exactly the window the loop used to
    # adjudicate in, because _settled returned as soon as the spinner
    # appeared.
    @app.get("/optimistic/")
    async def optimistic_page() -> HTMLResponse:
        body = (
            '<form id="f"><label>Item <input name="item"></label>'
            '<button type="submit">Save</button></form>'
            '<div id="busy"></div><ul id="rows"></ul><div id="said"></div>'
            "<script>"
            "document.getElementById('f').addEventListener('submit', "
            "async e => {"
            "  e.preventDefault();"
            "  const v = e.target.item.value || 'Widget A';"
            "  document.getElementById('rows').innerHTML = '<li>' + v + '</li>';"
            "  document.getElementById('busy').innerHTML ="
            "    '<div role=\"progressbar\" aria-busy=\"true\">Saving...</div>';"
            "  await fetch('/optimistic/save', {method: 'POST'});"
            "  document.getElementById('rows').innerHTML = '';"
            "  document.getElementById('busy').innerHTML = '';"
            "  document.getElementById('said').innerHTML ="
            "    '<p role=\"alert\">Save failed</p>';"
            "});"
            "</script>"
        )
        return _html(body)

    @app.post("/optimistic/save")
    async def optimistic_save() -> HTMLResponse:
        await asyncio.sleep(0.9)
        return _html("<p>no</p>", status=409)

    # The reported shape: one milestone asserts a CONTROL is visible, which
    # is true before anybody presses it, and the next asserts an EFFECT.
    @app.get("/toggle/")
    async def toggle_page() -> HTMLResponse:
        body = (
            '<button id="go" type="button">Show</button>'
            '<div id="out"></div>'
            "<script>"
            "document.getElementById('go').addEventListener('click', () => {"
            "  document.getElementById('out').textContent = 'Ready';"
            "});"
            "</script>"
        )
        return _html(body)

    # A grid row whose editor has NO accessible name: no label, no
    # aria-label, no placeholder, no title. snapshot.js falls back to the
    # role, so the action arrives labelled "textbox" -- and looking for a
    # control NAMED "textbox" finds nothing.
    @app.get("/grid/")
    async def grid_page() -> HTMLResponse:
        body = (
            "<table><tbody><tr>"
            "<td>Widget A</td>"
            '<td><input value="42"></td>'
            "</tr></tbody></table>"
            '<button type="button">Save</button>'
        )
        return _html(body)

    # The shape a React app actually ships: divs with no table semantics,
    # editors with no accessible name, and the only thing telling two rows
    # apart being the text beside them.
    @app.get("/cards/")
    async def cards_page() -> HTMLResponse:
        body = (
            '<section><h3>Supply Protection</h3>'
            '<div><span>Widget A</span><span>EU-WEST</span>'
            '<input value="42"></div>'
            '<div><span>Widget B</span><span>US-EAST</span>'
            '<input value="17"></div>'
            "</section>"
            '<button type="button">Commit</button>'
        )
        return _html(body)

    # The three ways a real app marks "this one is active", none of which
    # were captured: the standard current-item attribute, a toggle's
    # pressed state, and the Radix/shadcn data-state convention that a
    # Tailwind React app ships by default.
    @app.get("/selected/")
    async def selected_page() -> HTMLResponse:
        body = (
            '<nav><a href="/a" aria-current="page">Planner</a>'
            '<a href="/b">Supply</a></nav>'
            '<div role="group">'
            '<button type="button" aria-pressed="false">SHORT</button>'
            '<button type="button" aria-pressed="true">LONG</button>'
            "</div>"
            '<div><button type="button" data-state="active">Plan</button>'
            '<button type="button" data-state="inactive">Flex</button></div>'
        )
        return _html(body)

    # Taller than a viewport, with the control the goal needs at the
    # bottom. snapshot.js discarded anything whose centre was off-screen,
    # so "Commit" did not exist in the payload at all.
    @app.get("/deep/")
    async def deep_page() -> HTMLResponse:
        body = (
            '<button type="button">Top</button>'
            '<div style="height:1400px"></div>'
            '<button type="button">Commit</button>'
            '<button type="button">Export</button>'
        )
        return _html(body)

    @app.get("/dead/")
    async def dead_page() -> HTMLResponse:
        buttons = (
            '<button type="button">One</button>'
            '<button type="button">Two</button>'
        )
        return _html(buttons)

    # A tenant-scoped path, so a test can put a secret IN the path itself.
    @app.get("/tenant/{slug}/")
    async def tenant_page(slug: str) -> HTMLResponse:
        return _html("<p>Tenant page</p><button type='button'>Show</button>")

    return app


def _rows_except_last(bucket: str) -> str:
    kept = ORDERS[bucket][:-1]
    items = "".join(
        f"<li>{html.escape(row['item'])} {html.escape(row['quantity'])}</li>"
        for row in kept
    )
    return f"<ul>{items}</ul>"
