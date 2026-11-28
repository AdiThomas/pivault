import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.models import AssetKind, AssetStatus


class LoginIn(BaseModel):
    email: EmailStr
    password: str
    device_name: str | None = Field(default=None, max_length=120)
    # Web clients: deliver the refresh token as an httpOnly cookie instead of in the JSON.
    use_cookie: bool = False


class RefreshIn(BaseModel):
    refresh_token: str | None = None


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    device_id: uuid.UUID | None = None


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    email: str


class AssetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    kind: AssetKind
    status: AssetStatus
    original_name: str
    mime: str
    size_bytes: int
    taken_at: datetime | None
    sort_at: datetime
    width: int | None
    height: int | None
    duration_s: float | None
    lat: float | None
    lon: float | None
    folder_id: uuid.UUID | None
    created_at: datetime
    deleted_at: datetime | None = None


class AssetPatch(BaseModel):
    """Absent and null differ for folder_id (null = move to root): check model_fields_set."""

    original_name: str | None = Field(default=None, min_length=1, max_length=255)
    folder_id: uuid.UUID | None = None

    @field_validator("original_name")
    @classmethod
    def _clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("original_name must be printable and not blank")
        return value


class BulkIn(BaseModel):
    action: Literal["delete", "restore", "move", "purge"]
    ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    folder_id: uuid.UUID | None = None  # only for "move"; null or absent = root


class BulkFailure(BaseModel):
    id: uuid.UUID
    reason: str


class BulkOut(BaseModel):
    ok: int
    failed: list[BulkFailure]


class YearGroup(BaseModel):
    year: int
    items: list[AssetOut]


class MapPoint(BaseModel):
    id: uuid.UUID
    lat: float
    lon: float


class UploadResult(BaseModel):
    asset: AssetOut
    duplicate: bool


class AssetPage(BaseModel):
    items: list[AssetOut]
    next_cursor: str | None


class CheckIn(BaseModel):
    device_id: uuid.UUID
    device_asset_ids: list[str] = Field(max_length=5000)


class CheckOut(BaseModel):
    missing: list[str]


class FolderIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    parent_id: uuid.UUID | None = None


class FolderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    parent_id: uuid.UUID | None
    created_at: datetime


class FolderPatch(BaseModel):
    """Absent and null differ for parent_id (null = move to top level)."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    parent_id: uuid.UUID | None = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


class Crumb(BaseModel):
    id: uuid.UUID
    name: str


class FolderDetail(FolderOut):
    path: list[Crumb]


class StatsOut(BaseModel):
    photos: int
    videos: int
    files: int
    bytes_used: int
    disk_total_bytes: int
    disk_free_bytes: int
    # Uploads get 507 once they would leave less than this free (PIVAULT_MIN_FREE_BYTES).
    min_free_bytes: int
    # True when free space is already below min_free_bytes: uploads are being refused.
    low_space: bool


# ---------- Pi control (shapes mirror pi-agent/pivault_agent) ----------


class _AgentModel(BaseModel):
    # Extra fields from a newer agent pass straight through instead of being dropped.
    model_config = ConfigDict(extra="allow")


class PiThrottled(_AgentModel):
    under_voltage: bool
    throttled: bool
    raw: str


class PiDisk(_AgentModel):
    mount: str
    device: str
    fstype: str
    total_bytes: int
    used_bytes: int


class PiSmart(_AgentModel):
    device: str
    model: str | None = None
    health: str
    temp_c: int | None = None
    power_on_hours: int | None = None
    percent_used: int | None = None


class PiSnapraid(_AgentModel):
    last_sync_at: str | None = None
    last_status: str | None = None


class PiBackup(_AgentModel):
    last_run_at: str | None = None
    last_status: str | None = None


class PiTailscale(_AgentModel):
    online: bool
    hostname: str | None = None
    ip: str | None = None


class PiJob(_AgentModel):
    running: str | None = None
    started_at: str | None = None


class PiStatus(_AgentModel):
    cpu_percent: float
    load_avg: list[float]
    mem_total_bytes: int
    mem_used_bytes: int
    temp_c: float | None = None
    uptime_s: int
    throttled: PiThrottled | None = None
    disks: list[PiDisk]
    smart: list[PiSmart]
    snapraid: PiSnapraid
    backup: PiBackup
    tailscale: PiTailscale
    job: PiJob


class PiContainer(_AgentModel):
    name: str
    state: str
    status: str
    image: str


class PiLogs(BaseModel):
    name: str
    lines: list[str]


class PiConfirmIn(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


class PiConfirmOut(BaseModel):
    confirm_token: str
    expires_in: int


class PiActionIn(BaseModel):
    target: str | None = Field(default=None, max_length=64)
    confirm_token: str | None = Field(default=None, max_length=4096)


class PiActionOut(BaseModel):
    accepted: bool
    detail: str
    audit_id: uuid.UUID


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    user_id: uuid.UUID | None
    action: str
    target: str | None
    outcome: str
    detail: str | None
    ip: str | None
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditOut]
    next_cursor: str | None
