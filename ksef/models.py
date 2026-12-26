from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, model_validator
from pydantic.alias_generators import to_snake


class KsefEnvironment(str, Enum):
    """KSeF environments."""

    TEST = "test"
    DEMO = "demo"
    PROD = "prod"


BASE_URLS = {
    KsefEnvironment.TEST: "https://api-test.ksef.mf.gov.pl/v2",
    KsefEnvironment.DEMO: "https://api-demo.ksef.mf.gov.pl/v2",
    KsefEnvironment.PROD: "https://api.ksef.mf.gov.pl/v2",
}


class SubjectType(str, Enum):
    """Role of the authenticated company on the invoices being searched."""

    SELLER = "Subject1"
    BUYER = "Subject2"
    THIRD_PARTY = "Subject3"
    AUTHORIZED = "SubjectAuthorized"


class DateType(str, Enum):
    """Which invoice date a search range applies to."""

    ISSUE = "Issue"
    INVOICING = "Invoicing"
    PERMANENT_STORAGE = "PermanentStorage"


class ApiModel(BaseModel):
    """Base for models parsed from KSeF's camelCase JSON."""

    # Not an alias: the MCP SDK would then describe results in camelCase.
    @model_validator(mode="before")
    @classmethod
    def _use_snake_case(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {to_snake(key): value for key, value in data.items()}
        return data


class PublicKeyCertificate(ApiModel):
    certificate: str
    public_key_id: str
    valid_from: datetime
    valid_to: datetime
    usage: list[str]


class TokenInfo(ApiModel):
    token: str
    valid_until: datetime


class StatusInfo(ApiModel):
    code: int
    description: str
    details: list[str] | None = None
    extensions: dict[str, str | None] | None = None


class InvoiceStatus(ApiModel):
    """Processing state of an invoice sent in a session."""

    reference_number: str
    status: StatusInfo
    ksef_number: str | None = None
    invoice_number: str | None = None
    acquisition_date: datetime | None = None

    @property
    def is_processing(self) -> bool:
        return self.status.code < 200

    @property
    def is_accepted(self) -> bool:
        return self.status.code == 200


class SentInvoice(BaseModel):
    """An invoice accepted by KSeF."""

    ksef_number: str
    session_reference: str
    invoice_reference: str


class Seller(ApiModel):
    nip: str
    name: str | None = None


class BuyerIdentifier(ApiModel):
    type: str
    value: str | None = None


class Buyer(ApiModel):
    identifier: BuyerIdentifier
    name: str | None = None


class InvoiceMetadata(ApiModel):
    """Summary of an invoice stored in KSeF."""

    ksef_number: str
    invoice_number: str
    issue_date: date
    invoicing_date: datetime
    seller: Seller
    buyer: Buyer
    net_amount: Decimal
    vat_amount: Decimal
    gross_amount: Decimal
    currency: str
    invoice_type: str


class InvoicePage(ApiModel):
    """One page of search results.

    ``is_truncated`` means the search hit KSeF's 10,000-invoice limit; narrow the
    date range to reach the rest.
    """

    invoices: list[InvoiceMetadata]
    has_more: bool
    is_truncated: bool
