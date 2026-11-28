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
