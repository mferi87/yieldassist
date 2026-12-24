import uuid
from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from app.core.database import get_db
from app.core.security import get_current_user
from app.api.gardens import require_garden_access
from app.models.bed import Zone
from app.models.device_zigbee import ZigbeeDevice
from app.models.garden import MemberRole
from app.models.user import User
from app.schemas.device_zigbee import ZigbeeDeviceResponse, ZigbeeDeviceUpdate

router = APIRouter()


@router.get("/devices", response_model=List[ZigbeeDeviceResponse])
def get_all_devices(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """List all Zigbee devices across all hubs"""
    devices = db.query(ZigbeeDevice).all()
    return devices


@router.put("/devices/{device_id}", response_model=ZigbeeDeviceResponse)
def update_device(
    device_id: uuid.UUID,
    device_update: ZigbeeDeviceUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Update a Zigbee device (e.g. assign to zone, rename)"""
    device = db.query(ZigbeeDevice).filter(ZigbeeDevice.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    update_data = device_update.model_dump(exclude_unset=True)

    # Renaming or changing tracking requires global admin
    if ("friendly_name" in update_data or "is_tracked" in update_data) and not current_user.is_global_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only global admins can modify device name or tracking settings"
        )

    # Validate zone assignment/unassignment ownership
    if "zone_id" in update_data:
        new_zone_id = update_data["zone_id"]
        if new_zone_id is not None:
            zone = db.query(Zone).filter(Zone.id == new_zone_id).first()
            if not zone:
                raise HTTPException(status_code=404, detail="Zone not found")
            if not current_user.is_global_admin:
                require_garden_access(db, zone.bed.garden_id, current_user.id, MemberRole.EDITOR)
        elif device.zone_id is not None and not current_user.is_global_admin:
            old_zone = db.query(Zone).filter(Zone.id == device.zone_id).first()
            if old_zone:
                require_garden_access(db, old_zone.bed.garden_id, current_user.id, MemberRole.EDITOR)

    for key, value in update_data.items():
        setattr(device, key, value)

    db.commit()
    db.refresh(device)
    return device
