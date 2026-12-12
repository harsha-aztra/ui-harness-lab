import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT.parent / "frontend"
BRAND = (
    "lockup.svg",
    "lockup-invert.svg",
    "mark-small.svg",
    "mark.svg",
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.skipif(
    not FRONTEND.is_dir(),
    reason="parity check against the Cadra frontend; only runs inside cadra-prototype",
)
def test_brand_svgs_match_frontend_bytes():
    for name in BRAND:
        src = FRONTEND / "public" / "brand" / name
        dst = ROOT / "static" / "brand" / name
        assert _sha(dst) == _sha(src)


def test_tokens_are_the_product_instrument_blue():
    css = (ROOT / "static" / "tokens.css").read_text(encoding="utf-8")
    assert "--c-instrument:  #1F4F7A;" in css or "--c-instrument:#1F4F7A" in css.replace(" ", "")
    assert "#d4ff44" not in css.lower()
    assert "#ddc4ef" not in css.lower()


def test_html_uses_tokens_and_the_lockup():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for needle in (
        'id="run-button"',
        'id="pane-setup"',
        'id="pane-live"',
        'id="pane-agent"',
        'id="feed"',
        'id="screencast"',
        "/brand/lockup.svg",
        "/brand/lockup-invert.svg",
        "/brand/mark-small.svg",
        "/brand/mark.svg",
        "tokens.css",
        "JetBrains Mono",
        "Newsreader",
    ):
        assert needle in html
    style_region = html.split("<style>")[1].split("</style>")[0]
    assert "#" not in style_region


def test_setup_builds_milestones_from_rows_not_json():
    """They were a JSON textarea.

    Authoring a grading contract by hand in JSON is the same ask as
    authoring bindings: it makes the operator do the machine's work.
    """
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="milestone-rows"' in html
    assert 'id="draft"' in html
    assert 'id="add-milestone"' in html
    assert 'id="milestones"' not in html
    assert 'id="bindings"' not in html
    script = html.split("<script>")[-1].split("</script>")[0]
    assert "milestones: []" not in script
    assert "milestones: loaded.milestones" in script
    assert '"/milestones"' in script
    # Every row carries its own sentence, kind and reload flag.
    for needle in (".step-said", ".step-kind", ".step-text", ".step-reload"):
        assert needle in script


def test_the_form_leads_with_three_fields():
    """The test-case form leads with the goal. The URL and sign-in moved
    to App config, and tuning stays behind the disclosure."""
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    setup = html.split('id="pane-setup"')[1].split("</section>")[0]
    before = setup.split('<details id="advanced"')[0]
    assert 'name="goal"' in before
    assert 'id="tags"' in before
    for needle in ('name="app_url"', 'id="user-a-email"', 'id="app-name"'):
        assert needle not in before
    # Tuning lives behind the disclosure, with its defaults.
    after = setup.split('<details id="advanced"')[1]
    for needle in (
        'name="start_path"', 'id="k"', 'id="max-steps"',
        'id="settle-ms"', 'id="test-data"',
    ):
        assert needle in after
    for needle in ('name="login_path"', 'name="ui_md"'):
        assert needle not in after


def test_the_app_details_live_in_an_app_section():
    """The same 11k doc, url and login path were in every scenario file,
    and credentials were keyed by scenario so switching one lost them.

    Those fields now live on the App config view, not in the test-case form.
    Sign-in inputs leave with them; Task 9's panel asks for them.
    """
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for needle in ('id="view-appconfig"', 'id="app-name"', 'id="save-app"',
                   'id="tags"'):
        assert needle in html
    setup = html.split('id="pane-setup"')[1].split("</section>")[0]
    assert '<details id="app-details"' not in setup
    # The style block's [id="view-appconfig"] contains the same characters,
    # so the split has to start at the element.
    config = html.split('<main id="view-appconfig"')[1].split("</main>")[0]
    for needle in ('name="app_url"', 'name="login_path"', 'name="ui_md"'):
        assert needle in config, f"{needle} belongs to the app"
    script = html.split("<script>")[-1].split("</script>")[0]
    # The spec sent to the server names its app and carries tags;
    # the app's own details come from the app server-side.
    assert "app: " in script
    assert "tags: readTags()" in script
    assert "app_url: data.get" not in script
    # Credentials are keyed by the app now, not by scenario.
    assert "cadra-creds-app-" in script


def test_both_model_nodes_show_they_read_the_brief():
    """The brief is where the app's mock declaration reaches the models.

    Without a marker the graph implies only decide consults it, which is
    what was actually true before the adjudicator was wired up.
    """
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    graph = html.split('class="graph"')[1].split("</ol>")[0]
    for stage in ("decide", "adjudicate"):
        node = graph.split(f'data-stage="{stage}"')[1].split("</li>")[0]
        assert "data-brief" in node, f"{stage} reads the route brief"
    for stage in ("prepare", "observe", "reduce"):
        node = graph.split(f'data-stage="{stage}"')[1].split("</li>")[0]
        assert "data-brief" not in node, f"{stage} never sees the brief"


def test_the_agent_pane_leads_with_a_graph_not_a_log():
    """The pane used to be one undifferentiated dump of every event.

    What the operator needs first is where the run is: which milestone,
    which stage, and what that stage does. The log is reference material,
    so it moves behind a disclosure.
    """
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for needle in (
        'id="graph"',
        'id="rail"',
        'id="step-card"',
        'id="history"',
        'data-stage="observe"',
        'data-stage="adjudicate"',
        'data-stage="decide"',
        'data-stage="act"',
        'data-stage="reduce"',
        'data-stage="prepare"',
        'data-stage="gate"',
    ):
        assert needle in html
    # The graph itself is names only, the way LangGraph draws one. The job
    # descriptions moved to tooltips so they are there when wanted without
    # turning the diagram back into prose.
    for needle in (
        'title="reads the DOM into a snapshot"',
        'title="Jev picks one action from the snapshot"',
        'title="judges the milestone, then routes the loop"',
    ):
        assert needle in html
    assert 'data-terminal="yes"' in html
    # Test cases are a view now, not a header dropdown.
    assert 'id="app-switch"' in html
    assert 'id="new-testcase"' in html
    # The place record is rendered, not merely carried.
    script = html.split("<script>")[-1].split("</script>")[0]
    assert "since_move" in script
    assert "ticks here" in script
    assert '<details id="history">' in html


def test_the_graph_says_which_nodes_cost_money():
    """Three of six nodes can call a vendor, two of them conditionally.

    The graph was silent about it, which made the live jev/slm counter a
    number with no source.
    """
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert 'data-vendor="jev"' in html
    assert 'data-vendor="slm"' in html
    graph = html.split('id="graph"')[1].split("</ol>")[0]
    for stage, vendor in (
        ("decide", "jev"), ("adjudicate", "jev"), ("act", "slm"),
    ):
        block = graph.split('data-stage="' + stage + '"')[1].split("</li>")[0]
        assert 'data-vendor="' + vendor + '"' in block
    # And the three that never call one carry no badge.
    for stage in ("prepare", "observe", "reduce"):
        block = graph.split('data-stage="' + stage + '"')[1].split("</li>")[0]
        assert "data-vendor" not in block


def test_the_history_is_collapsed_and_announced():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    opened = html.split('<details id="history"')[1].split(">")[0]
    assert " open" not in opened
    assert 'aria-live="polite"' in html


def test_the_live_pane_never_shows_the_previous_run():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = html.split("<script>")[-1].split("</script>")[0]
    reset = script.split("function resetCast")[1]
    assert "clearRect" in reset
    # Frames decode asynchronously, so an older bitmap could land after a
    # newer one and leave the pane a step behind the run.
    assert "castSeq" in script


def test_feed_shows_act_reason_and_resets_the_run():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = html.split("<script>")[-1].split("</script>")[0]
    assert "payload.reason" in script
    assert '" reason: "' in script
    assert "liveSource.close()" in script
    assert "liveSocket.close()" in script
    assert script.count("rows = Object.create(null)") >= 2
    click = script.split('run.addEventListener("click"')[1]
    assert click.index("resetFeed()") < click.index("fetch(")
    attach = script.split("function attach")[1]
    assert attach.index("closeLive()") < attach.index("new EventSource")


def test_the_app_is_configured_in_its_own_view_not_inside_setup():
    """App details were a disclosure inside the single-test-case form, so
    the parent looked like a property of the child."""
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for needle in ('id="view-appconfig"', 'id="app-switch"',
                   'id="open-appconfig"', 'id="app-actors"',
                   'id="app-entrypoint"', 'id="app-identifier-label"'):
        assert needle in html
    setup = html.split('id="pane-setup"')[1].split("</section>")[0]
    for gone in ('name="app_url"', 'name="login_path"', 'name="ui_md"',
                 'id="app-name"'):
        assert gone not in setup, f"{gone} belongs to the app now"
    # Attribute selectors in the style block repeat this id, so the
    # first split hit would be CSS. Start at the element.
    config = html.split('<main id="view-appconfig"')[1].split("</main>")[0]
    for needle in ('name="app_url"', 'name="login_path"', 'name="ui_md"'):
        assert needle in config
    script = html.split("<script>")[-1].split("</script>")[0]
    assert "function currentApp(" in script
    assert "function setCurrentApp(" in script
    assert "cadra-current-app" in script
    # The defaults block is authored here, as one group.
    for knob in ("k", "text_trim", "max_steps", "per_milestone_steps",
                 "no_effect_limit", "gate_steps", "settle_ms", "headed"):
        assert 'data-default="' + knob + '"' in html


def test_the_lab_opens_on_the_test_cases_not_the_form():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for needle in ('id="view-testcases"', 'id="testcase-rows"',
                   'id="testcase-empty"', 'data-testcase-row',
                   'id="back-to-testcases"', 'id="new-testcase"'):
        assert needle in html
    nav = html.split('<nav class="views"')[1].split("</nav>")[0]
    assert 'data-view-button="testcases"' in nav
    assert 'data-view-button="results"' in nav
    # Run is reached by opening a test case, not from the nav.
    assert 'data-view-button="run"' not in nav
    assert nav.split('data-view-button="')[1].split('"')[0] == "testcases"
    script = html.split("<script>")[-1].split("</script>")[0]
    assert "function drawTestcases(" in script
    assert "function openTestcase(" in script
    # The retired picker and its listener are both gone.
    assert 'id="scenario"' not in html
    assert 'el("scenario")' not in script


def test_every_row_is_reachable_without_a_mouse():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = html.split("<script>")[-1].split("</script>")[0]
    assert "function activateOn(" in script
    assert '"keydown"' in script
    assert "Enter" in script


def test_tag_running_sits_with_the_tags_not_in_the_form_footer():
    """Run tag and Run all were the last two buttons of a long scrolling
    form, so nobody found them. A batch control belongs to the collection."""
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    setup = html.split('id="pane-setup"')[1].split("</section>")[0]
    for gone in ('id="tag-label"', 'id="run-tag"', 'id="run-all"'):
        assert gone not in setup, f"{gone} no longer belongs to Setup"
    # [id="pane-testcases"] in the style block is the first hit, and a
    # hash selector is forbidden there. Start at the element.
    pane = html.split('<section id="pane-testcases"')[1].split("</section>")[0]
    assert 'id="tag-chips"' in pane
    assert 'id="run-chip"' in pane
    script = html.split("<script>")[-1].split("</script>")[0]
    assert "function drawChips(" in script
    assert "function allTags(" in script
    batch = script.split("function startBatch(")[1].split("function ")[0]
    assert "app: currentApp()" in batch
    draw = script.split("function drawTestcases(")[1].split(
        "function openTestcase(")[0]
    empty = draw.split("if (!name)")[1].split("return Promise.resolve()")[0]
    assert 'el("tag-chips").textContent = ""' in empty
    assert 'el("chip-run").hidden = true' in empty


def test_the_page_no_longer_authors_bindings():
    """bindings was removed as a user-facing concept: put_config and
    migrate_apps.lift both strip the key server-side, so a page that still
    posted one was just handing the server something to silently delete.

    The runner's internal use (runner._bound on the act path,
    runner._gate_bindings during login) is untouched -- this only checks
    the page no longer round-trips a bindings block through the form."""
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = html.split("<script>")[-1].split("</script>")[0]
    assert "loadedBindings" not in script
    read_spec = script.split("function readSpec(")[1].split(
        "\n  function ", 1)[0]
    assert "bindings" not in read_spec


def test_show_view_hides_the_app_picker_and_app_config_inside_run():
    """Both header controls are visible in every view today, including the
    run view -- a test case's own editor. Switching app there and saving
    silently reassigns the open test case's parent (app: currentApp()).
    The picker and the App config button must be hidden only in "run"."""
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "#" not in html.split("<style>")[1].split("</style>")[0]
    script = html.split("<script>")[-1].split("</script>")[0]
    show_view = script.split("function showView(")[1].split(
        "\n  function ", 1)[0]
    assert 'el("app-picker").hidden = name === "run"' in show_view
    assert 'el("open-appconfig").hidden = name === "run"' in show_view


def test_wrote_binding_does_not_claim_the_operator_authored_anything():
    """The gate still builds bindings internally during sign-in, so the
    label can still fire -- but with no page-side bindings any more,
    "your bindings" is false. It must describe what happened instead."""
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = html.split("<script>")[-1].split("</script>")[0]
    wrote = script.split("var WROTE = {")[1].split("};")[0]
    assert "your bindings" not in wrote
    assert "binding" in wrote


def test_a_milestone_carries_its_own_guidance():
    """The row editor had one field and used it for BOTH the description
    and the hint -- `hint: said` -- so a scenario saved through the page
    lost whatever guidance was authored in its file.

    Worse, it depended on how you launched it: Run builds the spec from the
    form, so the agent got "a division is committed"; a tag run loads the
    file, so it got "commit a division in the Consensus Workbench". The
    same scenario, different instructions.
    """
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "step-hint" in html
    script = html.split("<script>")[-1].split("</script>")[0]
    # The description is no longer silently reused as the hint.
    assert "hint: said" not in script
    assert "step-hint" in script


def test_the_screencast_keeps_the_whole_wide_column():
    """The screencast and the graph are the two things worth watching while
    a run goes, and they used to be stacked in one column -- so you saw one
    and scrolled for the other, while the setup form, which nobody reads
    once a run has started, held the whole other column to itself.

    So: the graph takes a narrow column of its own and the screencast gets
    everything else. The reading matter -- milestone chips, the fact strip,
    the spend line -- goes BELOW the screencast and spends that same width
    sideways. It must NOT become a third column: that takes its width out
    of the capture, which is the one thing on the page worth looking at.
    """
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    run = html.split('<main id="view-run"')[1].split("</main>")[0]
    left = run.split('class="left-column"')[1].split('class="stage-column"')[0]
    stage = run.split('class="stage-column"')[1]

    assert 'data-run-pane="setup"' in left
    assert 'data-run-pane="agent"' in left
    assert 'id="pane-setup"' in left
    assert 'id="pane-agent"' in left

    # The graph is all that is left in the agent pane; the rest shares the
    # screencast's column, under it.
    agent = left.split('id="pane-agent"')[1]
    assert 'id="graph"' in agent
    assert 'id="pane-live"' in stage
    for moved in ('id="rail"', 'id="step-card"', 'id="cost"', 'id="history"'):
        assert moved not in agent, moved
        assert moved in stage, moved
    assert "detail-column" not in run

    style = html.split("<style>")[1].split("</style>")[0]
    columns = style.split('[id="view-run"] {')[1].split("}")[0]
    assert columns.count("minmax") == 2, "two columns, not three"


def test_the_graph_runs_down_the_page_not_across_it():
    """A column of nine nodes fits a narrow pane. Across, it wrapped, and
    the wires then ran backwards over the ones already drawn.
    """
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    style = html.split("<style>")[1].split("</style>")[0]
    graph = style.split("  .graph {")[1].split("}")[0]
    assert "flex-direction: column" in graph
    assert "flex-wrap: wrap" not in graph


def test_the_graph_draws_eight_stages_and_twelve_edges():
    """Replan is the eighth stage and the twelfth edge.

    The drawing was seven stages (gate, prepare, observe, adjudicate,
    decide, act, reduce) and eleven edges. Replan is a pass-through,
    so one solid edge arrives and the three that used to leave
    adjudicate now leave replan.
    """
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = html.split("<script>")[-1].split("</script>")[0]
    stages = script.split("var STAGES = [")[1].split("];")[0]
    names = [
        one.strip().strip('"')
        for one in stages.split(",")
        if one.strip()
    ]
    assert names == [
        "gate", "prepare", "observe", "adjudicate", "replan",
        "decide", "act", "reduce",
    ]
    edges = script.split("var EDGES = [")[1].split("];")[0]
    assert edges.count("{from:") == 12
    graph = html.split('id="graph"')[1].split("</ol>")[0]
    assert 'data-stage="replan"' in graph
