"""QuickBooks' newer export column names (first seen in the 2026-12-18 Daily Revenue Report).

Sales by Product/Service Detail went from
  Date | Transaction Type | Num | Customer | Memo/Description | Qty | Sales Price | Amount |
  Balance | Product/Service | P.O. Number | Service Date
to
  Transaction date | Transaction type | Num | Customer full name | Description | Quantity |
  Sales price | Amount | Balance | Product/Service full name | Service date | P.O. Number
and the sales parser silently loaded date/customer/description/qty as NULL for all 36 rows.

A/R Aging Detail renamed Location -> Location full name (optional column, so it loaded NULL)
and now keeps Num as text, so payment numbers came through as '075106' instead of '75106'.
"""

import pandas as pd
import pytest

import parse_aging
import parse_sales

NEW_SALES_HEADERS = ["Transaction date", "Transaction type", "Num", "Customer full name",
                     "Description", "Quantity", "Sales price", "Amount", "Balance",
                     "Product/Service full name", "Service date", "P.O. Number"]
OLD_SALES_HEADERS = ["Date", "Transaction Type", "Num", "Customer", "Memo/Description", "Qty",
                     "Sales Price", "Amount", "Balance", "Product/Service", "P.O. Number",
                     "Service Date"]


def _sales_file(path, headers, title="December 17, 2026"):
    width = len(headers) + 1
    blank = [None] * width
    by_name = {
        "Transaction date": "12/17/2026", "Date": "12/17/2026",
        "Transaction type": "Invoice", "Transaction Type": "Invoice",
        "Num": "67858",
        "Customer full name": "Heights Tower Service", "Customer": "Heights Tower Service",
        "Client": "Heights Tower Service",
        "Description": "NOH0105 - Carrier COP", "Memo/Description": "NOH0105 - Carrier COP",
        "Quantity": 1, "Qty": 1, "Sales price": 450, "Sales Price": 450,
        "Amount": 450, "Balance": 450,
        "Product/Service full name": "AT&T - OH", "Product/Service": "AT&T - OH",
        "Service date": "12/17/2026", "Service Date": "12/17/2026", "P.O. Number": "PO-1",
    }
    sheet = [["ONTEL LLC"] + blank[1:], ["Sales by Product/Service Detail"] + blank[1:],
             [title] + blank[1:], list(blank), [None] + headers,
             ["AT&T - OH"] + blank[1:],
             [None] + [by_name[h] for h in headers]]
    pd.DataFrame(sheet).to_excel(path, header=False, index=False)


@pytest.mark.parametrize("headers", [NEW_SALES_HEADERS, OLD_SALES_HEADERS], ids=["new", "old"])
def test_sales_parser_reads_both_header_sets(tmp_path, headers):
    path = tmp_path / "sales.xlsx"
    _sales_file(path, headers)
    as_of, rows = parse_sales.parse_sales_excel(str(path))
    assert str(as_of) == "2026-12-17"
    assert rows == [{
        "date": "2026-12-17", "transaction_type": "Invoice", "num": "67858",
        "customer": "Heights Tower Service", "memo_description": "NOH0105 - Carrier COP",
        "qty": 1, "sales_price": 450.0, "amount": 450.0, "balance": 450.0,
        "po_number": "PO-1", "service_date": "2026-12-17",
    }]


def test_sales_parser_rejects_unknown_layout(tmp_path):
    """A renamed required column must fail the file, never load it as NULLs."""
    headers = [h if h != "Customer full name" else "Client" for h in NEW_SALES_HEADERS]
    path = tmp_path / "sales.xlsx"
    _sales_file(path, headers)
    with pytest.raises(ValueError, match="Customer"):
        parse_sales.parse_sales_excel(str(path))


NEW_AGING_HEADERS = ["Date", "Transaction type", "Num", "Customer full name",
                     "Location full name", "Due date", "Amount", "Open balance", "Past due",
                     "P.O. Number"]


def _aging_file(path, num):
    blank = [None] * (len(NEW_AGING_HEADERS) + 1)
    sheet = [["ONTEL LLC"] + blank[1:], ["A/R Aging Detail Report"] + blank[1:],
             ["As of Dec 18, 2026"] + blank[1:], list(blank), [None] + NEW_AGING_HEADERS,
             ["91 or more days past due"] + blank[1:],
             [None, "08/05/2022", "Payment", num, "Jacobs Engineering", "Jacobs - Site 9",
              "08/05/2022", -24075, -25, 1596, None]]
    pd.DataFrame(sheet).to_excel(path, header=False, index=False)


def test_aging_reads_location_full_name(tmp_path):
    path = tmp_path / "aging.xlsx"
    _aging_file(path, "075106")
    _, rows = parse_aging.parse_aging_excel(str(path))
    assert rows[0]["location"] == "Jacobs - Site 9"
    assert rows[0]["customer"] == "Jacobs Engineering"


@pytest.mark.parametrize("raw, expected", [
    ("075106", "75106"), ("0000003221", "3221"), ("175602", "175602"),
    ("0", "0"), ("INV-007", "INV-007"),
])
def test_num_drops_leading_zeros_of_all_digit_numbers(raw, expected):
    assert parse_aging._normalize_num(raw) == expected
    assert parse_sales._normalize_num(raw) == expected
