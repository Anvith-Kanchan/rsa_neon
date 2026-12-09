from __future__ import annotations

import re
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PolicyStatus(str, Enum):
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


class PartnerStatus(str, Enum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"


class IssueType(str, Enum):
    BATTERY = "Battery"
    TYRE = "Tyre"
    TOWING = "Towing"
    LOCKOUT = "Lockout"


class RequestStatus(str, Enum):
    OPEN = "OPEN"
    ASSIGNED = "ASSIGNED"
    EN_ROUTE = "EN_ROUTE"
    ARRIVED = "ARRIVED"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class KnowledgeSourceType(str, Enum):
    INCIDENT = "INCIDENT"
    SOP = "SOP"
    TROUBLESHOOTING = "TROUBLESHOOTING"
    GUIDELINE = "GUIDELINE"


ACTIVE_PARTNER_STATUSES: tuple[str, ...] = (
    RequestStatus.ASSIGNED.value,
    RequestStatus.EN_ROUTE.value,
    RequestStatus.ARRIVED.value,
)

STATUS_TO_EVENT_TYPE: dict[str, str] = {
    RequestStatus.OPEN.value: "REQUEST_CREATED",
    RequestStatus.ASSIGNED.value: "PARTNER_ASSIGNED",
    RequestStatus.EN_ROUTE.value: "REQUEST_EN_ROUTE",
    RequestStatus.ARRIVED.value: "PARTNER_ARRIVED",
    RequestStatus.COMPLETED.value: "REQUEST_COMPLETED",
    RequestStatus.CANCELLED.value: "REQUEST_CANCELLED",
}

ISSUE_TYPE_LOOKUP: dict[str, IssueType] = {item.value.lower(): item for item in IssueType}
PINCODE_RE = re.compile(r"^[1-9][0-9]{5}$")
VEHICLE_REG_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-]{4,14}[A-Z0-9]$")
PHONE_DIGITS_RE = re.compile(r"^[0-9]{10,15}$")


class CreateAssistanceRequestInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    policy_id: str = Field(..., min_length=3, max_length=32)
    vehicle_registration: str = Field(..., min_length=6, max_length=20)
    contact_name: str = Field(default="Policy Holder", min_length=2, max_length=80)
    contact_phone: str = Field(..., min_length=10, max_length=20)
    issue_type: IssueType
    pincode: str = Field(..., min_length=6, max_length=6)
    location_note: str = Field(default="", max_length=240)

    @field_validator("policy_id", mode="before")
    @classmethod
    def normalize_policy_id(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("vehicle_registration", mode="before")
    @classmethod
    def normalize_vehicle_registration(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        cleaned = re.sub(r"\s+", "-", value.strip().upper())
        cleaned = re.sub(r"-+", "-", cleaned)
        if not VEHICLE_REG_RE.match(cleaned):
            raise ValueError(
                "Vehicle registration must be 6-16 alphanumeric characters (e.g., KA-01-AB-1234)."
            )
        return cleaned

    @field_validator("contact_phone", mode="before")
    @classmethod
    def normalize_contact_phone(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        digits = re.sub(r"[\s\-\+\(\)]", "", stripped)
        if not PHONE_DIGITS_RE.match(digits):
            raise ValueError("Contact phone must contain 10 to 15 digits (e.g., +91-9876543210).")
        return stripped

    @field_validator("issue_type", mode="before")
    @classmethod
    def normalize_issue_type(cls, value: object) -> object:
        if isinstance(value, IssueType):
            return value
        if isinstance(value, str):
            matched = ISSUE_TYPE_LOOKUP.get(value.strip().lower())
            if matched is not None:
                return matched
        allowed = ", ".join(item.value for item in IssueType)
        raise ValueError(f"Unsupported issue type. Allowed values: {allowed}.")

    @field_validator("pincode", mode="before")
    @classmethod
    def validate_pincode(cls, value: object) -> object:
        if isinstance(value, int):
            value = str(value)
        if not isinstance(value, str) or not PINCODE_RE.match(value.strip()):
            raise ValueError("Pincode must be a valid 6-digit Indian postal code (e.g., 560102).")
        return value.strip()

    def canonical_payload(self) -> dict[str, str]:
        return {
            "policy_id": self.policy_id,
            "vehicle_registration": self.vehicle_registration,
            "contact_name": self.contact_name,
            "contact_phone": re.sub(r"[\s\-\(\)]", "", self.contact_phone),
            "issue_type": self.issue_type.value,
            "pincode": self.pincode,
            "location_note": self.location_note,
        }


class AssignPartnerInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    partner_id: str = Field(..., min_length=2, max_length=32)
    actor: str = Field(default="dispatcher", min_length=2, max_length=64)
    note: str = Field(default="", max_length=240)

    @field_validator("partner_id", mode="before")
    @classmethod
    def normalize_partner_id(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class UpdateStatusInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    status: RequestStatus
    actor: str = Field(default="dispatcher", min_length=2, max_length=64)
    note: str = Field(default="", max_length=240)

    @field_validator("status", mode="before")
    @classmethod
    def normalize_status(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class CancelRequestInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    actor: str = Field(default="customer", min_length=2, max_length=64)
    reason: Optional[str] = Field(default="", max_length=240)


class IntelligenceSearchFilters(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    issue_type: Optional[IssueType] = None
    pincode: Optional[str] = None
    status: Optional[RequestStatus] = None
    source_type: Optional[KnowledgeSourceType] = None
    date_from: Optional[str] = None
    date_to: Optional[str] = None

    @field_validator("issue_type", mode="before")
    @classmethod
    def normalize_issue_type(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if isinstance(value, IssueType):
            return value
        if isinstance(value, str):
            matched = ISSUE_TYPE_LOOKUP.get(value.strip().lower())
            if matched is not None:
                return matched
        allowed = ", ".join(item.value for item in IssueType)
        raise ValueError(f"Unsupported issue_type filter. Allowed values: {allowed}.")

    @field_validator("pincode", mode="before")
    @classmethod
    def validate_pincode(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if isinstance(value, int):
            value = str(value)
        if not isinstance(value, str) or not PINCODE_RE.match(value.strip()):
            raise ValueError("Pincode filter must be a valid 6-digit Indian postal code.")
        return value.strip()

    @field_validator("status", mode="before")
    @classmethod
    def normalize_status(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("source_type", mode="before")
    @classmethod
    def normalize_source_type(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if isinstance(value, str):
            return value.strip().upper()
        return value


class IntelligenceSearchInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    query: str = Field(..., min_length=2, max_length=500)
    filters: IntelligenceSearchFilters = Field(default_factory=IntelligenceSearchFilters)
    limit: int = Field(default=5, ge=1, le=25)
    offset: int = Field(default=0, ge=0, le=500)


class AssistantAskInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    question: str = Field(..., min_length=3, max_length=800)
    request_id: Optional[str] = Field(default=None, max_length=32)
    filters: IntelligenceSearchFilters = Field(default_factory=IntelligenceSearchFilters)
    limit: int = Field(default=5, ge=1, le=10)
