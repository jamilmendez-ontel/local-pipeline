"""Attachment matching ignores how the sender's mail client spells spaces and slashes.

On 2026-12-18 the Daily Revenue Report arrived with the QuickBooks files saved as
'ONTEL LLC_Sales by Product_Service Detail - December 17, 2026.xlsx' and
'ONTEL LLC_A_R Aging Detail Report as of December 18, 2026.xlsx' instead of the usual
'+'-joined names, and both the sales and the aging load skipped the email.
"""

import base64

import pytest

import extract_aging
import extract_sales
import gmail_client
from gmail_client import attachment_matches

DEC_18 = [
    "ONTEL LLC_Sales by Product_Service Detail - December 17, 2026.xlsx",
    "Inv - 12.18.2026.xlsx",
    "ONTEL LLC_A_R Aging Detail Report as of December 18, 2026.xlsx",
]


@pytest.mark.parametrize("filename, pattern, expected", [
    # The usual '+' names keep matching.
    ("ONTEL+LLC_Sales+by++ProductService+Detail - December 15, 2026.xlsx", "Sales+by++ProductService", True),
    ("ONTEL+LLC_Sales+by+Date+Detail for the 12.13.2026.xlsx", "Sales+by+Date", True),
    ("ONTEL+LLC_AR+Aging+Detail As of 12.17.2026.xlsx", "Aging+Detail", True),
    # The 2026-12-18 spelling.
    (DEC_18[0], "Sales+by++ProductService", True),
    (DEC_18[2], "Aging+Detail", True),
    # Other attachments still do not match.
    ("Inv - 12.18.2026.xlsx", "Sales+by++ProductService", False),
    ("Inv - 12.18.2026.xlsx", "Aging+Detail", False),
    (DEC_18[0], "Sales+by+Date", False),
    (DEC_18[0], "Aging+Detail", False),
])
def test_attachment_matches(filename, pattern, expected):
    assert attachment_matches(filename, pattern) is expected


class FakeService:
    """Just enough of the Gmail API for download_attachment."""

    def __init__(self, filenames):
        self.filenames = filenames

    def users(self):
        return self

    def messages(self):
        return self

    def attachments(self):
        return self

    def get(self, userId, messageId, id):
        self._id = id
        return self

    def execute(self):
        return {"data": base64.urlsafe_b64encode(f"bytes of {self._id}".encode()).decode()}


@pytest.fixture
def dec18(monkeypatch):
    parts = [{"filename": f, "attachment_id": f"att{i}"} for i, f in enumerate(DEC_18)]
    monkeypatch.setattr(gmail_client, "get_message_details", lambda service, mid: {"parts": parts})
    return FakeService(DEC_18)


def test_sales_download_finds_dec18_file(dec18, tmp_path):
    path = extract_sales.download_sales_attachment(dec18, "m1", str(tmp_path))
    assert path is not None and path.endswith(DEC_18[0])


def test_aging_download_finds_dec18_file(dec18, tmp_path):
    path = gmail_client.download_attachment(dec18, "m1", extract_aging.ATTACHMENT_PATTERN, str(tmp_path))
    assert path is not None and path.endswith(DEC_18[2])
