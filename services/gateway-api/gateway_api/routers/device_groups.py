from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..database import get_db
from ..models import Device, DeviceGroup, DeviceGroupMembership, User, utcnow
from ..policy import enforce

router = APIRouter(prefix="/api/device-groups", tags=["device-groups"])


class DeviceGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=1000)


class DeviceGroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=1000)


class DeviceGroupAssignment(BaseModel):
    device_ids: list[str] = Field(default_factory=list, max_length=10000)


class DeviceGroupOut(BaseModel):
    id: str
    name: str
    description: str | None
    device_ids: list[str]
    created_at: str
    updated_at: str


def _owned_group(group_id: str, user: User, db: Session) -> DeviceGroup:
    group = (
        db.query(DeviceGroup)
        .filter(DeviceGroup.id == group_id, DeviceGroup.owner_subject == user.subject)
        .first()
    )
    if group is None:
        raise HTTPException(status_code=404, detail="Device group not found")
    return group


def _result(group: DeviceGroup, db: Session) -> DeviceGroupOut:
    device_ids = [
        row.device_id
        for row in db.query(DeviceGroupMembership)
        .filter(DeviceGroupMembership.group_id == group.id)
        .order_by(DeviceGroupMembership.device_id)
        .all()
    ]
    return DeviceGroupOut(
        id=group.id,
        name=group.name,
        description=group.description,
        device_ids=device_ids,
        created_at=group.created_at.isoformat(),
        updated_at=group.updated_at.isoformat(),
    )


def _commit_unique(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Device group name already exists") from exc


@router.get("", response_model=list[DeviceGroupOut])
def list_device_groups(
    user: Annotated[User, Depends(get_current_user)], db: Annotated[Session, Depends(get_db)]
) -> list[DeviceGroupOut]:
    enforce(user, action="read")
    groups = (
        db.query(DeviceGroup)
        .filter(DeviceGroup.owner_subject == user.subject)
        .order_by(DeviceGroup.name, DeviceGroup.id)
        .all()
    )
    return [_result(group, db) for group in groups]


@router.post("", response_model=DeviceGroupOut, status_code=201)
def create_device_group(
    payload: DeviceGroupCreate,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DeviceGroupOut:
    enforce(user, action="create", owner_subject=user.subject)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Group name cannot be empty")
    group = DeviceGroup(
        id=str(uuid.uuid4()),
        owner_subject=user.subject,
        name=name,
        description=(payload.description or "").strip() or None,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db.add(group)
    _commit_unique(db)
    db.refresh(group)
    return _result(group, db)


@router.patch("/{group_id}", response_model=DeviceGroupOut)
def update_device_group(
    group_id: str,
    payload: DeviceGroupUpdate,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DeviceGroupOut:
    group = _owned_group(group_id, user, db)
    enforce(user, action="update", owner_subject=group.owner_subject)
    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=422, detail="Group name cannot be empty")
        group.name = name
    if "description" in payload.model_fields_set:
        group.description = (payload.description or "").strip() or None
    group.updated_at = utcnow()
    _commit_unique(db)
    db.refresh(group)
    return _result(group, db)


@router.put("/{group_id}/devices", response_model=DeviceGroupOut)
def replace_device_group_members(
    group_id: str,
    payload: DeviceGroupAssignment,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DeviceGroupOut:
    group = _owned_group(group_id, user, db)
    enforce(user, action="update", owner_subject=group.owner_subject)
    ids = set(payload.device_ids)
    if len(ids) != len(payload.device_ids):
        raise HTTPException(status_code=422, detail="Duplicate device id")
    if ids:
        owned_ids = {
            device_id
            for (device_id,) in db.query(Device.id)
            .filter(Device.owner_subject == user.subject, Device.kind == "ssh", Device.id.in_(ids))
            .all()
        }
        if owned_ids != ids:
            raise HTTPException(status_code=422, detail="Device not owned or not found")
    db.query(DeviceGroupMembership).filter(
        DeviceGroupMembership.group_id == group.id
    ).delete(synchronize_session=False)
    for device_id in sorted(ids):
        db.add(DeviceGroupMembership(group_id=group.id, device_id=device_id))
    group.updated_at = utcnow()
    db.commit()
    db.refresh(group)
    return _result(group, db)


@router.delete("/{group_id}")
def delete_device_group(
    group_id: str,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, bool]:
    group = _owned_group(group_id, user, db)
    enforce(user, action="delete", owner_subject=group.owner_subject)
    db.query(DeviceGroupMembership).filter(
        DeviceGroupMembership.group_id == group.id
    ).delete(synchronize_session=False)
    db.delete(group)
    db.commit()
    return {"ok": True}
