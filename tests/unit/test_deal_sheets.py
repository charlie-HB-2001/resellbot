from __future__ import annotations

from app.application.deal_sheets import (
    SHEETS,
    Verdict,
    evaluate_sheets,
    filter_sheets,
    sheet_sizes,
)


def test_seven_sheets_with_linked_prices() -> None:
    assert len({sheet.sku for sheet in SHEETS}) == 7
    for sheet in SHEETS:
        assert sheet.shop_url.startswith("https://") and sheet.resale_url.startswith("https://")


def test_size_result_matches_a_hand_made_count() -> None:
    sheet = next(r for r in evaluate_sheets(300) if r.sheet.sku == "CT8012-047")
    size = next(s for s in sheet.sizes if s.size == "EU 45")
    # 339 $ / 1,0695 = 316,97 €; menos 12 % (38,04), 3 % (9,51), 6 de envío y 209,99 de compra
    assert (size.resale_minor, size.profit_minor) == (31_697, 5_343)
    # Un 10 % menos: 285,27 - 34,23 - 8,56 - 6 = 236,48
    assert (size.limit_minor, size.low_profit_minor) == (23_648, 2_649)
    assert size.verdict is Verdict.BUY


def test_examples_include_pairs_to_avoid_and_few_sales_never_recommend() -> None:
    results = evaluate_sheets(300)
    assert {r.verdict for r in results} == set(Verdict)
    assert [r.verdict for r in results] == sorted(
        (r.verdict for r in results), key=list(Verdict).index
    )
    assert all(s.verdict is not Verdict.BUY for r in results for s in r.sizes if s.sales < 30)
    assert all(s.profit_minor <= 0 for r in results if r.verdict is Verdict.SKIP for s in r.sizes)


def test_filter_by_size_and_budget() -> None:
    results = evaluate_sheets(300)
    assert filter_sheets(results) == results
    cheap = filter_sheets(results, budget_minor=11_999)
    assert {r.sheet.sku for r in cheap} == {"ID2350", "DD1391-100"}
    assert filter_sheets(results, budget_minor=6_999) == []
    one_size = filter_sheets(results, "EU 45")
    assert len(one_size) == 6 and {s.size for r in one_size for s in r.sizes} == {"EU 45"}
    assert all(r.verdict is r.best.verdict for r in one_size)
    assert [r.sheet.sku for r in filter_sheets(results, "US 12")] == ["ID2350"]


def test_sizes_are_in_order() -> None:
    sizes = sheet_sizes()
    assert sizes[0] == "EU 41" and sizes[-1] == "US 12"
    assert sizes.index("EU 44.5") < sizes.index("EU 45") < sizes.index("US 7")
