"""Item 7: a typed sentence becomes a draft with per-field confidence. Nothing is committed until
the user confirms it (PRD §7.4)."""

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from app.models import Transaction
from app.models.enums import Settlement, TransactionKind
from app.services.capture_text import parse_sentence
from tests.test_team import join

TODAY = date(2026, 12, 3)


def _parse(text: str):
    return parse_sentence(text, TODAY)


# --------------------------------------------------------------------------- the parser


def test_a_sale_is_read_into_its_parts():
    draft = _parse("sold 5 bags rice 45k to Mama Ngozi")
    f = draft.fields

    assert f["kind"].value == TransactionKind.SALE
    assert f["amount"].value == Decimal("45000.00")
    assert f["amount"].confidence >= 0.9
    assert f["quantity"].value == Decimal("5")
    assert f["unit"].value == "bag"
    assert f["product_name"].value == "rice"
    assert f["counterparty_name"].value == "Mama Ngozi"
    assert f["counterparty_kind"].value == "customer"
    assert f["settlement"].value == Settlement.PAID
    assert draft.missing == []
    assert draft.flagged == []


def test_the_draft_payload_is_what_transactions_takes():
    payload = _parse("sold 5 bags rice 45k to Mama Ngozi").transaction_payload()
    assert payload["kind"] == "sale"
    assert payload["amount"] == "45000.00"
    assert payload["occurred_on"] == "2026-12-03"
    assert payload["counterparty_name"] == "Mama Ngozi"


def test_a_purchase_on_credit_from_a_supplier():
    draft = _parse("bought 10 cartons indomie 25,000 from Alhaji Musa on credit")
    f = draft.fields

    assert f["kind"].value == TransactionKind.PURCHASE
    assert f["amount"].value == Decimal("25000.00")
    assert f["quantity"].value == Decimal("10")
    assert f["unit"].value == "carton"
    assert f["product_name"].value == "indomie"
    assert f["counterparty_name"].value == "Alhaji Musa"
    assert f["counterparty_kind"].value == "supplier"
    assert f["settlement"].value == Settlement.CREDIT


def test_an_expense_keeps_its_purpose_and_gets_a_category():
    draft = _parse("paid 5000 for diesel")
    f = draft.fields

    assert f["kind"].value == TransactionKind.EXPENSE
    assert f["amount"].value == Decimal("5000.00")
    assert f["description"].value == "diesel"
    assert f["category"].value == "fuel"
    assert f["product_name"].value is None  # an expense has no product
    assert draft.missing == []


def test_an_owner_withdrawal_is_recognised():
    draft = _parse("owner took 20k")
    assert draft.fields["kind"].value == TransactionKind.OWNER_WITHDRAWAL
    assert draft.fields["amount"].value == Decimal("20000.00")


def test_yesterday_and_an_explicit_date_are_read():
    assert _parse("sold rice 30k yesterday").fields["occurred_on"].value == date(2026, 12, 2)
    explicit = _parse("sold rice 30k on 02/12/2026").fields["occurred_on"]
    assert explicit.value == date(2026, 12, 2)  # day first, as Nigerians write dates
    assert explicit.confidence >= 0.9


def test_without_a_date_today_is_assumed_and_the_assumption_is_visible():
    field = _parse("sold rice 30k").fields["occurred_on"]
    assert field.value == TODAY
    assert field.source == "no date given, so today"


def test_number_words_are_read_as_quantities():
    draft = _parse("sold five bags rice 45k")
    assert draft.fields["quantity"].value == Decimal("5")
    assert draft.fields["unit"].value == "bag"


def test_a_missing_amount_is_reported_not_guessed():
    draft = _parse("sold 5 bags rice")
    assert draft.fields["amount"].value is None
    assert "amount" in draft.missing
    assert "amount" in draft.flagged
    assert draft.transaction_payload().get("amount") is None


def test_an_unrecognised_sentence_has_no_kind_and_says_so():
    draft = _parse("hello there")
    assert draft.fields["kind"].value is None
    assert {"kind", "amount"} <= set(draft.missing)


def test_several_bare_numbers_are_flagged_for_checking():
    draft = _parse("sold 3 45000")
    assert draft.fields["amount"].value == Decimal("45000.00")
    assert draft.fields["amount"].confidence < 0.7
    assert draft.fields["quantity"].value == Decimal("3")
    assert {"amount", "product_name"} <= set(draft.flagged)


def test_a_sale_without_a_product_is_incomplete():
    draft = _parse("sold 45k to Mama Ngozi")
    assert "product_name" in draft.missing


# --------------------------------------------------------------------------- the endpoint


def _capture(api, text: str):
    return api.post("/capture/text", json={"text": text})


def test_a_draft_is_not_saved_until_it_is_confirmed(api, db):
    res = _capture(api, "sold 5 bags rice 45k to Mama Ngozi")
    assert res.status_code == 200, res.text
    draft = res.json()
    assert draft["committed"] is False
    assert draft["complete"] is True
    assert db.scalar(select(func.count()).select_from(Transaction)) == 0

    confirmed = api.post("/transactions", json=draft["transaction"])
    assert confirmed.status_code in (200, 201), confirmed.text
    assert db.scalar(select(func.count()).select_from(Transaction)) == 1


def test_an_existing_product_is_matched_by_id(api):
    first = _capture(api, "sold 2 bags rice 18k to Mama Ngozi").json()
    api.post("/transactions", json={**first["transaction"], "product_is_new": True})

    draft = _capture(api, "sold 1 bag rice 9k").json()
    assert draft["fields"]["product_name"]["confidence"] >= 0.9
    assert draft["transaction"].get("product_id")
    assert "product_name" not in draft["transaction"]


def test_flagged_fields_come_back_with_the_draft(api):
    draft = _capture(api, "sold 3 45000").json()
    assert draft["complete"] is False
    assert "amount" in draft["flagged"]


def test_members_can_capture_but_viewers_cannot(client, api):
    headers, _ = join(client, api, "viewer")
    res = client.post(f"{api.base}/capture/text", json={"text": "sold rice 9k"}, headers=headers)
    assert res.status_code == 403

    headers, _ = join(client, api, "member")
    res = client.post(f"{api.base}/capture/text", json={"text": "sold rice 9k"}, headers=headers)
    assert res.status_code == 200


def test_an_empty_sentence_is_refused(api):
    assert api.post("/capture/text", json={"text": ""}).status_code == 422
