import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models import AssetKind, AssetStatus


class LoginIn(BaseModel):
    email: EmailStr
    password: str
    device_name: str | None = Field(default=None, max_length=120)


class RefreshIn(BaseModel):
    refresh_token: str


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


class StatsOut(BaseModel):
    photos: int
    videos: int
    files: int
    bytes_used: int
    disk_total_bytes: int
    disk_free_bytes: int
