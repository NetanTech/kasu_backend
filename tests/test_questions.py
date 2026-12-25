"""Questions are answered only from computed ledger figures."""

OCT = {"start": "2026-10-01", "end": "2026-10-31"}


def _post(api, kind, amount, day, **extra):
    res = api.post(
        "/transactions",
        json={"kind": kind, "amount": str(amount), "occurred_on": day, **extra},
    )
    assert res.status_code == 201, res.text


def _ask(api, question, **period):
    res = api.post("/questions", json={"question": question, **period})
    assert res.status_code == 200, res.text
    return res.json()


def _seed(api):
    for day in ("2026-07-01", "2026-07-15", "2026-08-01", "2026-08-15"):
        _post(api, "sale", 40_000, day, counterparty_name="Chidi")
    _post(api, "purchase", 1_600_000, "2026-09-01", product_name="Rice", quantity="10", unit="bag")
    _post(
        api,
        "sale",
        200_000,
        "2026-09-10",
        product_name="Rice",
        quantity="1",
        unit="bag",
        counterparty_name="Mrs Bello",
    )
    _post(api, "expense", 20_000, "2026-09-10", category="transport")
    _post(api, "purchase", 1_936_000, "2026-10-01", product_name="Rice", quantity="10", unit="bag")
    _post(
        api,
        "sale",
        216_000,
        "2026-10-05",
        product_name="Rice",
        quantity="1",
        unit="bag",
        counterparty_name="Mrs Bello",
    )
    _post(api, "expense", 30_000, "2026-10-15", category="transport")
    _post(api, "owner_withdrawal", 80_000, "2026-10-20", description="school fees")


def test_empty_period_has_no_performance_answer(api):
    body = _ask(api, "How did my business perform?", **OCT)
    assert body["status"] == "not_enough_data"
    assert body["intent"] == "performance"
    assert "not enough data" in body["what_happened"]
    assert body["sources"] == ["overview.data.transactions"]


def test_suggested_questions_cite_their_sources(api):
    _seed(api)

    performance = _ask(api, "How did my business perform?", **OCT)
    assert performance["status"] == "answered"
    assert performance["sources"]
    assert performance["evidence"]["revenue"]
    assert "Sales were" in performance["what_happened"]

    expenses = _ask(api, "Which expense increased the most?", **OCT)
    assert expenses["status"] == "answered"
    assert expenses["evidence"]["category"] == "transport"
    assert "expenses.categories" in expenses["sources"]

    personal = _ask(api, "How much of my profit went to personal use?", **OCT)
    assert personal["status"] == "answered"
    assert personal["intent"] == "personal_use"
    assert personal["evidence"]["owner_withdrawals"] == "80000.00"
    assert "overview.net_profit" in personal["sources"]

    customers = _ask(api, "Which customer are becoming inactive?", **OCT)
    assert customers["status"] == "answered"
    assert "Chidi" in customers["what_happened"]
    assert "customers.dormant_customers" in customers["sources"]


def test_hire_and_unknown_questions_do_not_invent_an_answer(api):
    _seed(api)

    hire = _ask(api, "Can i afford to hire another worker?", **OCT)
    assert hire["status"] == "not_enough_data"
    assert hire["intent"] == "hire"
    assert "wage is not in the records" in hire["what_happened"]
    assert hire["evidence"]["net_profit"]
    assert hire["sources"] == ["overview.net_profit", "overview.cash_balance"]

    unknown = _ask(api, "What is the weather in Lagos?", **OCT)
    assert unknown["status"] == "not_enough_data"
    assert unknown["intent"] == "unsupported"
    assert unknown["evidence"] == {}
    assert unknown["sources"] == []


def test_blank_question_is_rejected(api):
    res = api.post("/questions", json={"question": "   ", **OCT})
    assert res.status_code == 422
